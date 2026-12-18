# Specialist settings in Eneo

Review images for [PR #1644](https://github.com/eneo-ai/eneo/pull/1644). This branch holds only the review images and this index. Keep it separate from the product branch to preserve the links.

The same editor settings row was rendered in Chromium with the same two fictional specialists, Budget and HR. The previous row is from `8a615906bf`. The updated row is from `11998dcc531c39fa79b745d14efb924314720ec4`. The isolated Svelte fixture uses the real editor markup, components, styles, localized messages and Eneo SDK with the endpoint response supplied locally. No customer data or live model is involved. The chat transcript has no visual changes.

## Swedish, 1,100 pixels, light theme

![Before](before-sv-1100.png)

![After with the explanation collapsed](closed-sv-1100.png)

![After with the explanation visible](after-sv-1100.png)

![Exact instructions](exact-sv-1100.png)

## English, 390 pixels, dark theme

| Before | Default | Explanation |
| --- | --- | --- |
| ![Before](before-en-390.png) | ![Default](closed-en-390.png) | ![Explanation](after-en-390.png) |

[Expanded instructions](exact-en-390.png)

## Swedish, 320 pixels, light theme

| Before | Default | Explanation |
| --- | --- | --- |
| ![Before](before-sv-320.png) | ![Default](closed-sv-320.png) | ![Explanation](after-sv-320.png) |

[Expanded instructions](exact-sv-320.png)
