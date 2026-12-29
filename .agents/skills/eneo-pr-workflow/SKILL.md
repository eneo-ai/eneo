---
name: eneo-pr-workflow
description: "Use for Eneo pull requests, stack coordination, labels, backports and release branches, including planning questions. How should we carry a fix to a release? Förbered en PR, kontrollera etiketter, granska stackens beroenden eller uppdatera backportarna. For a review of the code itself, use the quality review instead."
---

# Prepare an Eneo pull request or backport

Distinguish reviewing, publishing, merging and releasing. Perform only the
actions the user authorised.

## Establish the target

1. Read the target branch's `AGENTS.md`, `docs/CONTRIBUTING.md` and
   `.github/pull_request_template.md`. Check the working tree, remotes,
   current base and existing PRs before choosing a branch. Preserve local work.
2. For a stack, map each PR to its base, head commit, purpose and corresponding
   backport. Compare each head to **its own base**. Put a fix in the first
   PR that owns it. Identify dependants that need to inherit the change.
3. Use `docs/DEPLOYMENT_WORKFLOW.md` for release targets and backflow.
   Check that the defect exists on each requested release line. Keep unrelated
   work off that line. For sensitive reports follow `docs/SECURITY.md`
   before disclosing details.

## Prepare the change

- For a landed fix, locate the commit actually merged by the source PR.
  For an open stack, identify the commits that belong to this layer.
  Carry only the intended change onto a topic branch from the target.
  Prefer `git cherry-pick -x` for a traceable backport. Resolve conflicts
  against the target's contracts and explain any adaptations. Check that
  a release-only fix also reaches `develop` when applicable.
- Consult `frontend/apps/docs-site/AUTHORING.md` for documentation placement
  and `frontend/packages/whats-new/PLAYBOOK.md` for in-app release notes.
  State the release line and affected page or why product docs are unaffected.
  Complete the template's user-facing section and link the actual task if known.
  For a shipped fix, keep the same announcement ID across branches and
  check the release block on each. Use `No` for changes outside the app.
- Classify the final diff with `.github/PROJECT_WORKFLOW.md` and
  `.github/scripts/label-policy.mjs`. When creating or updating a PR,
  apply real GitHub labels. Check each backport independently.

## Verify the result

Run the relevant checks on each affected line. Compare patches and inspect
differences in behaviour, migrations and release notes. For a stack, confirm
that dependent PRs still contain only their intended changes.

Before an authorised push, refresh remote heads. If a branch moved, inspect
the incoming work and integrate it without discarding it. Recheck the diff
and affected tests. After publication, verify each base, head SHA, labels
and checks on GitHub. Report PR links, deviations, pending checks and blockers.
