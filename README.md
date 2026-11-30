# NCAAB lines dashboard

Live page: https://zainsomji.github.io/ncaab-lines/

GitHub Actions (`.github/workflows/track.yml`) runs `cloud_run.py` about every 10 minutes:
it saves the sharp-book average lines from Covers, matches the team notes from the Google
Sheet, rebuilds the dashboard and publishes it with GitHub Pages. Saved lines live in
`ncaab_odds.db` on the `data` branch.

To run an update right away: Actions tab -> "Track NCAAB lines" -> Run workflow.

Final scores and power rankings come from ESPN's public scoreboard and BPI feeds (`ncaab_espn.py`).

Each team in the game list also shows its **season free-throw %** and **defensive rating** (points allowed per
100 possessions; lower is better), both from ESPN's team stats and schedule. Possessions are estimated the
usual way (FGA - OREB + TO + 0.475 x FTA). Every D-I team is re-read about every 12 hours (teams playing
today first), so the rating can be ranked across all of D-I.
Scores are saved in `ncaab_odds.db` once a game is final; each team's BPI rank (shown next to its name) is re-read every 3 hours. Games ESPN
couldn't be matched to are listed in `tracker_log.txt` ("couldn't match").
