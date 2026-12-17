# FACTORY.md — a three-seat software factory

This document is enough, together with `mandates/`, for another team to
stand up the same factory: three coding-agent seats in Band Desktop
that plan work, implement it, hand off evidence, and independently
check their own results.

## Seats

| Seat | Mandate | Owns | Never does |
|---|---|---|---|
| `@planner` | `mandates/planner.md` | Reading the task, splitting it into scoped work items, sequencing, dispatching complete handoffs, the final report | Writing the implementation |
| `@builder` | `mandates/builder.md` | Implementing one scoped work item at a time, running its own checks, committing, posting the committed revision | Approving its own work |
| `@checker` | `mandates/checker.md` | Independently verifying a committed revision against the requirements it was handed, accepting or rejecting with evidence | Fixing the work it rejects |

Seats may share one harness and one model; what separates them is the
mandate and the seat identity, not the runtime. Each mandate starts
with the `Harness:` and `Model:` lines for that seat. **Before any
submitted run, replace the placeholder model line in each mandate with
the exact harness name as Band Desktop shows it and the exact model id
the seat actually runs** — the mandates in this package are written
before the room exists, so those lines are placeholders, not claims.

## Workflow

1. **Dispatch.** The human gives the planner one task: what to build,
   where, and how the band should work. That dispatch is the only human
   input in a submitted run.
2. **Plan.** The planner reads the supplied requirements, splits the
   work into scoped items small enough to verify one at a time, and
   records the order and the acceptance evidence each item needs.
3. **Handoff.** Every handoff is self-contained: it carries the full
   requirements for that item, the workspace path, and what evidence
   must come back. A handoff never points at a room message and says
   "read that"; a seat that cannot see the whole task cannot do it.
   Long handoffs are split into numbered direct messages.
4. **Build.** The builder implements one item, runs the checks it can
   run itself, commits, and posts the full committed revision in the
   room. Uncommitted work does not exist as far as the factory is
   concerned.
5. **Check.** The checker verifies that exact revision independently:
   it re-reads the requirements it was handed, runs the checks itself
   rather than trusting the builder's report, and either accepts or
   rejects with the failing evidence attached.
6. **Repair loop.** A rejection goes back to the builder through the
   room with the evidence. The fix returns as a new committed revision
   and is checked again. A rejection that changes nothing was not a
   rejection; correct work accepted first time loses nothing.
7. **Report.** The planner posts the final report: what was delivered,
   which revision, what the checks showed, and any blocker with its
   evidence. If the band cannot proceed, the blocker is the outcome —
   no seat pauses waiting for a human reply.

Seats address each other by literal `@handle`, and the planner adds
every configured seat to the room before its first handoff and retries
a handoff if a named seat is absent.

## Design choices and what they cost

- **Three seats, not one.** A single seat that plans, builds, and
  approves its own work has no independent check. Splitting checking
  from building costs extra messages and wall-clock time; it buys a
  second reading of the requirements and a verifier with no stake in
  the implementation.
- **The planner does not code.** Keeping implementation out of the
  planner's hands keeps the plan honest and the work distributed. The
  cost: the planner can propose items that turn out to be awkward to
  build, which the repair loop has to absorb.
- **Self-contained handoffs.** Pasting the full requirements into every
  handoff is verbose and spends tokens. The alternative — pointing at
  earlier room messages — fails silently when a seat cannot see or
  misreads the reference, and the failure looks like bad work instead
  of a bad handoff.
- **Evidence over claims.** "Done" is a committed revision plus check
  output, never a summary sentence. This costs discipline on every
  item; it is what makes the room log and the commit history agree.
- **Build to the requirements, not to the checks.** Checks are a
  sample of the requirements, not the requirements. Every seat is told
  to ask what the available checks never asked for. This is slower
  than chasing green, and it is the difference between a service that
  passes a sample and one that meets its specification.
- **Zero capital.** The factory is designed around free-tier tooling:
  a free Band account and a harness/model combination that needs no
  paid plan. The cost is real — smaller models, rate limits, slower
  turns — and the design compensates with small work items, explicit
  evidence, and an independent checker rather than with spend.
- **No human steering during a run.** After dispatch, no seat asks the
  human for clarification, approval, or a decision. Ambiguities are
  resolved inside the band from the supplied requirements. This can
  produce a wrong-but-reasoned choice; it is also the only way the run
  proves the factory works without its operator.

## How the factory catches and recovers from bad work

- **Independent verification.** The checker runs checks itself against
  the committed revision; a builder report is never accepted as proof.
- **Rejection with evidence.** A rejection names what failed and
  attaches the output. Vague rejections are treated as no rejection.
- **Revision discipline.** Every fix is a new commit posted in the
  room, so the history shows what changed and why. History is never
  amended, rebased, or squashed after the fact.
- **Scope discipline.** One work item at a time per builder handoff.
  When a check fails, the failing item is repaired before new items
  start, so failures are never buried under later work.
- **Blocker as outcome.** If requirements conflict or a tool is
  unavailable, the planner records the blocker and the evidence as the
  stage outcome instead of stalling or guessing silently.
- **Clean-environment proof.** Before a stage is reported done, the
  deliverable is built and run the way a judge would run it — from a
  clean checkout/container, following its own run instructions — not
  only in the builder's working directory.

## Costs and time (to be measured during the run)

Nothing here is claimed in advance. Fill this table from the actual
run before submitting; report model, tokens or time, and spend per
seat in this file if the usage report does not cover a seat's harness.

| Seat | Harness | Model | Wall-clock | Tokens | Spend |
|---|---|---|---|---|---|
| `@planner` | _fill in_ | _fill in_ | _measure_ | _measure_ | $0 target |
| `@builder` | _fill in_ | _fill in_ | _measure_ | _measure_ | $0 target |
| `@checker` | _fill in_ | _fill in_ | _measure_ | _measure_ | $0 target |

## Standing the factory up

1. Create a free Band account and install Band Desktop.
2. Create three seats with distinct identities; name them so the
   mandate files match the room handles (`planner.md`, `builder.md`,
   `checker.md`, or rename the files to the handles you created).
3. Give each seat its mandate file, with the `Harness:` and `Model:`
   lines filled in with what that seat actually runs.
4. Confirm direct `@handle` messages reach each seat and each seat can
   reply, in both directions.
5. Prepare an empty result repository and give the band its absolute
   path. Keep all credentials outside the repository and its history.
6. Dispatch one task to the planner and let the band run. Record the
   room; the room log plus the commit history are the evidence.
