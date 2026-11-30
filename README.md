# NCAAB lines dashboard

Live page: https://zainsomji.github.io/ncaab-lines/

GitHub Actions (`.github/workflows/track.yml`) runs `cloud_run.py` about every 10 minutes:
it saves the sharp-book average lines from Covers, matches the team notes from the Google
Sheet, rebuilds the dashboard and publishes it with GitHub Pages. Saved lines live in
`ncaab_odds.db` on the `data` branch.

To run an update right away: Actions tab -> "Track NCAAB lines" -> Run workflow.

Final scores and power rankings come from ESPN's public scoreboard and BPI feeds (`ncaab_espn.py`).

Each team in the game list also shows its **season free-throw %** (ESPN team stats, re-read every 12 hours for
teams playing today or later, today's games first) and its **defensive rating**: Barttorvik's adjusted
defensive efficiency, the points it allows per 100 possessions adjusted for opponents (lower is better),
with its rank out of 365. Barttorvik names are matched to ESPN teams through the BPI list; the few that
differ are in `TORVIK_ALIAS` in `ncaab_espn.py`.
Scores are saved in `ncaab_odds.db` once a game is final; each team's BPI rank (shown next to its name) is re-read every 3 hours. Games ESPN
couldn't be matched to are listed in `tracker_log.txt` ("couldn't match").
