# cleaners

English · [Português](README.pt-BR.md)

Automatic repository maintenance. Each **cleaner** looks for one kind of problem, starts by only noting what it would do, and earns autonomy little by little, one repository at a time.

The project has two parts:

- **the factory**, which makes a new cleaner and tests whether it gets things right;
- **the runner**, which runs cleaners on a repository of yours.

Script-only cleaners run in `shadow` (local notes) or `report` (GitHub issues). Neither edits the target checkout. Cleaners do not use AI models, send digests, open fix PRs, merge or run on a schedule yet. A scheduled run can only be [rehearsed](#rehearse-a-scheduled-run).

You need Python 3.11 or newer and git. There is nothing to install.

## Run the example cleaner

`docs-refs` finds broken links in documentation.

1. From this project's folder, run the command below. Replace `../your-repo` with the path to the repository you want to set up.

   ```sh
   python3 cleaner.py init ../your-repo
   ```

   The command uses Git-tracked names to identify languages, documentation and possible docs checks. If readable Markdown exists, it recommends `docs-refs` in `shadow`. Choose which providers may read the project (`claude`, `codex` or `both`). Enter cancels. It validates and creates `.cleaners.toml` at the root without replacing an existing file, committing or using the network. Local creation needs a system with directory-relative file creation, such as Linux or macOS.

   Review the exclusions before running. They cover common names such as `.env*`, `*.pem` and `secrets` folders and can miss sensitive data with other names. To set up the file by hand, here is a minimal example with Claude:

   ```toml
   [privacy]
   providers = ["claude"]
   never_read = [".env*"]

   [cleaners.docs-refs]
   enabled = true
   level = "shadow"
   ```

   `never_read` lists the files whose content no cleaner receives; their names still reach it, in the list of the repository's files. Each item is a file or folder name, at any depth, in any letter case; use `*` (any part of a name), `**` (any folder) and `?` (one letter). Other pattern symbols are refused. A few very rare letters, such as those of ancient Greek and the ligatures (`ﬁ`), are matched only when written as in the file name. `providers` says which AI companies may read the repository; the field is required, but nothing is sent to them today, because the current cleaners are only code.

2. In this project's folder, which must be outside the repository you check, run:

   ```sh
   python3 cleaner.py run ../your-repo
   ```

   Replace `../your-repo` with the path of your repository.

The result shows on the screen and is kept here, in `runs/`: a text file with the findings and a line in `runs/ledger.jsonl` with the date, the outcome, the cost and whether the run counts as evidence for a higher level. Only a run of a committed cleaner, with nothing changed or new in this folder, in a repository with a remote address counts. Git ignores that folder. The runner looks only at files your repository's git already tracks (`git add`).

## Propose the configuration on GitHub

To open a setup PR on GitHub.com, supply `GH_TOKEN` or `GITHUB_TOKEN` in the environment with access to the selected repositories and write permission for Contents and Pull requests. Choose one command:

```sh
python3 cleaner.py init ../your-repo --pr
python3 cleaner.py onboard --owner pavani06
```

The first uses the local project's `origin`. The second walks the named owner's repositories the account can push to, skipping archived and disabled repositories. Both inspect file names on GitHub's default branch. They upload no local files. They skip repositories with an existing `.cleaners.toml` or no readable Markdown.

Each project gets its own provider choice. Read the proposal and type the full `owner/repository` name to create the `task/cleaners-init` branch and open a configuration-only PR. Enter skips that project. Check the exclusions in the PR before approving. If a step fails, the batch continues and exits with an error at the end. A branch already created remains for inspection and is never replaced. None of these commands merge, schedule or run cleaners.

## Report findings on GitHub

After reviewing the local findings, the owner can merge a PR in the target repository that replaces the cleaner section in `.cleaners.toml` with the following. Keep the privacy section. A missing or zero issue allowance refuses the run.

```toml
[cleaners.docs-refs]
enabled = true
level = "report"
outputs = { issue = 1 }
```

Run `python3 cleaner.py run ../your-repo` with the target checked out at the tip of its default branch on GitHub.com. Its `origin` determines where the issue goes. Set `GH_TOKEN` or `GITHUB_TOKEN` in the environment with access to that repository only, with Contents read and Issues read/write. Never put the token in the rules file.

The runner checks committed files, ignoring local edits. Local rules must match the commit. With no findings the runner makes no GitHub request, unless a cleaner names `inputs`. Otherwise it confirms the commit against GitHub and sends **all the lines the detector prints** to one issue. Use only trusted detectors whose output everyone with access to the issues may see. File names covered by `never_read` still reach the detector.

A repository can add an `issue_note` before the findings and request one existing `issue_label` on creation. Review the note as GitHub Markdown. To request a label, set `outputs = { issue = 1, label = 1 }` and use a token belonging to a user with push access. Keep the token's permissions as above. The runner checks access, the exact label name and that the label is active before creating the issue, then checks the returned label. See the [example rules](schema/example.cleaners.toml).

The runner prints the issue URL. It reuses an open issue with the same title, findings, note and any required label. If the same findings have a different note or the required label is missing, it stops with the issue URL for inspection. Changed findings can open a new issue. Old issues stay as they were. Run one copy at a time to avoid duplicates. A report above 65,536 characters stays local. A refusal or delivery failure exits with an error. If a request timed out, check the target before rerunning because GitHub may have created the issue.

Use a clone with the needed files already downloaded. Missing Git objects fail the run. A run excluded from promotion evidence can still publish. To return to local notes, set the level to `shadow` and remove `outputs`, `issue_note` and `issue_label` in the same rules change.

## Rehearse a scheduled run

`routine.py` runs one enrolled cleaner at its scheduled minute, at most once per slot. **Nothing calls it for you:** this project installs no timer. **It has no live destination either:** the command line never sends anything, so a check in `report` that succeeded with findings ends as `blocked`. When the check itself failed, the slot ends as `failed`. It needs Linux. Use a practice repository.

The whole path, seven simulated days included, runs offline against a make-believe GitHub:

```sh
python3 -m unittest discover -s tests -p test_pilot.py -v
```

To try the commands, commit the schedule in the practice repository's rules. The time is UTC and only a fixed minute and hour work, every day (`* * *`) or Monday to Friday (`* * 1-5`):

```toml
[cleaners.docs-refs]
enabled = true
level = "shadow"
schedule = "0 18 * * 1-5"
```

Enroll it with the same schedule and the repository's full path. The state folder must be outside every enrolled repository, and so must this project and its `runs/`, also when that is a link. `enroll` prints an id, which every other command takes:

```sh
python3 routine.py enroll ../routine-state /full/path/practice-repo docs-refs "0 18 * * 1-5"
python3 routine.py tick ../routine-state <id>
python3 routine.py status ../routine-state
```

`tick` runs the cleaner only in its scheduled minute. At any other time it says that nothing was due. It prints the slot, how it ended and a fixed reason. The findings go to `runs/`, as in a manual run. When something there already has the name of the new note, or the ledger is not an ordinary file before the run, the slot ends as `blocked`, nothing is sent and what was there stays as it was. A minute that passed without a `tick` shows in `status` as `missed` and is never replayed. An attempt that was cut short, or whose report may exist without proof, holds the id: later slots end as `blocked` until someone settles it.

Stopping `tick`, with Ctrl+C or a signal, ends that process. Later scheduled work starts in a new one, from what was saved.

In the rehearsal, where there is a make-believe destination, every answer and stored reason says `simulated`.

`value` sums up what the cleaner was worth in one repository, named as in the ledger:

```sh
python3 routine.py value ../routine-state <id> github.com/owner/practice-repo records.json
```

The last file is yours and has exactly these three lists. The fields of each record are in `summarize`, in [outcomes.py](outcomes.py). What you leave out counts as unknown, never as zero:

```json
{"observations": [], "judgments": [], "minutes": []}
```

**To pause,** use `pause`. An attempt already running goes on. `resume` replays nothing.

**To go back,** pause, settle what is held and retire the id. Look at the destination before you settle a slot: `resolve` only acknowledges it as `failed` or `blocked` and never counts it as delivered. Take the slot from `status`. A retired id keeps its history and never runs again:

```sh
python3 routine.py pause ../routine-state <id>
python3 routine.py resume ../routine-state <id>
python3 routine.py resolve ../routine-state <id> 2026-12-28T18:00:00+00:00 failed "no report at the destination"
python3 routine.py retire ../routine-state <id>
```

What this does not promise: that anything runs by itself, that a report reaches GitHub or that time is saved, because no real run has shown it. After an attempt that was cut short, `created` means that the destination has exactly one open issue with this report's text. Who opened it stays unknown, so look at the destination before you trust it. It can be wrong in three rare cases:

- The process stopped after the destination answered and before that reply was saved. The reply is lost, even one that named another issue.
- The save of the report failed after its rename, then the removal of the saved report failed, then the routine's own answer could not be stored. Nothing was sent, and somebody else's identical issue is taken for this report.
- The report was sent, the save of its reply failed, then the removal of the saved report failed, then the routine's own answer could not be stored. The reply is lost, even one that named another issue.

Two copies of one repository, each with its own id, can report the same finding twice. A run that was killed can leave a `tmp` folder in the state folder. Delete it once nothing is running. After an error, read `status` before you try again.

## Make your own cleaner

Example: a cleaner that finds forgotten `FIXME` notes.

1. Create the mold:

   ```sh
   python3 cleaner.py new fixme
   ```

2. Fill in the card, `cleaners/fixme/cleaner.toml`. It states the problem and holds test cases: small make-believe repositories and the exact lines the cleaner must print for each. It needs at least one case with a problem and one without.

   ```toml
   problem = "A FIXME note left in a file."

   [cases.planted]
   expected = ["app.py:2: FIXME left behind"]
   [cases.planted.files]
   "app.py" = "x = 1\n# FIXME: check this\n"

   [cases.clean]
   expected = []
   [cases.clean.files]
   "app.py" = "x = 1\n"
   ```

3. Write the detector, `cleaners/fixme/detect.py`. It prints one line per problem and stays silent when there is none:

   ```python
   import sys
   from pathlib import Path

   for path in sys.stdin.read().splitlines():
       if not Path(path).is_file():
           continue  # a never_read file: its name is listed, its content is not here
       lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
       for number, line in enumerate(lines, 1):
           if "FIXME" in line:
               print(f"{path}:{number}: FIXME left behind")
   ```

4. Test it. Go on only when every case says `ok`; `run` tests it again each time and refuses a cleaner that fails:

   ```sh
   python3 cleaner.py test fixme
   ```

5. Turn it on in your repository's `.cleaners.toml` and run it as in the example above:

   ```toml
   [cleaners.fixme]
   enabled = true
   level = "shadow"
   ```

A cleaner can also read GitHub data. Its card names what it needs: `inputs = ["github.pulls"]`, with `github.issues`, `github.milestones` and `github.branches` as the other names. **What the engine owes:** before the detector runs, `cleaner.py run` reads those sections from GitHub, changing nothing there, with the token in `GH_TOKEN` or `GITHUB_TOKEN`, and puts them in `.cleaners-input/github.json` in the temporary copy, in the format `cleaners.github/1`. A section that is there is complete. When one cannot be completed, the run is recorded as `failed`. When the check of such a cleaner fails, no issue is opened, even with findings. The detector never gets the token, the file is not in the list it receives, and a repository that tracks anything named `.cleaners-input` is refused. **What the detector owes:** it opens no network and asks no clock, because "now" is `collected_at`. It refuses a `schema` it does not know and a missing section it needs: a non-zero exit with one line of reason. It skips `.cleaners-input/` in its list, where a test case does show it. It prints a character that would break a line, which a branch name may hold, as its escape. A test case with `refuses = true` in place of `expected` passes only when the detector refuses. A scheduled run collects nothing yet, so there such a cleaner ends as `failed` when every required name is listed in the key below.

**Your repository decides.** A cleaner whose card names at least one input also needs the key `cleaners.<id>.inputs` in the repository's `.cleaners.toml`, in its own section, with every name its card has: `inputs = ["github.pulls"]`. When one is missing, nothing is collected from GitHub for its detector, the detector does not start and the run is recorded as `blocked`; the others run as usual. Listing more than the card names gives it nothing more. To take the permission back, remove the key.

## What protects your repository

- The detector runs in a temporary copy, without the `never_read` files and without symbolic links.
- From your session's environment variables it receives only `PATH`, the list of folders where programs live, plus two fixed Python settings (`PYTHONUTF8` and `PYTHONDONTWRITEBYTECODE`) that hold nothing of yours. The others, where passwords and tokens often are, are not passed on.
- If it breaks or takes more than five minutes, the run is recorded as failed, never as "nothing to do". The same goes for a tracked file with a line break in its name, which a detector cannot receive.

This prevents accidents, but it is not a cage: a detector is an ordinary program, with the same access to the computer that you have. Read the code of someone else's cleaner before you run it.

## What we expect from it

[Path to autonomy](docs/vision.md) (in Portuguese) explains the five proposed missions and how to judge progress.

Goals, not a description of what works today.

1. **Less work for the owner.** Maintenance problems show up without the owner looking for them, and looking after the cleaners takes less time than they save. How to measure this is still open.
2. **Findings you can trust.** Of every 10 findings the owner judges, at most 2 are false. The number is a starting point, not a validated threshold.
3. **No harm.** No cleaner goes beyond what the repository allows. One that tries stops at once and comes back, at a lower level, only with the owner's approval.
4. **Autonomy with proof.** A cleaner moves up a level only on its own record and with the owner's approval.

## Working on this project

- Formats of `.cleaners.toml` and of the ledger, and the autonomy levels: [schema/README.md](schema/README.md)
- Tests: `python3 -m unittest discover -s tests`
- Rules for agents: [AGENTS.md](AGENTS.md)

## License

[MIT](LICENSE): use it, change it and share it, keeping the copyright notice.
