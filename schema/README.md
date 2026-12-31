# Formats

Two formats, both checked by `python3 schema/validate.py rules|ledger <file>` (exit 0 and silent when valid, exit 1 with one line per fault). A key the format does not name is a fault, so a typo never passes as a rule.

## Rules file

A target repo opts in with `.cleaners.toml` at its root: which cleaners run there, at which level, and what they may touch. Example: `example.cleaners.toml`.

| Key | Required | Value |
|---|---|---|
| `paths.allow` | no | Globs a cleaner may write. |
| `paths.protected` | no | Globs that always need the owner, whatever the level. |
| `privacy.providers` | yes | Which model providers may read the repo: a non-empty list from `claude`, `codex`. Required so that nobody runs a cleaner on a repo before this is decided. |
| `privacy.never_read` | no | Globs no cleaner opens or sends to a provider: names with `*`, `**` and `?`. Another pattern symbol, or a glob with no name in it such as `/`, is a fault. |
| `cleaners.<id>.enabled` | yes | `true` or `false`. `<id>` is a lowercase letter, then lowercase letters, digits and hyphens. |
| `cleaners.<id>.level` | yes | The cleaner's level in this repo (below). |
| `cleaners.<id>.schedule` | no | A cron line or an event name. |
| `cleaners.<id>.outputs` | no | What one run may write, and how many: `issue`, `comment`, `label`, `pr`, each a count. |
| `cleaners.<id>.inputs` | no | The GitHub data that may be collected for this cleaner's detector: a list from `github.pulls`, `github.issues`, `github.milestones`, `github.branches`. Without the key, or with an empty list, none is. `github.branches` includes the pull requests of each branch. |
| `cleaners.<id>.issue_note` | no | Nonblank printable text with optional line feeds. The runner trims the ends and places it before the findings as GitHub Markdown. |
| `cleaners.<id>.issue_label` | no | One existing, active label, with the exact name drawn from `A-Z`, `a-z`, digits, `_` and `-`. Requires a positive `outputs.label`. |

`issue_note` and `issue_label` are optional and allowed only at `report` with a positive `outputs.issue`. An allowance alone selects no label. A run requests at most one label on a new issue. It never creates labels or changes an existing issue.

`inputs` allows and never asks: what a cleaner's own card names may be collected for its detector, and nothing more when the list is longer. When its card names something the list lacks, nothing is collected for it and its run ends `blocked`. That is a refusal, not a suspension: the next run looks at the rules again.

Path globs start at the root of the repo and cover the whole path, in `paths.allow` and in `paths.protected`. `*` and `?` stay inside one name: any run of characters, and exactly one. A whole `**` stands for any number of folders, or at the end for everything below. Letter case counts in `paths.allow`. `paths.protected` ignores it and also compares folded spellings of a name, where one character can count as two: there `??` covers `ß`, as `ss`. Even where `paths.allow` covers it, the runner lets no cleaner write `.cleaners.toml`, anything under `.github/`, or a file that `never_read` or its own list hides. At `propose` today, a match in `paths.protected` refuses nothing: the pull request says which of its files are protected.

### Levels

A level belongs to one cleaner in one repo. It changes only by a PR to that repo's rules file, which the owner merges.

A cleaner that tries something the rules do not allow is suspended at once, without waiting for the owner. It runs again only after the owner merges a PR to the rules file that sets a lower level; one already in `shadow` comes back in `shadow`. Today the runner sees such an attempt only in what a fixer answers, at `propose`: [what suspends a cleaner and how it returns](../README.md#let-a-cleaner-propose-a-fix).

The runner supports `shadow`, the issue option of `report`, and `propose`. The issue option requires a positive `outputs.issue` and opens at most one issue per cleaner per run. See the [setup and publication checks](../README.md#report-findings-on-github). `propose` opens one pull request, on the clock only, when a finding can be corrected; a run by hand refuses this level. It requires a positive `outputs.pr`, and an allowance of any size gives one for each run. A cleaner has at most one open at a time in a repo. The runner does not support the levels above `propose`.

| Level | The cleaner | Outputs the validator allows |
|---|---|---|
| `shadow` | records what it would have done | none |
| `report` | opens an issue or joins a digest | all but `pr` |
| `propose` | opens a PR the owner merges | any |
| `merge-delayed` | merges a narrow class of change after its gates and a wait | any |
| `merge-silent` | merges; the owner sees the digest and the failures | any |

## Ledger

One JSON object per line, appended once per run, metadata only: no text from a target repo. Example: `example.ledger.jsonl`.

| Key | Required | Value |
|---|---|---|
| `ts` | yes | When the run ended, ISO 8601 with its offset. |
| `cleaner` | yes | The cleaner's id. |
| `repo` | yes | `host/owner/name` from the repo's remote, such as `github.com/example/target`; `local/` and the folder's name when there is no such address. |
| `version` | yes | The full hash of the cleaners commit that ran, with `-dirty` when something in the folder was changed or new; `unknown` without git history. |
| `level` | yes | The level the run had. |
| `outcome` | yes | `noop` (nothing to do), `reported`, `proposed`, `merged`, `blocked` (a gate refused the run or its result) or `failed` (the run could not check or could not confirm delivery). Only `propose` and above have `proposed`, and only the merge levels `merged`. |
| `cost_usd` | yes | Model cost of the run; 0 when the detector ended it. |
| `pr` | no | The pull request the run opened or merged. Required with `proposed` and `merged`; refused with `noop` and `reported`, and in `shadow` and `report`. |
| `evidence` | yes | `true` when the run can count towards a higher level: `version` is a commit that holds the cleaner, and `repo` has its host. `false` excludes the run from promotion evidence. It does not prevent a real issue from being opened. |
