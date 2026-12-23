---
name: eneo-testing
description: "Use when the requested outcome is a test plan, a reproduction, regression tests or verification of Eneo behaviour. What should we test and how can we prove it? Vilka testfall saknas? Föreslå regressionstester eller verifiera beteendet vid samtidiga ändringar och delvisa fel. Includes requests for test ideas without running anything."
---

# Verify observable behaviour

Read the target branch's `AGENTS.md`, applicable local instructions, resource
limits and test setup before executing commands. Use the target branch's
dependencies and fixtures.
Start with the closest existing test that drives the same public operation.

## Pick the evidence

Write one sentence per case covering initial state, action and expected
observable result. Match the test to the mechanism that can fail.

| Question | Useful evidence |
| --- | --- |
| Is the decision correct at a boundary? | A small table of inputs and expected results, including equality, missing input and an explicit zero when distinct. |
| Did the transaction commit? | Exercise the real database and read the result in a new session. Check rollback and a failure after the first write. |
| Did the job report the right outcome? | Drive the registered worker when queue semantics matter. Compare its outcome, the stored job and emitted notifications. |
| Did the user receive the right feedback? | Exercise the actual editor or page. Check the request, visible value, leave warning, focus and accessible announcement where relevant. |
| Do multiple consumers agree? | Test the shared rule once and a representative interaction through each affected adapter. |

For web-next, cover rendering, filter state, drafts, errors and request parameters
in React with controlled responses. Use Chromium for layout, CSS visibility,
focus and touch. A standalone fixture can exercise a browser measurement helper.
Keep the full stack for login, CSP, cross-document navigation, streaming and
persistence through the real API or worker. When moving a case, verify which
failure each layer still catches. See `frontend/TESTING.md` for the PR sample,
affected areas and full merge-queue checks.

## Run the smallest decisive experiment

- For a regression, run the new case before and after the change when feasible.
  Include a neighbouring failure and a control that should still succeed.
- Control ordering with a deferred response or transaction boundary. For an
  editor starting at A, submit B, then type C, return to A, or return to B
  before the response. Deliver the query update separately. Check which value
  remains unsaved and when a success announcement is justified. Also reject
  the request and retry.
- Use `docs/CONTRIBUTING.md` for backend test setup and `frontend/TESTING.md`
  for client tests. Start with `uv run pytest <file>::<case>` from `backend/`
  or `bunx vitest run <file> --maxWorkers=1` from the affected frontend app
  when applicable. Use a real browser for browser-specific behaviour.
  Expand coverage along the affected contracts.
- If the environment fails, identify the failing prerequisite. Check runtime
  pins, lockfiles, services and generated inputs before updating snapshots.

Report the commands and scope, observed results and what remains unverified.
Distinguish local checks from hosted checks and pending runs from passes.
