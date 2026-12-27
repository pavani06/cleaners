# Verification lab

The tools that prove a change in this repo works, one line each.

- tests · proves: the validator accepts both examples and refuses each fault the formats name · run: `python3 -m unittest discover -s tests` · where: tests/test_validate.py
- runner tests · proves: a shadow run leaves the target repo as it was, keeps never_read files and every environment variable of the session but PATH from the detector, records detector failures, refuses a cleaner that fails its own cases, counts only identifiable runs as evidence, and checks issue permissions, delivery and reuse against simulated GitHub responses · run: `python3 -m unittest discover -s tests` · where: tests/test_cleaner.py
- onboarding tests · proves: local setup preserves existing files and generates runnable shadow rules, and simulated GitHub requests create configuration PRs only after per-repo confirmation · run: `python3 -m unittest discover -s tests` · where: tests/test_cleaner.py and tests/test_onboarding.py
- validator · proves: a rules file or a run ledger follows its format; exit 1 with one line per fault · run: `python3 schema/validate.py rules|ledger <file>` · where: schema/validate.py
- guide tests · proves: the English and the Portuguese guide give the same commands and files · run: `python3 -m unittest discover -s tests` · where: tests/test_guides.py
- planted cases · proves: each cleaner's detector prints exactly the expected lines for its planted repos, and nothing for a clean one · run: `python3 cleaner.py test` · where: cleaner.py
- docs check · proves: each relative link in tracked Markdown names a tracked file, and each tracked .md file is reachable from AGENTS.md or CLAUDE.md · run: `python3 scripts/check_docs.py` · where: scripts/check_docs.py
