# cleaners

English · [Português](README.pt-BR.md)

Automatic repository maintenance. Each **cleaner** looks for one kind of problem, starts by only noting what it would do, and earns autonomy little by little, one repository at a time.

The project has two parts:

- **the factory**, which makes a new cleaner and tests whether it gets things right;
- **the runner**, which runs cleaners on a repository of yours.

Script-only cleaners run in `shadow` (local notes), in `report` (GitHub issues) or, on the clock alone, in `propose` ([one pull request with a fix](#let-a-cleaner-propose-a-fix), which only you merge). None edits the target checkout. Cleaners do not use AI models, send digests or merge yet. On Linux you can [rehearse](#rehearse-a-scheduled-run) a scheduled run and put a cleaner [on a schedule](#run-on-a-schedule).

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

The runner checks committed files, ignoring local edits. Local rules must match the commit. With no findings a run by hand makes no GitHub request, unless a cleaner names `inputs`. Otherwise it confirms the commit against GitHub and sends **all the lines the detector prints** to one issue. Use only trusted detectors whose output everyone with access to the issues may see. File names covered by `never_read` still reach the detector.

A repository can add an `issue_note` before the findings and request one existing `issue_label` on creation. Review the note as GitHub Markdown. To request a label, set `outputs = { issue = 1, label = 1 }` and use a token belonging to a user with push access. Keep the token's permissions as above. The runner checks access, the exact label name and that the label is active before creating the issue, then checks the returned label. See the [example rules](schema/example.cleaners.toml).

The runner prints the issue URL. It reuses an open issue with the same title, findings, note and any required label. If the same findings have a different note or the required label is missing, it stops with the issue URL for inspection. Changed findings can open a new issue. Old issues stay as they were. Run one copy at a time to avoid duplicates. A report above 65,536 characters stays local. A refusal or delivery failure exits with an error. If a request timed out, check the target before rerunning because GitHub may have created the issue.

Use a clone with the needed files already downloaded. Missing Git objects fail the run. A run excluded from promotion evidence can still publish. To return to local notes, set the level to `shadow` and remove `outputs`, `issue_note` and `issue_label` in the same rules change.

## Rehearse a scheduled run

`routine.py` runs one enrolled cleaner at its scheduled minute, at most once per slot. In a rehearsal **nothing calls it for you,** and **there is no live destination either:** `tick` never sends anything, so a check in `report` that succeeded with findings ends as `blocked`. When the check itself failed, the slot ends as `failed`. It needs Linux. Use a practice repository. For runs that start by themselves and reach GitHub, see [Run on a schedule](#run-on-a-schedule).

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

Enroll it with the same schedule and the repository's full path. The state folder must be outside every enrolled repository, and so must this project and its `runs/`, also when that is a link. `enroll` prints an id, which `tick` and the commands about one enrollment take:

```sh
python3 routine.py enroll ../routine-state /full/path/practice-repo docs-refs "0 18 * * 1-5"
python3 routine.py tick ../routine-state <id>
python3 routine.py status ../routine-state
```

`tick` runs the cleaner only in its scheduled minute. At any other time it says that nothing was due. It prints the slot, how it ended and a fixed reason. The findings go to `runs/`, as in a manual run. When something there already has the name of the new note, or the ledger is not an ordinary file before the run, the slot ends as `blocked`, nothing is sent and what was there stays as it was. A minute that passed without a `tick` shows in `status` as `missed` and is never replayed. An attempt that was cut short, or whose report may exist without proof, holds the id: later slots end as `blocked` until someone settles it.

Stopping `tick`, with Ctrl+C or a signal, ends that process. Later scheduled work starts in a new one, from what was saved.

In the rehearsal, where there is a make-believe destination, every answer and stored reason says `simulated`.

**To pause,** use `pause`. An attempt already running goes on. `resume` replays nothing.

**To go back,** pause, settle what is held and retire the id. Look at the destination before you settle a slot: `resolve` only acknowledges it as `failed` or `blocked` and never counts it as delivered. Take the slot from `status`. A retired id keeps its history and never runs again:

```sh
python3 routine.py pause ../routine-state <id>
python3 routine.py resume ../routine-state <id>
python3 routine.py resolve ../routine-state <id> 2026-12-28T18:00:00+00:00 failed "no report at the destination"
python3 routine.py retire ../routine-state <id>
```

What neither a rehearsal nor the clock promises yet: that reports reach GitHub day after day or that time is saved, because no real run has shown it. After an attempt that was cut short, or whose send met an error, `created` means that the destination has exactly one open issue with this report's text. Who opened it stays unknown, so look at the destination before you trust it. It can be wrong in four rare cases:

- The report never got there, because its send met an error or the process stopped just before it, and somebody else opened an identical issue. That issue is taken for this report.
- The process stopped after the destination answered and before that reply was saved. The reply is lost, even one that named another issue.
- The save of the report failed after its rename, then the removal of the saved report failed, then the routine's own answer could not be stored. Nothing was sent, and somebody else's identical issue is taken for this report.
- The report was sent, the save of its reply failed, then the removal of the saved report failed, then the routine's own answer could not be stored. The reply is lost, even one that named another issue.

Two copies of one repository, each with its own id, can report the same finding twice. A run that was killed can leave a `tmp` folder in the state folder. Delete it once nothing is running. After an error, read `status` before you try again.

## Run on a schedule

The clock runs a cleaner by itself, at the minute you choose, with no agent in between. It is a timer of systemd, the part of Linux that starts programs, and it calls this project's code directly. Before each run it brings a copy of its own up to the newest version of the repository on GitHub. It never touches the folders you work in. In `report`, what the cleaner finds goes to a real GitHub issue in the repository you name below, by the rules of [Report findings on GitHub](#report-findings-on-github). In `shadow`, it stays in the notes. In `propose`, it can become [a pull request](#let-a-cleaner-propose-a-fix).

One cleaner in one repository is a **pair**. Each pair has its own id and its own timer. Nothing is installed until you give the commands below, and they need Linux with systemd.

In each command, replace every `<...>`, signs included, with its value:

| Value | What it is | Where it comes from |
|---|---|---|
| `<home>` | The clock's folder, with the program, the copies, the token and the history. | You choose it: the full path of a new folder, outside every repository. |
| `<source>` | The folder of this project. | Its full path, which `pwd` prints there. |
| `<revision>` | The version of this project that you approved, 40 characters. | `git rev-parse HEAD`, in this project's folder, prints the one that is there now. |
| `<units>` | The units folder, where systemd looks for your timers. | The full path of `.config/systemd/user` in your personal folder. |
| `<owner/repo>` | The repository to check. | Its address on GitHub, after `github.com/`. |
| `<rules-hash>` | The fingerprint of the rules file that you approved, 64 characters. | Step 4 of Install looks it up. |
| `<id>` | The name of one pair, 32 characters. | `clock add` prints it, and `status` shows it again. |
| `<first-day>` | The first of the seven days to check, such as `2027-01-12`, in UTC. | The first day whose minute came after you turned the timers on. |

A refusal is one line that says why. After any other error, read `status` before you try again.

What to know before you start:

- **The machine must be awake at the minute,** with you signed in: systemd stops your timers when you sign out, unless `loginctl enable-linger` is on for your user. A minute that passed is `missed` and is never replayed.
- **What stops the runs of a pair until somebody acts.** `status` shows which one it is. `pause` stops them until `resume`. A rules file that differs in any byte from the one you approved stops every pair of that repository, until you approve the new one (step 4 of Install, once for each pair) or the approved bytes are back. A run that was cut short, or that does not know whether its report exists, stops them until you settle it (step 2 of Undo). A change in the program's folder, a commit in the clock's copy or another folder in its place stops them until that folder is as it was. A record of the pair's runs that cannot be read, or that has something twice, stops them until you undo the pair and install it again. A fixer that tried what the rules forbid stops them until [rules at a lower level](#let-a-cleaner-propose-a-fix) have run.
- **When the clock's own records are damaged.** The clock keeps its pairs and their slots in one file for each version. A command that cannot read what it needs there stops with an error: it sends no report and changes no record. A command that does not meet the damage still works, so `pause` can work where `clock run` does not. No command mends the file, and only `proof` reads all of these records (see Inspect). When `proof` prints `a state of this home could not be read`, stop the timers of this `<home>` with the `systemctl` line of Undo (`systemctl --user list-timers` shows them), keep the folder, look on GitHub for a report that may have gone out, and install in a new `<home>`.
- **The clock's runs are caged.** The detector, and a fixer like it, sees the copy, this project's cleaners and scripts, Python and the system's programs. It writes in the copy alone and has no network, no token and none of your other files. This holds for the clock alone, not for a run by hand, a rehearsal or `cleaner.py test`.
- **Do not move or copy `<home>` after an install.** Its records hold full paths, so a command in the new place could act on the old one.

### Install

1. Open a PR in the repository with the schedule in `.cleaners.toml`, and merge it. The time is UTC. Keep the privacy section. A schedule from Monday to Friday (`* * 1-5`) works too, but it never completes the seven days in a row that Inspect checks.

   ```toml
   [cleaners.docs-refs]
   enabled = true
   level = "report"
   schedule = "0 18 * * *"
   outputs = { issue = 1 }
   ```

2. Put the approved version of this project in the clock's folder. Give this command in this project's folder, which must already have that version (`git fetch` brings a new one). It prints nothing when it worked:

   ```sh
   python3 routine.py clock engine <home> <source> <revision>
   ```

3. Store the GitHub token. It needs access to the enrolled repositories only, with Contents read and Issues read/write. A cleaner that names `inputs` also needs read access to what it names. The command waits: paste the token, press Enter and then Ctrl+D. It prints nothing when it worked. The token stays in `<home>/token`, which only your user can read. To change it, give the command again:

   ```sh
   python3 <home>/engine/<revision>/routine.py clock token <home>
   ```

4. Install the pair. First look up the hash: give the command below with `0` in place of `<rules-hash>`. It refuses, as it should, and says `the rules file is not the approved one: at commit ... its hash is ...`. Open `.cleaners.toml` at that commit on GitHub. If you approve what it says, that hash is the value. Now give the command with it. The cleaner's name and the time in it are the ones of the rules in step 1. For another cleaner or another time, both change: here and in the rules.

   ```sh
   python3 <home>/engine/<revision>/routine.py clock add <home> <units> <owner/repo> docs-refs "0 18 * * *" <rules-hash>
   ```

   It prints the id of the pair. Keep it. The command first tries the cleaner in the cage, and refuses on a machine that does not allow one. Given again with the same values, it finishes an install that was cut short. Given again with the hash of a new rules file, the one at the tip of the default branch, it approves that file, and it keeps the id while that install is still active. Compare the id it prints with the one you kept. If it prints another id than the one you kept and you did not remove the pair, the clock may have lost the record of that install. Stop the old timer with the `systemctl` line of Undo and the id you kept, and look on GitHub for a report that may have gone out.

5. Turn the timer on. This is a command of the system, and yours to give:

   ```sh
   systemctl --user enable --now cleaners-<id>.timer
   ```

   `systemctl --user list-timers` then shows the pair's next run.

For another pair, repeat steps 1, 4 and 5. The token needs access to its repository too.

After an install, check the clock's records once. Give the last command of Inspect, `proof`, with today's date in UTC as `<first-day>`. It ends with exit code 1, because the seven days are not complete yet. Look only for the line `a state of this home could not be read`. If it is there, do what "When the clock's own records are damaged" says above.

### Pause

To stop the runs of a pair, use `pause`. A run that already started goes on. It prints nothing when it worked:

```sh
python3 <home>/engine/<revision>/routine.py pause <home>/state/<revision> <id>
```

To start them again, use `resume`. It also prints nothing, and it replays nothing. A minute that passed during the pause ends as `blocked`, or as `missed` when no run started, and that day does not count for the seven:

```sh
python3 <home>/engine/<revision>/routine.py resume <home>/state/<revision> <id>
```

### Inspect

To see every pair of this version, removed ones too, use `status`. It prints each id with `paused`, `held` and its slots, which are its scheduled minutes, each with how it ended, the `level` that its attempt recorded, or why none is shown, and, when a run said one, the reason. `suspended` says what suspends a pair, or `null`:

```sh
python3 <home>/engine/<revision>/routine.py status <home>/state/<revision>
```

A good slot is `noop` (nothing to report), `created` (a later look at GitHub found the issue of this report) or `reused` (the same issue was already open). `local_only` is a finding kept in the notes, of a cleaner in `shadow` or of one in `propose` that had nothing to propose. In `propose`, `created` and `reused` speak of a pull request. `missed`, `blocked` and `failed` mean that this minute's check did not run or did not finish, or that its report was not sent. `uncertain` and `interrupted` stop the pair until you settle them. The findings are in `<home>/engine/<revision>/runs/`.

For one line about the last day that had a slot, use `proof --daily`. For several pairs, write their ids one after another at the end:

```sh
python3 <home>/engine/<revision>/routine.py proof --daily <home> <first-day> <revision> <id>
```

The line looks like this:

```text
2027-01-13: 2 of 3 ended with nothing pending, noop 2, missed 1; 1 of 7 days complete
```

The first number is how many pairs had a complete day, as told below, and the words after it say how the slots of that day ended. The command counts seven days in a row from `<first-day>`. Until all seven are complete the command ends with exit code 1, also on a good day, so whoever passes the line on ignores that code.

For the whole proof, use `proof`. It prints one line for each slot of those days, or one for a day that has none, and then how many days are complete, all pairs together. It ends with exit code 0 only when all seven days are complete for every pair:

```sh
python3 <home>/engine/<revision>/routine.py proof <home> <first-day> <revision> <id>
```

The day of a pair is complete when all of this is true:

- It has exactly one slot, the scheduled one. A slot of another install of the same cleaner in the same repository, with another id or version, counts too, also when it was missed.
- The run started inside that minute, from the version you give and against the real GitHub.
- The rules had the level `report` and allowed at least one issue.
- It ended as `noop`, `created` or `reused` by itself. A slot that you or `clock settle` had to settle never completes a day.
- The number of issues it asked GitHub to open is known: none for `noop` and `reused`, and for `created` at least one and no more than the rules allow. When the send met an error, that number can be unknown, and `writes` shows `-`.
- Every record of it is there, once, and none contradicts another.

A pair given twice has no complete day. Neither has a pair whose record of runs cannot be read, has something twice or has a run with no slot. When a state of `<home>` is like that, in any version, no pair has one, and both forms add the line `a state of this home could not be read`. After a day that is not complete, count again from a later `<first-day>`.

### Undo

Do this for each pair. To change the schedule or the approved version, undo the pair and install it again: it gets a new id.

1. Pause it:

   ```sh
   python3 <home>/engine/<revision>/routine.py pause <home>/state/<revision> <id>
   ```

2. When `status` shows `held` as `true`, settle that slot first. `python3 <home>/engine/<revision>/routine.py clock settle <home> <id>` looks for the report on GitHub and never sends one. When it prints `created`, the slot is settled. When it does not, look at the repository's issues yourself and record what you saw, with the slot as `status` shows it: `python3 <home>/engine/<revision>/routine.py resolve <home>/state/<revision> <id> <slot> failed "no report at the destination"`. When nothing is held, go on. A slot at `propose` is settled [in another way](#let-a-cleaner-propose-a-fix).

3. Turn the timer off. This one too is a command of the system, and yours to give:

   ```sh
   systemctl --user disable --now cleaners-<id>.timer
   ```

4. Remove the pair. Wait for the minute after its last run, because in that same minute, and while a run goes on, the command refuses. It prints nothing when it worked:

   ```sh
   python3 <home>/engine/<revision>/routine.py clock remove <home> <units> <id>
   ```

The timer's files and the clock's copy are gone, with any change somebody made in that copy. If another folder was in the place of that copy, it stays there, and `clock add` refuses until you move that folder away. There is one exception: a copy that the clock itself made earlier, for this pair or for another, which somebody set aside and put there. `clock add` can take that one again, also when it only looks up the hash, and the changes made to its files are lost. The history, the program and the token stay in `<home>`. When no pair is left, revoke the token on GitHub, and before that [the one to propose](#let-a-cleaner-propose-a-fix), when the pair had one.

## Let a cleaner propose a fix

At `propose`, a pair of the [clock](#run-on-a-schedule) turns one finding into one pull request with the corrected files, and only you merge it. A pair has at most one open at a time. It opens no issue: what it cannot fix stays in the notes. Only the clock proposes: a run by hand and a rehearsal refuse this level. The cleaner needs a fixer, and a `ceiling` of `propose` or higher in its card.

To turn it on, with the clock installed as above:

1. Protect the default branch on GitHub. The token of step 3 can write to any branch without protection. The clock never writes to the default branch, but somebody else who got the token could.

2. In `.cleaners.toml`, by a PR that you merge, say which files the cleaner may write and give it the level and one pull request for each run. A path starts at the root of the repository. `*` and `?` stay inside one name, and a whole `**` stands for any folders. The pull request says which of its files are in `protected`.

   ```toml
   [paths]
   allow = ["src/**"]
   protected = ["src/version.py"]

   [cleaners.unused-imports]
   enabled = true
   level = "propose"
   schedule = "0 18 * * *"
   outputs = { pr = 1 }
   ```

3. Store a second token, for this pair alone. Make a fine-grained one for this repository only, with Contents read/write and Pull requests read/write, and nothing more. GitHub adds Metadata read by itself. The command waits as `clock token <home>` does, and the token stays in `<home>/tokens/`, which only your user can read:

   ```sh
   python3 <home>/engine/<revision>/routine.py clock token <home> <owner/repo> unused-imports
   ```

4. Approve the new rules, as in step 4 of Install. A pair that the clock did not have yet also needs its timer turned on, as in step 5 there.

The clock opens that token only when there is a finding and every check before that has passed. In a run of the clock, no detector or fixer can reach it. A pair that goes back to `report` never opens it, but the file stays until you take it away, which you can also do before you undo the pair. Then revoke the token on GitHub:

```sh
python3 <home>/engine/<revision>/routine.py clock token --remove <home> <owner/repo> unused-imports
```

The fix cases of a card run in `cleaner.py test` and before each run at `propose` only, never before a run at `shadow` or `report`.

**Your answer is the pull request.** Merge it to accept the fix. Close it without merging to refuse it: the same finding is then never proposed again, and it stays in the notes. In `status`, `created` is a new pull request that a later look confirmed, `reused` is one still open, and `local_only` means that nothing could be proposed: you had refused each finding before, or the fixer left it alone. The reason in `status` is short and never quotes your files. What else the run could keep is in a file that ends in `.abstained.txt`, beside the notes: why a finding was left alone, what a check refused, or the error that stopped the run. When the reason in `status` says that a branch holds another commit, delete that branch on GitHub.

**When a slot is `uncertain` or `interrupted`,** a pull request may exist. `clock settle` never settles a proposal. Look at the pull requests of the repository yourself, and settle the slot as `failed`, also when a pull request is there. In the place of `<what-you-saw>`, write what you found, such as `pull request 12 is open`:

```sh
python3 <home>/engine/<revision>/routine.py resolve <home>/state/<revision> <id> <slot> failed "<what-you-saw>"
```

The next run with a finding reads every pull request before it proposes again.

**What suspends a pair.** A fixer that names a file the rules do not let it write suspends its cleaner in that repository at once, and nothing is sent. So does a computer that stops while a fixer runs, or an error of the program while it judges the answer, although the cleaner may have done nothing wrong: `status` then gives the cause `undecided`. Under `suspended`, `status` shows the cause and what lifts it.

**How it returns.** Merge rules that give the cleaner a lower level: `report` with `outputs = { issue = 1 }`, or `shadow` without `outputs`. Approve them with `clock add` and let one run happen under them. After that run you may raise the level again, in the same way. Nothing else lifts it: not `resume`, a new install, a new version or time. When the cause is `unreadable`, look at the pair's file in `<home>/suspended/` and delete it yourself.

`proof` counts only days at `report`, so a day at `propose` never completes one.

## Judge and measure

You say which findings were right and how many minutes a pair of the clock cost and saved you. Give these commands on the computer of the clock, at any time, also while a run goes on. They write in `<home>/value/` alone, and nothing leaves the computer. A pair that you undo and install again keeps what you recorded. For `<revision>`, give an installed version that has these commands: it reads the older installs too. Once you give a judgment a reason, as below, a version from before the reasons refuses all that you recorded for that pair, and changes none of it.

To list the findings of a pair, use `judge`. Each line has a code, your verdict, with its reason in parentheses when you gave one, or `-` when you gave no verdict, and the finding. The ones still to judge come last:

```sh
python3 <home>/engine/<revision>/routine.py judge <home> <owner/repo> docs-refs
```

The list shows text of your repository, so keep it on your screen and do not have an agent run it.

To judge one finding, give the same command with `true` when the finding is right, or `false` when it is wrong, and then its code. To change your mind, judge it again: the last verdict counts.

```sh
python3 <home>/engine/<revision>/routine.py judge <home> <owner/repo> docs-refs false <code>
```

You may add one reason at the end of that command, in quotes and exactly as written here, such as `true <code> "right, good fix"`. Any other text is refused, and nothing is saved:

- `wrong detection`, only with `false`: there was no problem.
- `right, nothing to do`, only with `true`: the problem is real, and you choose to leave it.
- `right, wrong fix`, only with `true`: the problem is real, and the proposed fix is not the right one.
- `right, good fix`, only with `true`: the problem is real, and the proposed fix solves it.

A new judgment takes the place of the whole earlier one: without a reason, it leaves none. A reason is a note for you: it changes no count in the summary and nothing that a run does. Merging or closing a pull request records no judgment, so give yours here.

Identical lines in the notes count as one finding, even if they came from different files. When the text changes, it is a new finding. A change of line number alone keeps the code unless the file name or the printed link contains a colon followed by a space, as in `a: b.md`. In that case the line number counts too, so the same link on two lines gives two findings. Judge before you delete a note in `runs/`: a finding whose notes are all gone leaves the list.

To record minutes, use `minutes`, with or without a finding. Each number is the total of the pair so far, not what you spent today, and it takes the place of the earlier one, which the command shows. Give all the kinds or only some:

```sh
python3 <home>/engine/<revision>/routine.py minutes <home> <owner/repo> docs-refs setup=8 triage=5 recovery=0 upkeep=2 saved=30
```

- `setup`: installing the pair.
- `triage`: reading and judging its findings, and reading or investigating a fix that it proposed.
- `recovery`: settling a slot and putting right what went wrong, such as undoing a fix that it proposed.
- `upkeep`: everything else, such as approving new rules.
- `saved`: what the cleaner spared you, by your own estimate.

A kind that you never recorded is `unknown`. Record a cost that you did not have as `0`.

For the summary of the pair, over all its installs, use `value`:

```sh
python3 <home>/engine/<revision>/routine.py value <home> <owner/repo> docs-refs
```

It looks like this:

```text
findings: 4 judged, 1 false, 2 still to judge
goal 2: insufficient, 1 false in the last 4 judged, of the 10 it needs
minutes: saved 30, setup 8, triage 5, recovery 0, upkeep 2
goal 1: balance 15, saving
level report, revision 408ffd5e3a909f8c528c012474915f4e51aa2460: 10 attempts
  support: created 1, noop 6, reused 1
  apart: confirmed 1, unnamed 1
slots without an attempt: missed 1
settled by a person: 0
```

- **Goals 1 and 2** are the ones of [What we expect from it](#what-we-expect-from-it). The balance is `unknown` until all five kinds have a number. Goal 2 is `insufficient` until ten findings are judged, and then `met` or `missed`. A finding that you did not judge is `still to judge` and counts as neither right nor wrong.
- **`support`** counts the runs that can speak for a higher level one day. This command changes no level.
- **`apart`** counts the runs that cannot. In `confirmed`, the run was cut short and a later look found the report. In `unnamed`, the issue is there, but no reply of GitHub named it, so somebody else may have opened it. In `resolved`, a person said how the run ended. `uncertain` is not settled yet, still runs, or is a run in `shadow` that a person settled as `created` or `reused`. `unidentifiable` cannot be tied to a version or to the newest commit.

After an error, give the same command again: nothing is counted twice. To forget all that you recorded for a pair, delete its file in `<home>/value/`.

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

A cleaner can also read GitHub data. Its card names what it needs: `inputs = ["github.pulls"]`, with `github.issues`, `github.milestones` and `github.branches` as the other names. **What the engine owes:** before the detector runs, `cleaner.py run` or a run of the clock reads those sections from GitHub, changing nothing there, and puts them in `.cleaners-input/github.json` in the temporary copy, in the format `cleaners.github/1`. A section that is there is complete. The token is the one in `GH_TOKEN` or `GITHUB_TOKEN`, or in a run of the clock the one you stored for it. When a section cannot be completed, the run is recorded as `failed`. When the check of such a cleaner fails, no issue is opened, even with findings. The detector never gets the token, the file is not in the list it receives, and a repository that tracks anything named `.cleaners-input` is refused. **What the detector owes:** it opens no network and asks no clock, because "now" is `collected_at`. It refuses a `schema` it does not know and a missing section it needs: a non-zero exit with one line of reason. It skips `.cleaners-input/` in its list, where a test case does show it. It prints a character that would break a line, which a branch name may hold, as its escape. A test case with `refuses = true` in place of `expected` passes only when the detector refuses. A rehearsal collects nothing, so there such a cleaner ends as `failed` when every required name is listed in the key below.

**Your repository decides.** A cleaner whose card names at least one input also needs the key `cleaners.<id>.inputs` in the repository's `.cleaners.toml`, in its own section, with every name its card has: `inputs = ["github.pulls"]`. When one is missing, nothing is collected from GitHub for its detector, the detector does not start and the run is recorded as `blocked`; the others run as usual. Listing more than the card names gives it nothing more. To take the permission back, remove the key.

## What protects your repository

- The detector runs in a temporary copy, without the `never_read` files and without symbolic links.
- From your session's environment variables it receives only `PATH`, the list of folders where programs live, plus two fixed Python settings (`PYTHONUTF8` and `PYTHONDONTWRITEBYTECODE`) that hold nothing of yours. The others, where passwords and tokens often are, are not passed on.
- If it breaks or takes more than five minutes, the run is recorded as failed, never as "nothing to do". The same goes for a tracked file with a line break in its name, which a detector cannot receive.

In a run by hand, a rehearsal or `cleaner.py test`, this prevents accidents, but it is not a cage: a detector is an ordinary program, with the same access to the computer that you have. Read the code of someone else's cleaner before you run it. Only the [clock's runs](#run-on-a-schedule) put the detector in a cage.

## What we expect from it

[Path to autonomy](docs/vision.md) (in Portuguese) explains the five proposed missions and how to judge progress.

Goals, not a description of what works today.

1. **Less work for the owner.** Maintenance problems show up without the owner looking for them, and looking after the cleaners takes less time than they save. You measure it: for each cleaner in each repository, you record the minutes it saved you, by your own estimate, and the minutes it cost you in setup, triage, recovery and upkeep. The balance is the minutes saved minus those four costs, and `value` prints it, also when it is negative. Until every kind has a number the balance is `unknown`, never zero. See [Judge and measure](#judge-and-measure).
2. **Findings you can trust.** Of every 10 findings the owner judges, at most 2 are false. The number is a starting point, not a validated threshold.
3. **No harm.** No cleaner goes beyond what the repository allows. One that tries stops at once and comes back, at a lower level, only with the owner's approval.
4. **Autonomy with proof.** A cleaner moves up a level only on its own record and with the owner's approval.

## Working on this project

- Formats of `.cleaners.toml` and of the ledger, and the autonomy levels: [schema/README.md](schema/README.md)
- Tests: `python3 -m unittest discover -s tests`
- Rules for agents: [AGENTS.md](AGENTS.md)

## License

[MIT](LICENSE): use it, change it and share it, keeping the copyright notice.
