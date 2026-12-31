# AGENTS.md: cleaners

Automatic repository maintenance by agents: each cleaner does one kind of upkeep in its user's repos and earns autonomy per competence and per repo. Today script-only cleaners run at three levels. `shadow` keeps findings local. With an issue allowance, `report` can open one GitHub issue per cleaner and run on the target’s default branch. With a pull request allowance, `propose` can open one pull request that corrects one finding and that only the owner merges, in a run of the clock (`routine.py clock run`) alone; `cleaner.py` makes and tests cleaners and runs the other two by hand. None edits the target checkout. The detector and the fixer work in temporary copies, deleted at the end, and the notes and the ledger line go to the git-ignored `runs/` beside the program that ran: here, or in `<home>/engine/<revision>/` for a run of the clock. `cleaners/docs-refs/` is the first one. The repo also holds the formats ([schema/README.md](schema/README.md)) with their validator.

- Default branch: `main` · Stack: Python 3.11+ standard library only · Maintainer: @pavani06 · Docs start at: [README.md](README.md)
- Resume: [docs/status.md](docs/status.md) says where we are and who owns keeping it true · [docs/operations.md](docs/operations.md) says how the project evolves, mission contracts included

## Initiative
Keep the maintainer's repositories healthy with little work from them.
- We'll know it worked when goals 1 to 3 of [What we expect from it](README.md#what-we-expect-from-it) hold: looking after the cleaners takes less time than they save, at most 2 of every 10 judged findings are false, and no cleaner goes beyond what its repository allows.
- Before drafting or revising a mission, read the [project vision](docs/vision.md). Cite the outcome and the evidence of progress in the contract. Check the current milestone and approved scope separately.

## Project
- Owner and decider: @pavani06
- Done when (engine): the ladder to `propose` has run end to end in a staging repository on a prepared case, and a second cleaner of another kind has passed the same lab qualification, on that same engine release, with no change outside `cleaners/<id>/`.
- Production proof (operations, no project gate): one cleaner has proposed a fix for a genuine problem in one of the maintainer's repositories at `propose` and the maintainer has merged that pull request; it is reported when it happens and blocks no milestone.
- Next step: the open [GitHub milestone](https://github.com/pavani06/cleaners/milestones) with the nearest due date; when none has one, the first whose `Starts after:` fact has happened. On a tie, the one with the lowest number. Engine and catalog work proceed in parallel. A milestone's title is an outcome; it has a due date the owner gave, or a `Starts after:` line that names the fact it waits for, and its description has a `Done when:` line and a `Decider:` line, plus an `Evidence:` line with links when it closes.
- An issue has a `Done when:` line and sits in the milestone it serves; one that serves only the initiative says how in a `Serves:` line.

## T3 conversations
Keep the next action visible on a phone. In the Cleaners project, use `ACTION · Cleaners · short topic` in pt-BR for owner-facing threads. Lead with `DECIDIR` for an owner choice, `AGIR` for an owner task, `AGUARDAR` for a dependency, `ACOMPANHAR` for progress or a result to read, and `ROTINA` for a scheduled report. Keep the topic recognizable across handovers and leave private details and succession numbers out.

- Check the title at the first reply and when the next action changes. If needed and permitted, rename only this thread with `t3_thread_update`. Respect explicit owner titles and read-only runs. When already authorized to open a successor, pass its title at launch with automatic generation off and keep the required first message intact.
- Open each work update with the goal, latest verified change, who acts next and when, and what the owner needs to do, if anything. Keep it to a few lines in the existing reply format, with evidence below. Fixed reports, handover lines and scheduled task contracts take precedence.

## Build and test
- Setup: nothing to install.
- Test: `python3 scripts/run_tests.py` (exit 0 before any PR leaves draft). It runs what `python3 -m unittest discover -s tests` finds, side by side, within the limits that [docs/lab.md](docs/lab.md) names; where a contract names that serial command, run that one.
- Cleaners' planted cases: `python3 cleaner.py test`
- Lint / typecheck: none
- Docs check: `python3 scripts/check_docs.py`
- Lab: [docs/lab.md](docs/lab.md) lists the verification tools; a PR that adds, renames or retires one updates it.
- CI: `.github/workflows/checks.yml` runs the docs check, the planted cases and the tests above on Python 3.11 and 3.12 for every pull request and push to `main`; which checks are required is branch protection, the owner's to set

## Catalog
The cleaners in `cleaners/<id>/`. Before you create or change one, read [docs/catalog.md](docs/catalog.md): the done criteria, the line format and the snapshot.
- A catalog change touches only `cleaners/<id>/cleaner.toml`, `cleaners/<id>/detect.py` and, for a cleaner that fixes, `cleaners/<id>/fix.py`, which the detector's rules below also bind. Any other path is an engine change with its own task. The detector imports the standard library only and reads no clock, and its reviewer reads the whole file, because a merged detector is a program every test run executes.
- Write it on the bench: a worktree of your own, because `cleaner.py new` creates the folder beside the tool, and a new file that git sees in the main checkout turns every run's `version` to `-dirty` and stops a fleet's dispatch.
- Catalog PRs merge one by one, as `## Merge` says: their own checks and reviews at their head, and a current test merge. There is no batch and no window.
- A cleaner on `main` runs nowhere. It reaches a repository through the approved revision and that repository's rules PR, both the owner's.

## Review path
- Diff base for reviews: `origin/main` after `git fetch`.
- A change that touches a surface below also gets a second review, by a model of another provider than the first.

## Risk surfaces
- external-effect: `schema/validate.py` (the gate every target repo's rules file and every ledger line must pass; a check it loses lets a cleaner run with a rule nobody approved)
- external-effect: `.agent-kit.toml` (settings the maintainer's merge tool reads, shell lines it runs before and after a merge among them; the file does not exist today)

## Privacy
- Reviewers and subagents get tracked files only (`git ls-files`). Git-ignored data is never opened, pasted or sent to any model or provider.
- Sensitive data in this repo: none, and none enters it, a PR or an issue.
- A run ledger line holds metadata only ([schema/README.md](schema/README.md)): no text, path or secret from a target repo.
- A fact only a git-ignored file could answer is asked of the person you work for, not looked up.

## Domain language and decisions
- Glossary: `GLOSSARY.md` (language: en). Not created yet; create it with its first entry. · ADRs: [docs/adr/README.md](docs/adr/README.md) (language: en); a change that contradicts one says so in its PR.
- The level names in [schema/README.md](schema/README.md) are the terms for a cleaner's autonomy: use them exactly.

## Branches and worktrees
- Branch names: `issue/<N>-<slug>` (`task/<slug>` without an issue)
- Worktrees: `../cleaners-worktrees/`
- Commits: free-form, `Refs #N` in the footer when there is an issue

## Merge
- Method: squash
- A PR that touches `## Protected` below, or changes that list or the risk surfaces, merges only with the maintainer's word for its exact commit. Any other PR merges once its checks and reviews pass at its head and GitHub's test merge of it is current.

## Protected
- gate: `schema/**` (the formats and the validator that decide which rules a cleaner runs under)
- merge-guard: `.agent-kit.toml` (shell lines the maintainer's merge tool would run)

## Standing exceptions
- Fleet succession. Scope: the orchestrator of a task the agent-kit `fleet` skill runs in this repo, running in T3. Once its context use, measured or estimated as the `fleet` skill's Succession section says, passes the stop line in its fleet state, or three quarters of it when the number is a prose estimate, with nothing in flight and every merge it may already make under this project's rules carried out, it may open one successor with `t3_thread_launch` in this project, model and modes inherited, whose first message is exactly `Resume the fleet state at <path>. You are the successor of <id>.`; after 5 successions on one task it asks the owner before the next. It grants nothing else: no merge, no other thread, no deploy, no install, no paid call. Granted by @pavani06 on 2026-12-29 in the owner's Inbox, thread "Estrutura do Cleaners", message `msg_01MAZJ5YJFJA0GYHQTXA1HHVTJ` ("Para o projeto inteiro", answering "A coordenação da missão 2 do Cleaners pode abrir sozinha a conversa seguinte quando a dela encher?").

## Constraints
- Python standard library only; a new dependency needs the maintainer's word.
- A format changes in [schema/README.md](schema/README.md), `schema/validate.py`, the examples and the tests in the same PR.
