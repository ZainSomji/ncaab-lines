"""Self-check for rescheduled games: python test_reschedule.py"""
import sys; import os, tempfile; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ncaab_odds as n
from datetime import datetime, timedelta
_tmp = tempfile.mkdtemp(); n.DB_PATH = os.path.join(_tmp, "t.db"); n.LOG_PATH = n.Path(_tmp, "log.txt")

now = datetime.now(n.ET).replace(microsecond=0)
def game(gid, tip, status="pre"):
    q = {"line": -3.5, "away": -110, "home": -110}
    return {"game_id": gid, "away": "A", "home": "B", "away_rank": None, "home_rank": None,
            "away_conf": None, "home_conf": None, "status": status, "tip_et": tip.isoformat(),
            "open": {}, "books": {"DraftKings": {"spread": q, "total": {"line": 140.5, "away": -110, "home": -110},
                                                 "moneyline": {"away": -150, "home": 130}}}}
S = n.SHARP_BOOKS
n.record({"1": game("1", now + timedelta(hours=3))}, S)          # first seen tonight
n.record({"1": game("1", now + timedelta(days=2))}, S)           # postponed 2 days
n.record({"2": game("2", now + timedelta(hours=3))}, S)
n.record({"2": game("2", now + timedelta(hours=4))}, S)          # 1 h shift: ignored
c = n.db()
r1 = c.execute("select tip_et, game_date, status from games where game_id='1'").fetchone()
r2 = c.execute("select tip_et from games where game_id='2'").fetchone()
assert r1[0] == (now + timedelta(days=2)).isoformat() and r1[1] == n.slate_date(r1[0]) and r1[2] == "pre", r1
assert r2[0] == (now + timedelta(hours=3)).isoformat(), r2
# locked 'started' game later shows on a new date (after 6 AM only)
c.execute("update games set status='started', tip_et=? where game_id='2'", ((now - timedelta(hours=1)).isoformat(),)); c.commit()
n.record({"2": game("2", now + timedelta(days=1))}, S)
r2 = c.execute("select status, tip_et from games where game_id='2'").fetchone()
if now.hour >= n.SLATE_CUTOFF_HOUR: assert r2 == ("pre", (now + timedelta(days=1)).isoformat()), r2
else: assert r2[0] == "started", r2
# final on the board never re-dates
n.record({"1": game("1", now + timedelta(days=5), status="final")}, S)
assert c.execute("select tip_et from games where game_id='1'").fetchone()[0] == (now + timedelta(days=2)).isoformat()
print("ok", now)
