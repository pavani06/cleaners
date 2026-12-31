# Status: where Cleaners stands

Owner of this page: the general coordination — the agent session
that keeps order between fronts; when none runs, the maintainer.
Last checked against its sources: 2026-12-31.

This is a dated portrait, not a source. It exists so a new agent can resume
from a fresh clone: read this page, follow each link to the live record, and
re-read that record before acting. Where this page and a milestone, issue or
pull request disagree, the live record wins and this page is stale.

## The short version

- Direction: the project ends at `propose`. The two finish lines and the
  next-step rule are in [AGENTS.md](../AGENTS.md) under Project, the path and
  its evidence in [docs/vision.md](vision.md). M4 and M5 are frozen.
- How we work: [docs/operations.md](operations.md). What a cleaner is and how
  it earns its place: [README.md](../README.md) and [docs/catalog.md](catalog.md).
  Formats and levels: [schema/README.md](../schema/README.md).
- What is running and what waits is not kept here. The
  [open milestones](https://github.com/pavani06/cleaners/milestones) name the
  outcomes. A mission joins its milestone when that milestone exists, and
  each mission's epic issue holds its approved contract;
  [open pull requests](https://github.com/pavani06/cleaners/pulls) show work in
  flight. At the check above,
  [mission 2](https://github.com/pavani06/cleaners/issues/40) (scheduled
  cleaners at `report`) has its build on `main` since 2026-12-30
  ([#81](https://github.com/pavani06/cleaners/pull/81)); at this check, its
  live acceptance ([#46](https://github.com/pavani06/cleaners/issues/46)) is
  running: the clock has run in the maintainer's three enrolled repositories
  since 2026-12-31. How many of the seven real days are complete is in the
  records the owner keeps, not here and not yet in that issue.
  [Mission 3](https://github.com/pavani06/cleaners/issues/60) is approved
  and being built in slices, in
  [milestone 5](https://github.com/pavani06/cleaners/milestone/5) (A cleaner
  proposes a real fix that the owner merges, and a second cleaner needs no
  engine change): its first slice (completed by
  [#95](https://github.com/pavani06/cleaners/pull/95)) and the scheduled run
  at `propose` ([#97](https://github.com/pavani06/cleaners/pull/97)) are on
  `main` since 2026-12-31, and no repository has that level enabled. Later
  slices are still open in that milestone. Re-read both before citing their
  state.

## How we know it is working

Goals 1 to 3 of [What we expect from it](../README.md#what-we-expect-from-it)
are the bar: the cleaners save more owner time than they cost, at most 2 of
every 10 judged findings are false, and no cleaner acts beyond what its
repository allows. This page does not keep their numbers. Each mission's
contract names the evidence it seeks, and a milestone records it under
`Evidence:` when it closes. A number nobody has measured is reported as
unknown, never as zero.

## The other half of the map

Session-level state (handover notes, briefs, draft contracts) is snapshotted
into a private, maintainer-only archive; see
[the operational-archive ADR](adr/0002-operational-archive.md). Those copies
are dated and never sources. Everything a fresh clone needs to find its
bearings is public, on this page's links. For a front whose slice is in the
archive, its snapshot can restore that front's working state; a restore from
a fresh clone was tested on 2026-12-30 for the slices of the first archive
batch, completed that day.

## Keeping this page true

The owner named above updates this page at fact boundaries only: a mission
opens or closes, a gate passes, the direction changes, or a link above stops
naming the live record. Every update re-checks each claim against its source
on that day and moves the date at the top. Dynamic facts (heads, counts, who
waits on whom today) stay in their milestone, issue or pull request, linked
from here, never copied.
