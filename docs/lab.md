# Verification lab

The tools that prove a change in this repo works, one line each.

- tests · proves: the validator accepts both examples and refuses each fault the formats name · run: `python3 -m unittest discover -s tests` · where: tests/test_validate.py
- runner tests · proves: a shadow run leaves the target repo as it was, keeps never_read files and every environment variable of the session but PATH from the detector, records detector failures, refuses a cleaner that fails its own cases, counts only identifiable runs as evidence, and checks issue permissions, delivery and reuse against simulated GitHub responses · run: `python3 -m unittest discover -s tests` · where: tests/test_cleaner.py
- onboarding tests · proves: local setup preserves existing files and generates runnable shadow rules, and simulated GitHub requests create configuration PRs only after per-repo confirmation · run: `python3 -m unittest discover -s tests` · where: tests/test_cleaner.py and tests/test_onboarding.py
- validator · proves: a rules file or a run ledger follows its format; exit 1 with one line per fault · run: `python3 schema/validate.py rules|ledger <file>` · where: schema/validate.py
- guide tests · proves: the English and the Portuguese guide give the same commands and files · run: `python3 -m unittest discover -s tests` · where: tests/test_guides.py
- routine tests · proves: an enrolled check runs at most once per slot, an uncertain one holds its id, and a moved target is never run · run: `python3 -m unittest discover -s tests -p test_routine.py -v` · where: tests/test_routine.py
- delivery tests · proves: a report counts as delivered only after a later read confirms that one issue, and a lost reply never causes a second write · run: `python3 -m unittest discover -s tests -p test_delivery.py -v` · where: tests/test_delivery.py
- outcomes tests · proves: the value summary has exact counts and minutes and calls what nobody measured unknown · run: `python3 -m unittest discover -s tests -p test_outcomes.py -v` · where: tests/test_outcomes.py
- scheduled rehearsal · proves: one scheduled attempt works end to end offline, with real detectors, commits and killed processes, a simulated GitHub and a given clock, over seven simulated days and two targets, and never writes through a file or link that was there before; it needs Linux, schedules nothing and says nothing about a live destination · run: `python3 -m unittest discover -s tests -p test_pilot.py -v` · where: tests/test_pilot.py; pause and rollback are in [the guide](../README.md#rehearse-a-scheduled-run)
- planted cases · proves: each cleaner's detector prints exactly the expected lines for its planted repos, and nothing for a clean one · run: `python3 cleaner.py test` · where: cleaner.py
- docs check · proves: each relative link in tracked Markdown names a tracked file, and each tracked .md file is reachable from AGENTS.md or CLAUDE.md · run: `python3 scripts/check_docs.py` · where: scripts/check_docs.py
