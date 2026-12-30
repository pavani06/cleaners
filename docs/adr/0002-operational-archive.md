# 0002. Operational state lives in a private archive of dated copies

Status: accepted · Date: 2026-12-29

Source: the maintainer's approval on 2026-12-29 of the first shipment list
(257 files) and the archive's name, with each front confirming its own part,
given in the maintainer's T3 thread "Organização do Cleaners: backup e
retomada fria" (message of 22:50 UTC). The held-out-cases rule below follows
mission 3's approved contract, item 3.4, on
[issue #60](https://github.com/pavani06/cleaners/issues/60).

## Context

The knowledge an agent needs to resume work sits in two kinds of place. The
project's public records (this repository, its milestones, issues and pull
requests) hold direction and approved scope, but the exact state of a front,
its briefs and its draft contracts lived only on one machine, where losing
the machine would lose them. This repository is public and takes no sensitive
data, so that material cannot simply move here.

## Decision

- Public records stay authoritative for direction, milestones, contracts and
  status. [docs/status.md](../status.md) is the resume map, all links.
- Session-level state is snapshotted into a private repository under the
  maintainer's account, mirroring the local layout folder for folder, so a
  restore is a copy back beside a fresh clone. Each front confirms its own
  slice before it ships, at its own boundary; the front's word can shrink a
  slice, never grow it without the owner.
- Archive copies are dated and never sources. A successor re-reads each fact
  at its source before acting, exactly as a handover note already demands.
- Target-repository data, run output and raw evidence never enter the
  archive. A writer of held-out evaluation cases gets no access and no
  bench output.

## Consequences and risks

- A cold start can rebuild the public picture from outside the original
  machine, and the working state of each front whose slice is archived.
- Two places can drift. The controls are the dated stamp on every snapshot,
  the public portrait that moves only at fact boundaries, and the rule above
  that live records win over copies.
- The owner's words remain sources only in their threads and Inbox. If a
  source disappears, the archive's distilled record points at the gap and the
  agent asks again instead of treating a copy as approval.
