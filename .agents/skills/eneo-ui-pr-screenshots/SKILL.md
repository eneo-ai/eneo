---
name: eneo-ui-pr-screenshots
description: Prepare or review mobile and desktop comparisons for Eneo PRs with visible UI changes, including small edits that may qualify for an exception. Skip non-UI work.
---

Follow [UI screenshots](../../../.github/PROJECT_WORKFLOW.md#ui-screenshots)
and use the [PR table](../../../.github/pull_request_template.md).
On review, compare the images or exception with the diff and report gaps.
The reminder cannot assess image quality.

When preparing a PR, a justified exception only needs the one-line answer.
Otherwise:

1. Pick a representative state that exposes the change. Check the actual PR
   target and head. Use `git merge-base <target> <head>` for "before" without
   switching a contributor's working tree. Run the capture command from the
   checkout containing it against each isolated revision in turn.
2. Prefer an existing Playwright scenario for flows that need login, clicks
   or mocked model answers. Match the table's viewports, mobile touch, Swedish
   locale, light theme and disabled animations. Use the same fixtures for both
   revisions. Follow local supervision rules for the server and browser.
3. Inspect all four images for wrong states, clipped content and sensitive data
   before any upload. The repository is public and an upload cannot be undone.
4. When authorized to update the PR, attach the reviewed PNGs with
   `gh pr edit --body-file ... --attach ...` as shown in the workflow. Start
   from the current PR description to preserve other sections. Read it back
   and confirm that all four cells hold GitHub URLs. If upload is unavailable,
   provide local paths to the user and flag the missing attachments. Never
   leave local paths, private URLs or placeholder images in the published PR.
