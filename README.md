# Dark Factory — Exposure

A solo entry for the Dark Factory Hackathon ($3,500 prize pool) by
**Ilham Hamdani**. Submission deadline: **22 December 2026, 00:00 WIB**
(21 December 2026, 17:00 UTC).

The entry is a small software factory: three coding-agent seats in
Band Desktop — a planner, a builder, and an independent checker — that
plan, implement, and verify a service together, with no human steering
during a submitted run. The service track is **Exposure**.

Built at zero capital cost: free-tier tooling only, no paid entry,
no paid model plan required by the design.

## How to read this repository

| Path | What it is |
|---|---|
| `README.md` | This file: team, track, and reading guide. |
| `FACTORY.md` | The factory design: seats, workflow, design choices and their costs, failure handling, and how to stand the factory up again. |
| `mandates/planner.md` | Standing instructions for the planner seat. |
| `mandates/builder.md` | Standing instructions for the builder seat. |
| `mandates/checker.md` | Standing instructions for the checker seat. |
| `SUBMIT-PACKAGE.md` | Submission copy (title, summary, description), the Starfield submission checklist, and the steps that remain before submitting. |
| `PRESENTATION-OUTLINE.md` | Slide-by-slide outline for the presentation PDF. |

The mandates are deliberately generic: they describe how each seat
works, hands off, and rejects work. They name nothing specific to the
track, so the same three mandates could be pointed at a different
problem unchanged.

## Status (17 December 2026)

- `stage-1/` service present (Python stdlib, `Dockerfile`, `RUN.md`);
  local check `tests/check_exposure.py` against the live service:
  **221 passed, 0 failed**.
- `presentation.pdf`, `demo.mp4` (30s), and `usage.json`
  (generated with the harness usage collector; 0 Claude Code/Codex
  sessions counted) are present.
- **Blocker, not claimed:** no Band room export (`room.json`) is in
  this package yet. Per the participant guide, hand-built code does
  not count and the room log must be the unchanged Band download —
  no transcript was fabricated. Mandate `Model:` lines remain TODO
  until the real seats run. Public repository push and the Starfield
  form submission still require the room export plus GitHub/Starfield
  sign-in.

`SUBMIT-PACKAGE.md` lists each remaining step in order.

## Team

- Ilham Hamdani — solo participant (team of one).
- Seats (planned): `@planner`, `@builder`, `@checker`. If the handles
  created in Band Desktop differ, the mandate files must be renamed to
  match the room exactly before submitting.
