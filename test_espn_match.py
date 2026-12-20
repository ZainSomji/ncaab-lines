"""Self-check for matching our games to ESPN's: python test_espn_match.py"""
import sys, os, tempfile; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ncaab_odds as n
_tmp = tempfile.mkdtemp(); n.DB_PATH = os.path.join(_tmp, "t.db"); n.LOG_PATH = n.Path(_tmp, "log.txt")
import ncaab_espn as e
from ncaab_dashboard import team_key

today = n.slate_date(e.datetime.now(n.ET).isoformat())
def team(i, name, loc, mascot): return {"team": {"id": i, "displayName": name, "location": loc, "name": mascot}}
def ev(i, date, away, home):
    return {"id": i, "date": date, "competitions": [{"competitors": [dict(away, homeAway="away"), dict(home, homeAway="home")]}],
            "status": {"type": {"state": "in", "shortDetail": "1st"}}}
tip = f"{today}T19:00:00-05:00"
events = [ev("1", f"{today}T19:00-05:00", team("152", "NC State Wolfpack", "NC State", "Wolfpack"),
             team("145", "Ole Miss Rebels", "Ole Miss", "Rebels")),
          # same mascots, hours later: never taken for a mascot-only match
          ev("2", f"{today}T23:30-05:00", team("9", "Nevada Wolfpack", "Nevada", "Wolfpack"),
             team("2439", "UNLV Rebels", "UNLV", "Rebels"))]
e._get = lambda url: {"events": events}
rows = [{"game_id": "g1", "game_date": today, "tip_et": tip, "away": "NCST", "home": "MISS", "away_conf": "ACC", "home_conf": "SEC"},
        {"game_id": "g2", "game_date": today, "tip_et": f"{today}T12:00:00-05:00", "away": "XAVI", "home": "YALE",
         "away_conf": "A", "home_conf": "B"}]
names = {team_key("NCST", "ACC"): "North Carolina State Wolfpack", team_key("MISS", "SEC"): "Mississippi Rebels",
         team_key("XAVI", "A"): "Xavier Wolfpack", team_key("YALE", "B"): "Yale Rebels"}
schools = {team_key("NCST", "ACC"): "North Carolina State", team_key("MISS", "SEC"): "Mississippi",
           team_key("XAVI", "A"): "Xavier", team_key("YALE", "B"): "Yale"}
out, known = e.update_scores(rows, names, schools, team_key)
assert out["g1"]["espn_id"] == "1", out
assert "g2" not in out, out          # mascots match but the tip is 7+ hours off
assert known[team_key("NCST", "ACC")] == "152" and known[team_key("MISS", "SEC")] == "145", known
print("ok")
