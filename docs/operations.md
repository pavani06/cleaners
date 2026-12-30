# Operations: how Cleaners evolves

This page keeps the stable method. Project rules live in
[AGENTS.md](../AGENTS.md); where the two disagree, `AGENTS.md` wins and this
page is stale. Where we stand today is [docs/status.md](status.md).

## Three lanes, each on its own clock

- **Engine.** The machinery every cleaner runs on. It moves by missions, each
  answering one question and seeking the evidence its contract names (see
  [docs/vision.md](vision.md)).
- **Catalog.** The cleaners themselves, one folder each under `cleaners/<id>/`.
  Done criteria, counting on real data and merging are in
  [docs/catalog.md](catalog.md).
- **Operation.** Cleaners running in real repositories. Each pair of cleaner
  and repository rises through the levels in
  [schema/README.md](../schema/README.md) on its own record; a cleaner
  reaches a repository through the revision the owner approved and that
  repository's rules pull request. Another pair's success grants it nothing.

Engine and catalog work proceed in parallel. A dependency between lanes is
a named fact on the item that waits, never a general queue; a pull request
merges as `AGENTS.md` says under Merge.

## One cycle for a mission

A mission passes these stations. Each station ends in one named record; a
station is done when that record exists and says so. Other work takes only
the stations that fit it, below the list.

1. **Proposal.** An issue with a `Done when:` line and the milestone it
   serves, or a `Serves:` line when it serves only the initiative.
2. **Contract.** The text the owner approves for a mission: outcome, evidence
   of progress read from [docs/vision.md](vision.md), scope and what is out,
   open decisions asked in one batch. The approved text lives on the mission's
   epic issue; it is reopened only by the owner.
3. **Formation.** Items cut before code: files each item touches,
   dependencies between items, and which of them are quick or hard. The owner
   approves the formation separately from the contract.
4. **Build.** One worktree and one draft pull request per item that changes
   the repository, with the proofs its contract names; an item that changes
   no file delivers what its contract names instead, such as a comment on
   its own issue. The verification tools are listed in [docs/lab.md](lab.md).
5. **Merge.** Each pull request merges as `AGENTS.md` says under Merge. A
   finding outside the contract becomes a follow-up issue, never silent
   scope.
6. **Gate.** Lab, staging and production are separate results. Each waits for
   its own fact, never for an invented date; staging evidence is not
   production evidence.
7. **Close.** The milestone records `Evidence:` with links. The status page
   moves. What remains becomes a named follow-up, not a memory.

Outside a mission, a catalog change follows [docs/catalog.md](catalog.md),
not the contract, formation, gate and close stations, and a small change
carries its contract in its pull request's body.

A mission contract covers: objective and `Done when`; outcome and evidence
of progress; scope in and out; items and their dependencies; proofs and
where they run; decisions still open and who makes them; risks and the
fallback when a step stalls. A pull request that changes
the direction explains the evidence behind it, as [docs/vision.md](vision.md)
asks under "Quando rever o caminho".

## Who decides what

- The owner decides milestones, contracts and level changes. The merges
  reserved to the maintainer's word are listed under Merge and Protected in
  `AGENTS.md`: a pull request touching Protected paths, or changing that list
  or the risk surfaces.
- The general coordination, as defined at the top of [docs/status.md](status.md),
  keeps order between fronts and owns that page. It merges nothing and
  changes no contract.
- Each mission has one coordinator; the catalog has its bench; each front
  writes its own session state and hands it over with nothing in flight.
- Reviewers judge the change in front of them. They do not widen scope.

## Records, and when each moves

| Record | Holds | Updated when |
|---|---|---|
| Milestone | one outcome, `Done when:`, `Decider:`, `Evidence:` at close | opens with its outcome; closes with evidence links |
| Epic issue | the approved contract and the mission's scoreboard | on formation, then per item |
| Issue | one item with its `Done when:` | when its deliverable lands |
| [docs/status.md](status.md) | the dated portrait, links only | at fact boundaries, by its named owner |
| [docs/adr/](adr/README.md) | decisions that are hard to reverse | when the owner makes one |
| Private archive | dated copies of session states, briefs, draft contracts | at each front's handover, on its confirmation |

For a front whose slice is archived, session-level state can restore that
front, but it is private and never a source: facts that matter are promoted
to an issue, a pull request, the status page, or an ADR. Whoever writes held-out evaluation cases
for a mission receives neither bench output nor access to the private
archive, so no case can train on its own answer.
