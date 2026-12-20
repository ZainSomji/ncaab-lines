# NCAAB lines dashboard

Live page: https://zainsomji.github.io/ncaab-lines/

GitHub Actions (`.github/workflows/track.yml`) runs `cloud_run.py` about every 10 minutes:
it saves the sharp-book average lines from Covers, matches the team notes from the Google
Sheet, rebuilds the dashboard and publishes it with GitHub Pages. Saved lines live in
`ncaab_odds.db` on the `data` branch.

To run an update right away: Actions tab -> "Track NCAAB lines" -> Run workflow.

Final scores and power rankings come from ESPN's public scoreboard and BPI feeds (`ncaab_espn.py`).

Each team in the game list also shows its **PPG, pace, free-throw % and defensive rating** (points allowed per
100 possessions; lower is better), each with its D-I rank, as listed on theScore's team stats page
(`thescore.com/ncaab/teams/{id}/stats`). Teams playing today or later are re-read every 6 hours, today's
games first. theScore and ESPN names are matched through the BPI list; the few that differ are in
`SCORE_ALIAS` in `ncaab_espn.py`.
Scores are saved in `ncaab_odds.db` once a game is final; each team's BPI rank (shown next to its name) is re-read every 3 hours. Games ESPN
couldn't be matched to are listed in `tracker_log.txt` ("couldn't match"). Games are matched on names, or on both mascots when ESPN's tip is within 90 minutes of ours (NC State @ Ole Miss, 2026-12-19); self-check: `python test_espn_match.py`. An unmatched game exports with an empty `state`, which the LSB health check reports.

## NBA and the LSB Live Dashboard

The same tracker also follows Covers' NBA board (`nba_odds.db`, same opening/closing-line rules). Each run writes `site/lines/ncaab.json` and `site/lines/nba.json` (a few days back plus upcoming games, with lines, results, and for NCAAB notes, BPI and team stats); the workflow publishes them as `lines/*.json` on main for the LSB site's Live Dashboard. Code: `lines_export.py`.
