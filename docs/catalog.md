# Writing a cleaner

A cleaner is one maintenance problem, one card and one detector. It is done on the bench when the ten lines of
"Done when" hold and a reviewer of another model than its writer's has passed it. Words: the card is
`cleaners/<id>/cleaner.toml`; the bench is a worktree of your own, outside the main checkout; a near miss is a case
that looks like the problem and prints nothing; to refuse is to exit non-zero with one line of reason.

## Done when
1. The card's `problem` is one sentence that names what is printed. Everything it does not name stays silent.
2. The cases exist before the detector: one with the problem, one clean, one near miss per known trap, and at least
   one near miss beside every case with the problem. Three near
   misses are due whenever they apply: the thing kept on purpose, the edge of a threshold on both sides, and the
   relative that only looks alike.
3. Each line starts with the thing's identity and states a fact that holds until the thing changes (the format below).
4. It prints nothing on clean input: in its clean case, and on a public repository known to be clean when one exists.
   The PR names that repository, its commit and the command.
5. When it cannot know, it refuses: a missing snapshot, a missing section, an unknown `schema`, a state GitHub has not
   computed. The card plants each refusal as a case of its own, with `refuses = true` in place of `expected` and its
   `files` as in any case. Such a case passes only when the detector exits non-zero with its one line of reason on
   stderr and prints nothing on stdout. It counts neither as the case with the problem nor as the clean one. A case
   lists on stdin exactly its `files`, so it cannot plant a refusal over a listed file that is not in the copy: for such
   a one the PR gives the command and its exit code.
6. The detector reads its working folder only. `collected_at` in the snapshot is its clock. It calls no clock, network,
   environment variable or program:
   `grep -nE "\bnow\(|\btoday\(|\btime\.time\(|urlopen|\bsocket\b|environ|subprocess" cleaners/<id>/detect.py` prints nothing.
   The reviewer reads the whole detector: once merged, it is a program every test run executes.
7. Only `cleaners/<id>/cleaner.toml` and `cleaners/<id>/detect.py` change. The detector imports the standard library
   only: nothing from `scripts/` and nothing from another cleaner, because such an import ties the cleaner to a file
   that can change without touching its folder. `grep -n "sys\.path\|importlib" cleaners/<id>/detect.py` prints nothing.
8. `detect.py` has at most 80 lines. Past that it is two cleaners, or the engine lacks a piece: say which in the PR.
9. The PR records what the cleaner finds today on real data: a count per repository, with the date. A private
   repository is counted and never named, and none of its text reaches the PR. A candidate that finds nothing
   anywhere waits.
10. These exit 0 at the PR head, on the base of the moment: `python3 cleaner.py test`,
    `python3 -m unittest discover -s tests`, `python3 scripts/check_docs.py`. Run them again when `main` moves.

## Lines
- A numbered thing: `pr#16: ...`, `issue#21: ...`, `milestone#2: ...`. A branch: `branch <name>: ...`. A whole file:
  `<path>: ...`.
- Known exception: `docs-refs` prints `<path>:<line>: ...`, and that line moves when the file is edited above it. A new
  cleaner prints a line number only when the finding is one line of a file, and its PR says so.
- A date, never an age: `no update since 2026-11-16`. The engine reuses an open report only when its findings and its
  note are identical (`README.md`, "Report findings on GitHub"), so a line that changes with the calendar opens a new
  issue every day.
- No count that moves, and no title, body or comment from the target.
- One line per thing and rule: a thing appears twice only when two of the cleaner's rules hold for it. The same input
  prints the same lines.

## The GitHub snapshot
A detector that needs GitHub reads `.cleaners-input/github.json` in its working folder, schema `cleaners.github/1`,
and declares the sections it needs in the card: `inputs = ["github.pulls"]`. In a planted case the file is one more
entry of `files`, and it is listed on stdin; the engine's contract keeps it out of that list in a real run, so a
detector that reads stdin skips paths under `.cleaners-input/`. A section that is absent was not collected: refuse. A
section that is present is complete. `collected_at` is when the collection started. The engine collects the file in a
run by hand, `python3 cleaner.py run <repo>`, with the token in `GH_TOKEN` or `GITHUB_TOKEN`, and only when the target
consents: under `[cleaners.<id>]` of its `.cleaners.toml`, `inputs` lists every name the card's own `inputs` has. When a
name is missing from that list, the cleaner ends `blocked`, in a run by hand and in a scheduled run alike, and nothing
is requested from GitHub for it. When every name is listed, a run of the clock (`routine.py clock run`) collects the file as
a run by hand does, with the token stored for the clock. A rehearsal (`routine.py tick`) collects nothing, and the cleaner
ends `failed` there. Each of these ends comes before the detector reads the target. The owner adds the key, by the target's
rules PR, and only once the revision of this project that runs there knows it: an older one takes `inputs` for an
unknown key and refuses the whole rules file, so no cleaner runs in that repository.

## Review
A cleaner is an easy item in the `fleet` skill's sort: one session writes it, and a fresh agent of another model than
the writer's runs the default review of `review-ladder` against `origin/main`. The frozen criteria are the card and
"Done when". A rule that prints what it should not is a must-fix. A rarer case the reviewer imagines and the card does
not promise is a case for the next version, listed in the PR, never a fix round. Two fix rounds at most.

## The batch
A batch is a set of cleaner PRs that merge together. Each PR stays in draft, with `Lands: with catalog batch <n>` in
its body, after its review too. The batch merges in the window, which is any time when no engine mission PR is open:
between missions, or at a mission's end, when its coordinator announces the window. An engine mission PR is a pull
request of an item of an engine mission's contract: no other pull request closes the window. A mission's end is the
end of its build: its last build item merged and verified, before the version of its live gate is approved. The
catalog's own session merges the batch, one PR after another; a mission's coordinator never does, because a mission's
grant covers its own items only. Each PR merges on its own checks and reviews at its head and a current test merge,
so the next one repeats its checks on the new base.

## After `main`
Nothing runs yet. The owner approves a revision that holds the cleaner and merges the target's rules PR at `shadow`.
The owner judges findings there, and a level rises only by the next rules PR (`schema/README.md`, Levels).
