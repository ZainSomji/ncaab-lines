"""Data for the LSB site's Live Dashboard: one JSON file per league in site/lines/.

    site/lines/ncaab.json   NCAAB games with lines, results, notes, BPI and team stats
    site/lines/nba.json     NBA games with lines and results

Each file holds a few days back and every upcoming game the tracker has, so the site
can show yesterday / today / tomorrow without the 3 MB dashboard page.
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import ncaab_odds as n

HERE = Path(__file__).parent
OUT = HERE / "site" / "lines"
DAYS_BACK = 4

LINE_COLS = n.OPEN_COLS + n.CLOSE_COLS + ["spread_move", "total_move"]
BASE_COLS = ["game_id", "game_date", "tip_et", "status", "away", "home", "away_rank", "home_rank",
             "away_conf", "home_conf", "close_source", "last_pregame_at", "closed_at"] + LINE_COLS
NCAAB_EXTRA = ["away_name", "home_name", "state", "result", "dnb",
               "away_notes", "home_notes", "away_tag", "home_tag", "away_under", "home_under",
               "away_utag", "home_utag", "away_habit", "home_habit", "away_bpi", "home_bpi", "away_ts", "home_ts"]

# Covers' NBA codes -> full name and ESPN's code
NBA_TEAMS = {
    "ATL": ("Atlanta Hawks", "ATL"), "BOS": ("Boston Celtics", "BOS"), "BK": ("Brooklyn Nets", "BKN"),
    "CHA": ("Charlotte Hornets", "CHA"), "CHI": ("Chicago Bulls", "CHI"), "CLE": ("Cleveland Cavaliers", "CLE"),
    "DAL": ("Dallas Mavericks", "DAL"), "DEN": ("Denver Nuggets", "DEN"), "DET": ("Detroit Pistons", "DET"),
    "GS": ("Golden State Warriors", "GS"), "HOU": ("Houston Rockets", "HOU"), "IND": ("Indiana Pacers", "IND"),
    "LAC": ("LA Clippers", "LAC"), "LAL": ("Los Angeles Lakers", "LAL"), "MEM": ("Memphis Grizzlies", "MEM"),
    "MIA": ("Miami Heat", "MIA"), "MIL": ("Milwaukee Bucks", "MIL"), "MIN": ("Minnesota Timberwolves", "MIN"),
    "NO": ("New Orleans Pelicans", "NO"), "NY": ("New York Knicks", "NY"), "OKC": ("Oklahoma City Thunder", "OKC"),
    "ORL": ("Orlando Magic", "ORL"), "PHI": ("Philadelphia 76ers", "PHI"), "PHO": ("Phoenix Suns", "PHX"),
    "POR": ("Portland Trail Blazers", "POR"), "SAC": ("Sacramento Kings", "SAC"), "SA": ("San Antonio Spurs", "SA"),
    "TOR": ("Toronto Raptors", "TOR"), "UTA": ("Utah Jazz", "UTAH"), "WAS": ("Washington Wizards", "WSH"),
}
NBA_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={}"


def _today() -> str:
    return n.slate_date(datetime.now(n.ET).isoformat())


def _window(rows: list[dict], today: str) -> list[dict]:
    start = (datetime.fromisoformat(today) - timedelta(days=DAYS_BACK)).date().isoformat()
    return [r for r in rows if (r.get("game_date") or "") >= start]


def _write(league: str, games: list[dict], extra: dict | None = None) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    data = {"league": league, "generated": datetime.now(n.ET).isoformat(timespec="minutes"),
            "today": _today(), "games": games, **(extra or {})}
    p = OUT / f"{league}.json"
    p.write_text(json.dumps(data, separators=(",", ":"), default=str), encoding="utf-8")
    return p


# ---------------------------------------------------------------- NCAAB
def export_ncaab(dashboard_data: dict) -> Path:
    """dashboard_data: what ncaab_dashboard.build_dashboard() put in the page (games are enriched)."""
    today = _today()
    keep = BASE_COLS + NCAAB_EXTRA
    games = [{k: r.get(k) for k in keep} for r in _window(dashboard_data.get("games") or [], today)]
    return _write("ncaab", games)


# ---------------------------------------------------------------- NBA
def _nba_scores(rows: list[dict], today: str) -> dict:
    """Final / live scores from ESPN for games in the window that aren't final yet. Saved in nba_odds.db."""
    import ncaab_espn
    con = sqlite3.connect(Path(__file__).with_name("nba_odds.db"))
    con.execute("CREATE TABLE IF NOT EXISTS scores (game_id TEXT PRIMARY KEY, state TEXT, detail TEXT, "
                "away INTEGER, home INTEGER, updated TEXT)")
    saved = {r[0]: {"state": r[1], "detail": r[2], "away": r[3], "home": r[4]}
             for r in con.execute("SELECT game_id, state, detail, away, home FROM scores")}
    need = sorted({r["game_date"] for r in rows if r["game_date"] <= today
                   and (saved.get(r["game_id"]) or {}).get("state") != "post"})
    by_espn = {}
    for d in need[-3:]:
        try:
            events = ncaab_espn._get(NBA_SCOREBOARD.format(d.replace("-", ""))).get("events") or []
        except Exception as e:  # noqa: BLE001
            n.log(f"[warn] NBA scores for {d}: {e}")
            continue
        for ev in events:
            c = (ev.get("competitions") or [{}])[0]
            cs = c.get("competitors") or []
            h = next((x for x in cs if x.get("homeAway") == "home"), {})
            a = next((x for x in cs if x.get("homeAway") == "away"), {})
            st = (ev.get("status") or {}).get("type") or {}
            by_espn[(d, (a.get("team") or {}).get("abbreviation"), (h.get("team") or {}).get("abbreviation"))] = {
                "state": st.get("state") or "", "detail": st.get("shortDetail") or st.get("detail") or "",
                "away": int(float(a["score"])) if a.get("score") not in (None, "") else None,
                "home": int(float(h["score"])) if h.get("score") not in (None, "") else None}
    now = datetime.now(n.ET).isoformat(timespec="minutes")
    for r in rows:
        ea, eh = (NBA_TEAMS.get(r["away"]) or (None, r["away"]))[1], (NBA_TEAMS.get(r["home"]) or (None, r["home"]))[1]
        sc = by_espn.get((r["game_date"], ea, eh))
        if sc and sc["state"] in ("in", "post"):
            saved[r["game_id"]] = sc
            con.execute("INSERT OR REPLACE INTO scores VALUES (?,?,?,?,?,?)",
                        (r["game_id"], sc["state"], sc["detail"], sc["away"], sc["home"], now))
    con.commit()
    con.close()
    return saved


# NBA team notes: the "NBA Notes" and "NBA Team Habits" tabs of the notes sheet (filled from #nba-notes in Discord)
_GVIZ = "https://docs.google.com/spreadsheets/d/{}/gviz/tq?tqx=out:csv&sheet={}"


def _sheet_rows(tab: str, cache: Path) -> list[dict]:
    import requests
    text = None
    try:
        r = requests.get(_GVIZ.format(n.NOTES_SHEET_ID, tab.replace(" ", "%20")), headers=n.HEADERS, timeout=20)
        if r.status_code == 200 and not r.text.lstrip().startswith("<"):
            text = r.content.decode("utf-8-sig")
            cache.write_text(text, encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        n.log(f"[warn] {tab} unreachable ({e}); using last saved copy")
    if text is None and cache.exists():
        text = cache.read_text(encoding="utf-8")
    return list(csv.DictReader(io.StringIO(text))) if text else []


def _nkey(s) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def _nba_notes_index() -> tuple[dict, dict]:
    here = Path(__file__).parent
    notes, habits = {}, {}
    for row in _sheet_rows("NBA Notes", here / "nba_notes_cache.csv"):
        for k in [row.get("team"), row.get("covers_abbr")] + (row.get("aliases") or "").split(";"):
            if _nkey(k):
                notes.setdefault(_nkey(k), row)
    for row in _sheet_rows("NBA Team Habits", here / "nba_habits_cache.csv"):
        for k in (row.get("team"), row.get("covers_abbr")):
            if _nkey(k):
                habits.setdefault(_nkey(k), row)
    return notes, habits


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _attach_nba_notes(g: dict, side: str, abbr: str, notes: dict, habits: dict) -> None:
    full, espn = (NBA_TEAMS.get(abbr) or (abbr, abbr))
    keys = [_nkey(x) for x in (full, espn, abbr) if x]
    note = next((notes[k] for k in keys if k in notes), None) or {}
    g[f"{side}_notes"] = (note.get("notes") or "").strip()
    g[f"{side}_tag"] = (note.get("tag") or "").strip().upper()
    g[f"{side}_under"] = (note.get("under_notes") or "").strip()
    g[f"{side}_utag"] = (note.get("under_tag") or "").strip().upper()
    h = next((habits[k] for k in keys if k in habits), None)
    if h and (_num(h.get("games_logged")) or _num(h.get("no_foul_logged"))):
        g[f"{side}_habit"] = {k: h.get(k) for k in ("games_logged", "avg_time_left_sec", "avg_down_by", "earliest_start_sec",
                                                     "sec_left_per_point_down", "no_foul_logged")}
    else:
        g[f"{side}_habit"] = None


def export_nba() -> Path:
    import ncaab_espn
    today = _today()
    con = sqlite3.connect(Path(__file__).with_name("nba_odds.db"))
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM games ORDER BY game_date DESC, tip_et, away")]
    except sqlite3.OperationalError:
        rows = []
    con.close()
    rows = _window(rows, today)
    try:
        scores = _nba_scores(rows, today)
    except Exception as e:  # noqa: BLE001
        n.log(f"[warn] NBA scores skipped: {e}")
        scores = {}
    try:
        notes, habits = _nba_notes_index()
    except Exception as e:  # noqa: BLE001
        n.log(f"[warn] NBA notes skipped: {e}")
        notes, habits = {}, {}
    games = []
    for r in rows:
        g = {k: r.get(k) for k in BASE_COLS}
        for side in ("away", "home"):
            g[f"{side}_name"] = (NBA_TEAMS.get(r[side]) or (r[side],))[0]
            _attach_nba_notes(g, side, r[side], notes, habits)
        sc = scores.get(r["game_id"]) or {}
        g["state"] = sc.get("state") or ""
        g["result"] = ncaab_espn.grade(r, sc)
        games.append(g)
    return _write("nba", games)
