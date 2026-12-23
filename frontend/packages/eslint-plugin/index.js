import fs from "fs";

import noIgnoredUnsub from "./rules/no-ignored-unsubscriber.js";
import noIgnoredRemoveHandler from "./rules/no-ignored-removehandler.js";
import noHardcodedText from "./rules/no-hardcoded-text.js";
import noLiteralAccessibleName from "./rules/no-literal-accessible-name.js";
import noRawColor from "./rules/no-raw-color.js";
import noWeakFocusIndicator from "./rules/no-weak-focus-indicator.js";
import noBusyDisabledButton from "./rules/no-busy-disabled-button.js";
import noUnawaitedLoadRequest from "./rules/no-unawaited-load-request.js";

const pkg = JSON.parse(
  fs.readFileSync(new URL("./package.json", import.meta.url), "utf8"),
);

/** @type {import("eslint").ESLint.Plugin} */
const plugin = {
  meta: {
    name: pkg.name,
    version: pkg.version,
  },
  configs: {},
  rules: {
    "no-ignored-unsubscriber": noIgnoredUnsub,
    "no-ignored-removehandler": noIgnoredRemoveHandler,
    "no-hardcoded-text": noHardcodedText,
    "no-literal-accessible-name": noLiteralAccessibleName,
    "no-raw-color": noRawColor,
    "no-weak-focus-indicator": noWeakFocusIndicator,
    "no-busy-disabled-button": noBusyDisabledButton,
    "no-unawaited-load-request": noUnawaitedLoadRequest,
  },
};

Object.assign(plugin.configs, {
  recommended: [
    {
      plugins: {
        eneo: plugin,
      },
      rules: {
        "eneo/no-ignored-unsubscriber": "error",
        "eneo/no-ignored-removehandler": "error",
      },
    },
  ],
});

export default plugin;
