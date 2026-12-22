---
name: eneo-engineering-quality
description: "Diagnose why a concrete failure happens in Eneo or assess a fix or feature for long-term correctness. Use for code quality reviews, suspected workarounds and bugs that can recur across paths. Swedish cues include kodkvalitet, grundorsak, quickfix, varför händer detta, nödlösning and håller det här i längden. For a test plan alone use eneo-testing. For choosing where a rule belongs use eneo-architecture."
---

# Review a change for lasting correctness

Read the target branch's `AGENTS.md` and the instructions for the affected area.
For a review, give findings and evidence.
For an implementation, fix the cause within the requested scope.

1. **State the promise.** What must remain true for the caller or user?
   Reproduce the failure, or describe a plausible violation for a new feature.
   Trace one operation from input to stored state and the final acknowledgement.
   Find the first decision that permits the wrong result.
2. **Challenge dependencies.** Check which data and capabilities the operation
   actually uses. Try a case where an assumed prerequisite is absent. Separate
   the identity needed to authorise an action from the data it operates on.
3. **Find the rule's owner.** Search other callers, background jobs and clients
   for the same decision. Fix the rule at the boundary that can enforce it.
   Remove superseded paths after checking existing callers and persisted data.
4. **Try to disprove the fix.** Test the original case and a nearby case that
   would defeat a narrower patch. Include a control where the behaviour must
   stay different. If it only fails locally, compare installed dependencies
   with the lockfile and CI before changing expectations.
5. **Follow the outcome.** Compare durable state with API responses, worker
   results, events and UI feedback where applicable. Check partial failure,
   rollback and a late response. A service can report failure while a queue
   counts its normal return as success.

## Example from Eneo

A tenant-wide statistics job fails without a person account. Picking another
person still assumes one exists. Check whether the calculation only needs a
tenant ID. Exercise a tenant with a system account alone. Separately verify
who appears in migration history and which operations require user authority.

Lead with the most consequential reproducible finding. State why it was
possible, what decision or dependency changed, the test that distinguishes
the fix from a workaround, and the remaining uncertainty. In a stack, report
an inherited defect once at its source.
