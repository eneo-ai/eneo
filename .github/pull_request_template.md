## Changes
<!-- What did you change? For documentation, follow frontend/apps/docs-site/AUTHORING.md and state the target release line and page (or why docs are unaffected). -->

## Why
<!-- Why was this needed? -->

## Planning
<!-- Link the issue this PR closes: write `Fixes #123` below, or link it under Development in the sidebar.
     PRs into release or feature branches need no link; the PR into develop carries it. -->
<!-- Apply the actual GitHub labels before requesting review: one primary change
     type and at least one area. See .github/PROJECT_WORKFLOW.md#required-labels.
     Labels written only in this description do not satisfy the required check. -->

- Task: Fixes #

## User-facing
<!-- One or two sentences from the user's point of view, or "No".
     Feeds the What's new page at release time — see frontend/packages/whats-new/PLAYBOOK.md.
     "No" for anything a person does not see or do differently inside Eneo:
     IdP, environment or deployment configuration, operator-only fixes, performance, CI.
     Give anything worth pointing at a data-tour="..." anchor. -->

## Testing
<!-- How did you test this? -->

## Accessibility
<!-- Required when the PR changes UI; otherwise write "No UI change".
     Standard: WCAG 2.2 AA, see frontend/apps/web-next/ACCESSIBILITY.md. -->

- [ ] Meets WCAG 2.2 AA: keyboard operable with visible, unobscured focus; names and labels from i18n; errors in text; status messages announced; colour never the only signal; targets at least 24×24 px
- [ ] Automated checks pass: `bun run lint` (jsx-a11y, `eneo/*` rules), `bun run test` (axe, contrast), axe page scans (`tests/a11y.spec.ts`)
- [ ] Checked by hand (ACCESSIBILITY.md → Manual test protocol): keyboard only, screen reader (VoiceOver or NVDA), 200%/400% zoom and a 320 px wide window, text spacing, reduced motion, forced colours, light and dark mode
- [ ] No new lint suppressions or axe exclusions (fixed ones pruned from `eslint-suppressions.json`)

## Screenshots
<!-- Already wrote "No UI change" under Accessibility? Omit this section.
     For a trivial edit, replace this comment with "Skip:" and a short reason
     on the same line, e.g. "Skip: Fixed a typo in a tooltip."
     Otherwise copy the table outside this comment and name the scenario.
     Use synthetic data only. See .github/PROJECT_WORKFLOW.md#ui-screenshots.

| Viewport | Before | After |
| --- | --- | --- |
| Desktop (1280 × 800) | | |
| Mobile (390 × 844) | | |
-->
