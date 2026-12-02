"""Data for the LSB site's Live Dashboard: one JSON file per league in site/lines/.

    site/lines/ncaab.json   NCAAB games with lines, results, notes, BPI and team stats
    site/lines/nba.json     NBA games with lines and results

Each file holds a few days back and every upcoming game the tracker has, so the site
can show yesterday / today / tomorrow without the 3 MB dashboard page.
"""
from __future__ import annotations

import json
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
    games = []
    for r in rows:
        g = {k: r.get(k) for k in BASE_COLS}
        for side in ("away", "home"):
            g[f"{side}_name"] = (NBA_TEAMS.get(r[side]) or (r[side],))[0]
        sc = scores.get(r["game_id"]) or {}
        g["state"] = sc.get("state") or ""
        g["result"] = ncaab_espn.grade(r, sc)
        games.append(g)
    return _write("nba", games)
