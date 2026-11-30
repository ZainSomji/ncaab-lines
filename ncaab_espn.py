"""Final scores, ESPN BPI, season free-throw % and defensive rating for the NCAAB dashboard.

Both come from ESPN's public JSON feeds (the same ones LSB already uses for scores):
  scoreboard  https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard
  BPI         https://site.web.api.espn.com/apis/fitt/v3/sports/basketball/mens-college-basketball/powerindex

  team stats  https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/teams/{id}/statistics
Defensive rating is Barttorvik's adjusted defensive efficiency (points allowed per 100 possessions,
adjusted for opponents; lower is better), from https://barttorvik.com/{season}_team_results.csv.

Everything is saved in ncaab_odds.db (which the cloud tracker keeps on the data branch), so old
dates are read once and the page still shows scores and rankings if ESPN is down for a while.
Covers and ESPN name teams differently, so games are matched on team names and mascots; each match
also teaches us the team's ESPN id, which is then used to find that team in the BPI list.
"""
import csv
import io
import json
import re
import unicodedata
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
TEAM_STATS = ("https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/"
              "teams/{}/statistics")
FT_EVERY_HOURS = 12     # season free-throw % only moves after a game
FT_PER_RUN = 100        # team pages read per run (a busy Saturday fills in over a couple of runs)
TORVIK_URL = "https://barttorvik.com/{}_team_results.csv"
TORVIK_EVERY_HOURS = 3
# Barttorvik name -> ESPN short name, where the two don't line up on their own
TORVIK_ALIAS = {
    "Connecticut": "UConn", "Miami FL": "Miami", "Mississippi": "Ole Miss", "McNeese St.": "McNeese",
    "Seattle": "Seattle U", "Sam Houston St.": "Sam Houston", "Illinois Chicago": "UIC",
    "San Jose St.": "San Jose St", "Appalachian St.": "App State", "Tennessee Martin": "UT Martin",
    "Texas A&M Corpus Chris": "Texas A&M-CC", "UMKC": "Kansas City", "LIU": "Long Island",
    "Southeastern Louisiana": "SE Louisiana", "New Orleans": "LSU N Orleans", "Grambling St.": "Grambling",
    "Nebraska Omaha": "Omaha", "Nicholls St.": "Nicholls", "Cal Baptist": "CA Baptist",
    "Louisiana Monroe": "UL Monroe", "Albany": "UAlbany", "USC Upstate": "SC Upstate",
}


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
                    if min(s1, s2) < 1 or s1 + s2 < 3:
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


# ---------- season free-throw % (ESPN team stats) ----------

def _ft_fetch(espn_id):
    data = _get(TEAM_STATS.format(espn_id))
    cats = ((data.get("results") or {}).get("stats") or {}).get("categories") or []
    st = {s.get("name"): s.get("value") for c in cats for s in c.get("stats") or []}
    pct = _f(st.get("freeThrowPct"))
    if pct is None:
        raise ValueError("no freeThrowPct")
    return {"pct": round(pct, 1), "ftm": _int(st.get("freeThrowsMade")),
            "fta": _int(st.get("freeThrowsAttempted")), "gp": _int(st.get("gamesPlayed"))}


def load_ft(needed):
    """Season FT% by ESPN team id. Teams in `needed` (playing today or later) are refreshed when stale;
    everything already saved is returned, so past days keep showing what we had."""
    con = db()
    _setup(con)
    con.execute("CREATE TABLE IF NOT EXISTS team_ft (espn_id TEXT PRIMARY KEY, v TEXT, at TEXT)")
    have = {r[0]: (r[1], r[2]) for r in con.execute("SELECT espn_id, v, at FROM team_ft")}
    now = datetime.now(ET)
    stale = (now - timedelta(hours=FT_EVERY_HOURS)).isoformat()
    todo = [i for i in dict.fromkeys(needed) if i and (i not in have or have[i][1] < stale)]
    todo.sort(key=lambda i: i in have)          # never-read teams first (stable: today's games lead)
    fails = 0
    for i in todo[:FT_PER_RUN]:
        try:
            v = json.dumps(_ft_fetch(i))
        except Exception as e:  # noqa: BLE001
            fails += 1
            if fails >= 5:
                ncaab_odds.log(f"[warn] ESPN team stats: {e} (stopping for this run)")
                break
            continue
        at = now.isoformat(timespec="minutes")
        con.execute("INSERT OR REPLACE INTO team_ft VALUES (?, ?, ?)", (i, v, at))
        have[i] = (v, at)
    con.commit()
    con.close()
    return {i: json.loads(v) for i, (v, _) in have.items()}


# ---------- defensive rating (Barttorvik adjusted defensive efficiency) ----------

def _season_year(now):
    return now.year + 1 if now.month >= 8 else now.year


def _torvik_fetch(year):
    r = requests.get(TORVIK_URL.format(year), headers=HEADERS, timeout=25)
    r.raise_for_status()
    rows = list(csv.reader(io.StringIO(r.text)))
    head = [h.strip().lower() for h in rows[0]] if rows else []
    if "adjde" not in head or "team" not in head:
        raise ValueError("Barttorvik didn't send the team table (it may be asking for a browser check)")
    ti, di = head.index("team"), head.index("adjde")
    ri = di + 1 if di + 1 < len(head) and "rank" in head[di + 1] else None
    out = []
    for row in rows[1:]:
        if len(row) <= di:
            continue
        de = _f(row[di])
        if de is None:
            continue
        rk = _int(row[ri]) if ri is not None else None
        out.append({"team": row[ti], "de": round(de, 1), "rank": rk})
    if len(out) < 300:
        raise ValueError(f"only {len(out)} teams came back")
    if out[0]["rank"] is None:                  # no rank column: rank them ourselves (lower = better)
        for n, t in enumerate(sorted(out, key=lambda t: t["de"]), 1):
            t["rank"] = n
    return out


def load_torvik():
    con = db()
    _setup(con)
    hit = con.execute("SELECT v, at FROM kv WHERE k='torvik'").fetchone()
    now = datetime.now(ET)
    if not hit or hit[1] < (now - timedelta(hours=TORVIK_EVERY_HOURS)).isoformat():
        try:
            teams = _torvik_fetch(_season_year(now))
            hit = (json.dumps(teams), now.isoformat(timespec="minutes"))
            con.execute("INSERT OR REPLACE INTO kv VALUES ('torvik', ?, ?)", hit)
            con.commit()
        except Exception as e:  # noqa: BLE001
            ncaab_odds.log(f"[warn] Barttorvik: {e}")
    con.close()
    return json.loads(hit[0]) if hit else []


def _plain(s):
    return _norm(unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode())


def torvik_by_espn(torvik, bpi):
    """Barttorvik rows keyed by ESPN team id, matched through the BPI list (all D-I teams)."""
    idx = {}
    for t in bpi:
        ks = {_plain(t.get("short")), _plain(t.get("nickname"))}
        if t.get("mascot") and (t.get("name") or "").endswith(t["mascot"]):
            ks.add(_plain(t["name"][:-len(t["mascot"])]))
        for k in ks - {""}:
            idx.setdefault(k, set()).add(t["id"])
    out = {}
    for row in torvik:
        ids = idx.get(_plain(TORVIK_ALIAS.get(row["team"], row["team"])), set())
        if len(ids) == 1:
            out[next(iter(ids))] = {"de": row["de"], "rank": row["rank"]}
    return out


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
