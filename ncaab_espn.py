"""Final scores, ESPN BPI, season free-throw % and defensive rating for the NCAAB dashboard.

Both come from ESPN's public JSON feeds (the same ones LSB already uses for scores):
  scoreboard  https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard
  BPI         https://site.web.api.espn.com/apis/fitt/v3/sports/basketball/mens-college-basketball/powerindex

Team stats (PPG, pace, FT%, defensive rating, each with its D-I rank) come from theScore's team pages:
  https://www.thescore.com/ncaab/teams/{id}/stats   (team ids from https://api.thescore.com/ncaab/teams)

Everything is saved in ncaab_odds.db (which the cloud tracker keeps on the data branch), so old
dates are read once and the page still shows scores and rankings if ESPN is down for a while.
Covers and ESPN name teams differently, so games are matched on team names and mascots; each match
also teaches us the team's ESPN id, which is then used to find that team in the BPI list.
"""
import json
import re
from datetime import datetime, timedelta

import requests

import ncaab_odds
from ncaab_odds import ET, HEADERS, db

SCOREBOARD = ("https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/"
              "scoreboard?dates={}&groups=50&limit=500")
BPI_URL = ("https://site.web.api.espn.com/apis/fitt/v3/sports/basketball/mens-college-basketball/"
           "powerindex?region=us&lang=en&limit=100&page={}")
DATES_PER_RUN = 15      # older dates are read once each; this caps a first-time backfill per run
BPI_EVERY_HOURS = 3     # ESPN updates BPI about once a day
SCORE_TEAMS = "https://api.thescore.com/ncaab/teams"
SCORE_STATS = "https://www.thescore.com/ncaab/teams/{}/stats"
STATS_EVERY_HOURS = 6   # theScore's numbers and ranks move after each night's games
STATS_PER_RUN = 100     # team pages read per run; only teams playing today or later
# theScore team id -> ESPN team id, where the names don't line up on their own
SCORE_ALIAS = {"47": "399", "67": "2026", "170": "2934", "216": "2115", "242": "2643", "426": "2755",
               "644": "2377", "657": "2390", "750": "2447", "932": "2547", "1034": "2900"}
# theScore label -> our key
SCORE_LABELS = {"PPG": "ppg", "Pace": "pace", "FT (%)": "ft", "Defensive Rating": "drtg",
                "Offensive Rating": "ortg", "3PT FG (%)": "tp", "FG (%)": "fg", "Rebounds": "reb",
                "Turnovers": "to"}


def _setup(con):
    con.execute("""CREATE TABLE IF NOT EXISTS game_scores (
        game_id TEXT PRIMARY KEY, espn_id TEXT, state TEXT, detail TEXT,
        away_score INTEGER, home_score INTEGER, updated_at TEXT)""")
    con.execute("CREATE TABLE IF NOT EXISTS score_dates (game_date TEXT PRIMARY KEY, checked_at TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS espn_teams (team_key TEXT PRIMARY KEY, espn_id TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT, at TEXT)")


def _get(url):
    r = requests.get(url, headers=HEADERS, timeout=25)
    r.raise_for_status()
    return r.json()


# ---------- name matching ----------

def _norm(s):
    from ncaab_dashboard import norm
    return norm(s)


def _ours(full, school, abbr):
    """Name keys and mascot for one of our teams (Covers names)."""
    keys = {k for k in (_norm(full), _norm(school)) if k}
    mascot = ""
    if full and school and _norm(full).startswith(_norm(school)):
        mascot = _norm(full)[len(_norm(school)):].strip()
    elif full:
        mascot = _norm(full).split()[-1]
    return {"keys": keys, "mascot": mascot, "abbr": (abbr or "").upper()}


def _theirs(t):
    """Name keys and mascot for an ESPN team object."""
    keys = {_norm(t.get(f)) for f in ("displayName", "location", "shortDisplayName", "nickname") if t.get(f)}
    keys.discard("")
    return {"id": str(t.get("id") or ""), "keys": keys, "mascot": _norm(t.get("name") or ""),
            "abbr": (t.get("abbreviation") or "").upper()}


def _side_score(ours, theirs, known_id):
    if known_id and theirs["id"]:
        return 3 if known_id == theirs["id"] else -9   # we already know this team's ESPN id
    if ours["keys"] & theirs["keys"]:
        return 2
    if ours["mascot"] and ours["mascot"] == theirs["mascot"]:
        return 1
    return 0


# ---------- final scores ----------

def _event_teams(ev):
    c = (ev.get("competitions") or [{}])[0]
    cs = c.get("competitors") or []
    home = next((x for x in cs if x.get("homeAway") == "home"), cs[0] if cs else {})
    away = next((x for x in cs if x.get("homeAway") == "away"), cs[1] if len(cs) > 1 else {})
    st = (ev.get("status") or c.get("status") or {}).get("type") or {}
    return away, home, st


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _same_tip(ours, theirs, minutes=90):
    try:
        a = datetime.fromisoformat(ours)
        b = datetime.fromisoformat(str(theirs).replace("Z", "+00:00"))
        return abs((a - b).total_seconds()) <= minutes * 60
    except (TypeError, ValueError):
        return False


def update_scores(rows, names, schools, team_key):
    """Read ESPN scoreboards for dates that still need scores and save the matches.
    Returns {game_id: score row}. Never raises: a failed read just keeps what was saved."""
    con = db()
    _setup(con)
    known = dict(con.execute("SELECT team_key, espn_id FROM espn_teams"))
    saved = {r[0]: r for r in con.execute(
        "SELECT game_id, espn_id, state, detail, away_score, home_score FROM game_scores")}
    checked = dict(con.execute("SELECT game_date, checked_at FROM score_dates"))
    now = datetime.now(ET)
    today = ncaab_odds.slate_date(now.isoformat())
    recent = {today, (datetime.fromisoformat(today) - timedelta(days=1)).date().isoformat()}

    by_date = {}
    for r in rows:
        by_date.setdefault(r["game_date"], []).append(r)
    need = []
    for d, games in sorted(by_date.items(), reverse=True):
        if d > today:
            continue
        missing = [g for g in games if (saved.get(g["game_id"]) or [None, None, ""])[2] != "post"]
        if not missing:
            continue
        # an older date is done once it was read a full day after it was played
        if d not in recent and checked.get(d, "") >= (datetime.fromisoformat(d) + timedelta(days=1)).isoformat():
            continue
        need.append(d)
    unmatched = []
    for d in need[:DATES_PER_RUN]:
        try:
            events = _get(SCOREBOARD.format(d.replace("-", ""))).get("events") or []
        except Exception as e:  # noqa: BLE001
            ncaab_odds.log(f"[warn] ESPN scores for {d}: {e}")
            continue
        parsed = []
        for ev in events:
            a, h, st = _event_teams(ev)
            parsed.append((ev, a, h, st, _theirs(a.get("team") or {}), _theirs(h.get("team") or {})))
        for g in by_date[d]:
            if (saved.get(g["game_id"]) or [None, None, ""])[2] == "post":
                continue
            ka, kh = team_key(g["away"], g.get("away_conf")), team_key(g["home"], g.get("home_conf"))
            oa = _ours(names.get(ka), schools.get(ka), g["away"])
            oh = _ours(names.get(kh), schools.get(kh), g["home"])
            best, best_s, tie = None, 0, False
            for ev, a, h, st, ta, th in parsed:
                for flip in (False, True):  # neutral-site games can list the teams either way
                    x, y = (th, ta) if flip else (ta, th)
                    s1, s2 = _side_score(oa, x, known.get(ka)), _side_score(oh, y, known.get(kh))
                    if min(s1, s2) < 1:
                        continue
                    # mascots alone (Covers "North Carolina State Wolfpack" @ "Mississippi Rebels" vs ESPN
                    # "NC State" @ "Ole Miss") only count when ESPN's tip is within 90 minutes of ours
                    if s1 + s2 < 3 and not _same_tip(g.get("tip_et"), ev.get("date")):
                        continue
                    if s1 + s2 > best_s:
                        best, best_s, tie = (ev, a, h, st, x, y, flip), s1 + s2, False
                    elif s1 + s2 == best_s:
                        tie = True
            if not best or tie:
                unmatched.append(f"{g['away']} @ {g['home']}")
                continue
            ev, a, h, st, x, y, flip = best
            sa, sh = (_int(h.get("score")), _int(a.get("score"))) if flip else (_int(a.get("score")), _int(h.get("score")))
            state = st.get("state") or ""
            con.execute("INSERT OR REPLACE INTO game_scores VALUES (?,?,?,?,?,?,?)",
                        (g["game_id"], str(ev.get("id") or ""), state, st.get("shortDetail") or st.get("detail") or "",
                         sa, sh, now.isoformat(timespec="minutes")))
            for k, t in ((ka, x), (kh, y)):
                if t["id"] and k not in known:
                    known[k] = t["id"]
                    con.execute("INSERT OR REPLACE INTO espn_teams VALUES (?,?)", (k, t["id"]))
        con.execute("INSERT OR REPLACE INTO score_dates VALUES (?,?)", (d, now.isoformat(timespec="minutes")))
        con.commit()
    if unmatched:
        ncaab_odds.log(f"[info] ESPN scores: couldn't match {len(unmatched)} game(s): {', '.join(unmatched[:12])}")
    out = {r[0]: {"espn_id": r[1], "state": r[2], "detail": r[3], "away": r[4], "home": r[5]}
           for r in con.execute("SELECT game_id, espn_id, state, detail, away_score, home_score FROM game_scores")}
    con.close()
    return out, known


# ---------- BPI ----------

def _bpi_fetch():
    teams, page, pages, names = [], 1, 1, None
    while page <= pages and page <= 10:
        data = _get(BPI_URL.format(page))
        pages = int((data.get("pagination") or {}).get("pages") or 1)
        if names is None:
            cat = next((c for c in data.get("categories") or [] if c.get("name") == "bpi"), {})
            names = cat.get("names") or []
        for t in data.get("teams") or []:
            vals = next((c.get("values") or [] for c in t.get("categories") or [] if c.get("name") == "bpi"), [])
            row = dict(zip(names, vals))
            tm = t.get("team") or {}
            if not row.get("bpirank"):
                continue
            teams.append({
                "id": str(tm.get("id") or ""), "name": tm.get("displayName") or "",
                "short": tm.get("shortDisplayName") or tm.get("nickname") or "",
                "nickname": tm.get("nickname") or "", "mascot": tm.get("name") or "",
                "abbr": tm.get("abbreviation") or "",
                "conf": (tm.get("group") or {}).get("shortName") or (tm.get("group") or {}).get("abbreviation") or "",
                "rank": int(row["bpirank"]), "bpi": row.get("bpi"), "off": row.get("bpioffense"),
                "def": row.get("bpidefense"), "chg": row.get("bpisevendaychangerank"),
                "w": _int(row.get("wins")), "l": _int(row.get("losses")),
            })
        page += 1
    if len(teams) < 100:
        raise ValueError(f"only {len(teams)} teams came back")
    return sorted(teams, key=lambda t: t["rank"])


def load_bpi():
    """BPI list (fresh every few hours, otherwise the saved copy) and when ESPN last gave it to us."""
    con = db()
    _setup(con)
    hit = con.execute("SELECT v, at FROM kv WHERE k='bpi'").fetchone()
    now = datetime.now(ET)
    if not hit or hit[1] < (now - timedelta(hours=BPI_EVERY_HOURS)).isoformat():
        try:
            teams = _bpi_fetch()
            hit = (json.dumps(teams), now.isoformat(timespec="minutes"))
            con.execute("INSERT OR REPLACE INTO kv VALUES ('bpi', ?, ?)", hit)
            con.commit()
        except Exception as e:  # noqa: BLE001
            ncaab_odds.log(f"[warn] ESPN BPI: {e}")
    con.close()
    return (json.loads(hit[0]), hit[1]) if hit else ([], None)


def bpi_for(teams, known_id, full, school):
    """The BPI entry for one of our teams: by ESPN id when a game match taught us it, else by name."""
    if known_id:
        for t in teams:
            if t["id"] == known_id:
                return t
    ours = _ours(full, school, "")
    hits = [t for t in teams if ours["keys"] & {_norm(t["name"]), _norm(t["short"]), _norm(t["nickname"])}]
    return hits[0] if len(hits) == 1 else None


# ---------- team stats with ranks (theScore) ----------

def _plain(s):
    import unicodedata
    return _norm(unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode())


def score_ids(bpi):
    """ESPN team id -> theScore team id for every D-I team (theScore's list is re-read daily)."""
    con = db()
    _setup(con)
    hit = con.execute("SELECT v, at FROM kv WHERE k='score_teams'").fetchone()
    now = datetime.now(ET)
    if not hit or hit[1] < (now - timedelta(hours=24)).isoformat():
        try:
            teams = [[str(t["id"]), t.get("full_name") or "", t.get("name") or "", t.get("medium_name") or ""]
                     for t in _get(SCORE_TEAMS) if t.get("division") == "NCAA Division I"]
            if len(teams) < 300:
                raise ValueError(f"only {len(teams)} teams came back")
            hit = (json.dumps(teams), now.isoformat(timespec="minutes"))
            con.execute("INSERT OR REPLACE INTO kv VALUES ('score_teams', ?, ?)", hit)
            con.commit()
        except Exception as e:  # noqa: BLE001
            ncaab_odds.log(f"[warn] theScore team list: {e}")
    con.close()
    if not hit:
        return {}
    idx = {}
    for t in bpi:
        ks = {_plain(t.get("name")), _plain(t.get("short")), _plain(t.get("nickname"))}
        if t.get("mascot") and (t.get("name") or "").endswith(t["mascot"]):
            ks.add(_plain(t["name"][:-len(t["mascot"])]))
        for k in ks - {""}:
            idx.setdefault(k, set()).add(t["id"])
    out = {}
    for sid, *names in json.loads(hit[0]):
        eid = SCORE_ALIAS.get(sid)
        if not eid:
            for n in names:
                ids = idx.get(_plain(n), set())
                if len(ids) == 1:
                    eid = next(iter(ids))
                    break
        if eid:
            out[eid] = sid
    return out


_STAT_RE = re.compile(r'"div","([^"]+)",\{"className":"w-full pt-\[15px\][^\]]*?.*?'
                      r'"children":\["\(","([^"]+)","\)"\]\}\],(-?[\d.]+)\]', re.S)


def _score_fetch(score_id):
    r = requests.get(SCORE_STATS.format(score_id), headers=HEADERS, timeout=25)
    r.raise_for_status()
    page = r.text.replace('\\"', '"')
    out = {}
    for label, rank, val in _STAT_RE.findall(page):
        k = SCORE_LABELS.get(label)
        if k and k not in out:
            out[k] = {"v": float(val), "rank": rank}
    if "ppg" not in out:
        raise ValueError("no stats on the page")
    return out


def load_team_stats(needed, espn_to_score):
    """theScore stats by ESPN team id for teams playing today or later (today first), refreshed every
    few hours; everything saved earlier is returned too, so past days keep what we had."""
    con = db()
    _setup(con)
    con.execute("DROP TABLE IF EXISTS team_ft")
    con.execute("DROP TABLE IF EXISTS team_stats")
    con.execute("CREATE TABLE IF NOT EXISTS score_stats (espn_id TEXT PRIMARY KEY, v TEXT, at TEXT)")
    have = {r[0]: (r[1], r[2]) for r in con.execute("SELECT espn_id, v, at FROM score_stats")}
    now = datetime.now(ET)
    stale = (now - timedelta(hours=STATS_EVERY_HOURS)).isoformat()
    todo = [i for i in dict.fromkeys(needed) if i in espn_to_score and (i not in have or have[i][1] < stale)]
    todo.sort(key=lambda i: i in have)          # never-read teams first (stable: today's games lead)
    fails = 0
    for i in todo[:STATS_PER_RUN]:
        try:
            v = json.dumps(_score_fetch(espn_to_score[i]))
        except Exception as e:  # noqa: BLE001
            fails += 1
            if fails >= 5:
                ncaab_odds.log(f"[warn] theScore team stats: {e} (stopping for this run)")
                break
            continue
        at = now.isoformat(timespec="minutes")
        con.execute("INSERT OR REPLACE INTO score_stats VALUES (?, ?, ?)", (i, v, at))
        have[i] = (v, at)
    con.commit()
    con.close()
    return {i: json.loads(v) for i, (v, _) in have.items()}


# ---------- results against the closing line ----------

def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def grade(g, sc):
    """Final score plus cover and over/under against the closing line (opening line if no close)."""
    if not sc or sc.get("state") != "post" or sc.get("away") is None or sc.get("home") is None:
        return None
    a, h = sc["away"], sc["home"]
    out = {"away": a, "home": h, "detail": sc.get("detail") or "Final"}
    sp, src = _f(g.get("close_home_spread")), "close"
    if sp is None:
        sp, src = _f(g.get("open_home_spread")), "open"
    if sp is not None:
        m = h + sp - a                      # > 0: home covered
        fav = "home" if sp < 0 else ("away" if sp > 0 else None)
        out["spread"] = {"line": abs(sp), "src": src, "fav": fav,
                         "result": "push" if m == 0 else ("home" if m > 0 else "away")}
    tot, tsrc = _f(g.get("close_total")), "close"
    if tot is None:
        tot, tsrc = _f(g.get("open_total")), "open"
    if tot is not None:
        pts = a + h
        out["total"] = {"line": tot, "src": tsrc, "result": "push" if pts == tot else ("over" if pts > tot else "under")}
    return out
