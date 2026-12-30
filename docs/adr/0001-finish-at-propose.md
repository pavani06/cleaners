# 0001. The project ends at `propose`

Status: accepted · Date: 2026-12-29

## Context

The project could once finish only at `merge-silent`, and only one engine
mission moved at a time with catalog merges batched in a window. Finished work
waited in drafts, and no cleaner ran in a real repository on the engine's own
clock. Genuine fix cases
are rare, so a gate that needs one would wait on luck. The owner approved a
new finish line at `propose` with M4 and M5 frozen, and it landed in
[pull request #67](https://github.com/pavani06/cleaners/pull/67), superseding
drafts #61 and #63: #61 carried the approved milestone sentences, #63 the
two-line finish structure.

## Decision

- Two finish lines, kept apart: the engine line runs the ladder to `propose`
  end to end in a staging repository on a prepared case, with a second
  cleaner of another kind passing the same lab qualification; the production
  proof (a proposed genuine fix the maintainer merges) is reported when it
  happens and gates nothing. The lines live in `AGENTS.md` under Project.
- M4 (`merge-delayed`) and M5 (`merge-silent`) are frozen. The level names
  stay in the format; the project goal does not use them. They return to
  planning only after this finish line is met and the owner decides again.
- Task sequencing by fact, not date: a milestone carries a due date the owner
  gave or a `Starts after:` fact, ties go to the lowest number, and engine
  and catalog work proceed in parallel. The catalog batch and merge window
  end; each pull request merges as `AGENTS.md` says under Merge.

## Consequences and risks

- Value can be proven narrowly and early, at the level where the owner still
  decides case by case, without proving merge autonomy by design.
- Parallel merges raise manual re-run cost until automated checks exist. No
  correctness gate was removed ahead of its replacement; each pull request
  still re-runs its checks on a moved base.
- Staging evidence must never be read as production evidence. A cleaner's
  level still rises only on its own record, per repository, as goal 4 of
  [What we expect from it](../../README.md#what-we-expect-from-it) asks.
