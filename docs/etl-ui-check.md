# ETL UI check (step C)

Jenkins job `qa-etl-ui-verify` (Pipeline, script path `Jenkinsfile.etl-ui`, branch `feature/etl-ui-verify`), 8:00 PM IST.

1. Copies `verdicts.json` from tonight's `qa-after-etl-tests` build (Copy Artifact plugin).
2. `bin/etl-ui-cases.py` writes one read-only case per RED/CHECK post item: `cases/ETL-<build>-<n>.md`
   (account name + id, brand name + id, channel, dates, post id, metric, before/after, decision rules). Max 6 by default.
3. `bin/ci-runner.sh` runs them like any Magpie set (dev login, headless chromium, same rules).
4. `bin/etl-ui-summary.py` reads `ETL_UI_CALL` / `ETL_UI_VALUES` from each report and posts `[ETL] UI check of build N`.

Calls: Bug, Possible bug, Not an issue, Needs human. X posts usually end as Needs human (x.com blocks logged-out reads).
Feed alerts (collection stopped) are not UI-checked: they are a CS task.

Run one by hand: Build with Parameters, AFTER_BUILD=<after build number>, MAX_ITEMS=1.
