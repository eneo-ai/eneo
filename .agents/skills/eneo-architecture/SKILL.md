---
name: eneo-architecture
description: "Design or refactor Eneo boundaries when deciding which component owns a rule, whether a dependency is necessary, how to share a contract, or how to remove duplicate logic or dependencies. Swedish cues include arkitektur, var hör regeln hemma, ansvarsfördelning and dubblerad logik. Use eneo-engineering-quality for diagnosing a concrete failure."
---

# Decide where a rule belongs

Read the target branch's `AGENTS.md` and any narrower instructions. Use the
architecture section of `docs/CONTRIBUTING.md` for orientation, then check
the actual callers on this branch.

## Trace one decision

- Write down the inputs, the decision and the effect. Identify who has the
  authoritative facts, who can enforce the rule, and which callers just
  present its result. Follow at least two callers when proposing shared logic.
- Look for an existing domain operation, service, package or component and
  its contract tests. Compare differences in defaults, permissions, transaction
  scope and lifecycle. Similar syntax alone is weak evidence for sharing.
- Check every proposed dependency against a concrete operation. Keep
  authorisation and durable invariants enforceable on the server. Derive
  client types from the existing API contract when available.

## Choose a boundary

Prefer extending the owner, moving the decision into it and deleting
redundant paths. Introduce a new boundary only when the existing one lacks
the relevant facts or would take on unrelated responsibilities. Make invalid
states and partial outcomes explicit in the contract.

For example, two widget editors may need the same decision about whether
shortening retention needs confirmation. Check the API default, the effective
period and the widget's lifecycle. A shared client package can express the
decision once. Each editor owns input validation, pending text and focus.
The backend still enforces the retention policy.

## Make the change reviewable

Name the existing and proposed owners, the callers that change, the duplicate
path that disappears and the behaviour that stays local. Separate mechanical
moves from behavioural changes when practical. Check stored data, queued jobs
and clients on supported release lines before removing a path. If compatibility
is necessary, state what still needs it and what allows its removal.

Give an acceptance example for the owner and each distinct consumer, plus a
recovery path for stateful changes. For a design question, explain the trade-off
and which observation would change the decision.
