import { defineConfig, globalIgnores } from "eslint/config";
import tseslint from "typescript-eslint";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";
import importPlugin from "eslint-plugin-import";
import jsxA11y from "eslint-plugin-jsx-a11y";
import globals from "globals";
import eneo from "@eneo/eslint-plugin";

const generatedAndVendored = [
  "src/lib/api/schema.d.ts",
  "src/lib/i18n/**",
  "src/components/ai-elements/**",
  "src/components/ui/**",
  "src/**/*.test.{ts,tsx}"
];

// UI that never ships: tests.
// Vendored primitives DO ship, so the accessibility rules cover them too.
const notShippedUi = ["src/**/*.test.tsx"];

// Astryx parts we wrap to work around their gaps (AGENTS.md → Reuse before
// you build).
const astryxWrappedImports = [
  {
    name: "@astryxdesign/core/Table",
    importNames: ["Table"],
    message:
      'Use `Table` from "@/components/astryx/table": it must be named, and keeps pinned columns in place.'
  },
  {
    name: "@astryxdesign/core/Typeahead",
    importNames: ["Typeahead"],
    message:
      'Use `Typeahead` from "@/components/astryx/typeahead": its input takes a KEYBOARD preset.'
  },
  {
    name: "@astryxdesign/core/Tokenizer",
    importNames: ["Tokenizer"],
    message:
      'Use `Tokenizer` from "@/components/astryx/tokenizer": it stays a field on a phone, and its input takes a KEYBOARD preset.'
  },
  {
    name: "@astryxdesign/core/TextInput",
    message:
      'Use `TextInput` from "@/components/astryx/text-input": its search key puts the phone keyboard away.'
  },
  {
    name: "@astryxdesign/core/Collapsible",
    message:
      'Use `Collapsible` and `CollapsibleGroup` from "@/components/astryx/collapsible": it glides what follows it in the page or the chat.'
  },
  {
    name: "@astryxdesign/core/Dialog",
    message:
      'Use `Dialog` and `DialogHeader` from "@/components/astryx/dialog": it tells the page when its opener is gone, so focus lands where the page chose.'
  },
  {
    name: "@astryxdesign/core/AlertDialog",
    message:
      'Use `AlertDialog` from "@/components/astryx/alert-dialog": it tells the page when its opener is gone, so focus lands where the page chose.'
  }
];

const eslintConfig = defineConfig([
  react.configs.flat.recommended,
  reactHooks.configs.flat.recommended,
  ...tseslint.configs.recommended,
  {
    plugins: { import: importPlugin, "jsx-a11y": jsxA11y },
    languageOptions: {
      globals: { ...globals.browser, ...globals.node }
    },
    settings: { react: { version: "detect" } },
    // Preserve the existing React/TypeScript policy while changing the preset owner.
    // Source TSX receives the stricter accessibility policy below.
    rules: {
      "import/no-anonymous-default-export": "warn",
      "react/no-unknown-property": "off",
      "react/react-in-jsx-scope": "off",
      "react/prop-types": "off",
      "react/jsx-no-target-blank": "off",
      "@typescript-eslint/no-unused-vars": "warn",
      "@typescript-eslint/no-unused-expressions": "warn",
      "jsx-a11y/alt-text": ["warn", { elements: ["img"], img: ["Image"] }],
      "jsx-a11y/aria-props": "warn",
      "jsx-a11y/aria-proptypes": "warn",
      "jsx-a11y/aria-unsupported-elements": "warn",
      "jsx-a11y/role-has-required-aria-props": "warn",
      "jsx-a11y/role-supports-aria-props": "warn"
    }
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/lib/navigation.ts", "src/**/*.test.{ts,tsx}", "src/test/**"],
    rules: {
      "no-restricted-syntax": [
        "error",
        {
          selector:
            "CallExpression[callee.object.property.name='history'][callee.property.name='replaceState'][arguments.0.raw='null']",
          message: "Use replaceUrl from @/lib/navigation: the router owns silent URL updates."
        },
        {
          // vh is the tallest the viewport gets (Safari's toolbar included), and a
          // utility beats the dialog's own dvh cap, so a footer falls under it.
          selector:
            "Literal[value=/(^|[\\s:])(max-|min-)?h-\\[[0-9.]+vh\\]/], TemplateElement[value.raw=/(^|[\\s:])(max-|min-)?h-\\[[0-9.]+vh\\]/]",
          message: "Use dvh (h-[60dvh]): vh ignores Safari's toolbar."
        },
        {
          // 100vh: the tallest the viewport gets, toolbar and keyboard not counted.
          selector:
            "Literal[value=/(^|[\\s:])(min-|max-)?h-screen($|[\\s])/], TemplateElement[value.raw=/(^|[\\s:])(min-|max-)?h-screen($|[\\s])/]",
          message: "Use h-dvh (an app frame) or min-h-svh (a page): h-screen is 100vh."
        },
        {
          // A phone turned sideways has 280 to 300 px: a 3xx px floor cannot be met.
          selector:
            "Literal[value=/(^|[\\s:])min-h-\\[[3-9][0-9]{2}px\\]/], TemplateElement[value.raw=/(^|[\\s:])min-h-\\[[3-9][0-9]{2}px\\]/]",
          message:
            "A min-height of 300 px or more cannot hold on a phone turned sideways (280 to 300 px): use a clamp or key it on min-height: 40rem."
        },
        {
          // Hidden until hovered: a finger has no hover (motion-touch: nothing behind hover).
          selector:
            'Literal[value=/(opacity-0|invisible)[^"]*(group-)?hover:(opacity-100|visible)/], TemplateElement[value.raw=/(opacity-0|invisible)[^"]*(group-)?hover:(opacity-100|visible)/]',
          message:
            "Do not reveal anything on hover only: touch has no hover. Show it, or put it in a menu."
        },
        {
          // Astryx puts a menu's className on the menu, not on its button: a
          // size meant for the button squeezed the answer's menu to 44 px.
          selector:
            "JSXOpeningElement[name.name=/^(MoreMenu|DropdownMenu)$/] > JSXAttribute[name.name='className']",
          message:
            "MoreMenu and DropdownMenu put className on the menu, not the button, which the theme already sizes for touch. Style the button through DropdownMenu's `button`."
        }
      ]
    }
  },
  {
    plugins: {
      eneo
    }
  },
  globalIgnores([
    // Frozen Next output remains until its routes and build are removed.
    "out/**",
    "build/**",
    // Vite build output and the TanStack Router route tree it generates.
    "dist/**",
    "src/routeTree.gen.ts",
    // Generated by `bun run theme:build` from src/theme/eneo-theme.ts.
    "src/theme/eneo.js",
    "src/theme/eneo.d.ts",
    "src/theme/eneo.variants.d.ts"
  ]),
  {
    // Vendored AI Elements (shadcn-style editable source). Upstream patterns
    // occasionally trip strict rules; relax instead of forking every file.
    files: ["src/components/ai-elements/**"],
    rules: {
      "react-hooks/refs": "off",
      "react-hooks/static-components": "off",
      "@typescript-eslint/no-unused-vars": "off"
    }
  },
  {
    // Port the shared eneo color guardrail to web-next app source. Vendored
    // primitives are intentionally exempted above and should stay close to
    // their upstream implementations.
    files: ["src/**/*.{ts,tsx}"],
    ignores: generatedAndVendored,
    rules: {
      "eneo/no-raw-color": "error"
    }
  },
  {
    // Block hardcoded human-facing JSX text in app code; route copy through
    // use-intl messages instead. Accessible names and descriptions in
    // attributes (aria-label, title, alt, placeholder, label, tooltip, …)
    // belong to eneo/no-literal-accessible-name below, so each literal is
    // reported once; this rule checks the text between tags and the other
    // display props.
    files: ["src/**/*.tsx"],
    // The last-resort boundary must render when the intl provider itself fails
    // (migration task eneo-web-next-vite-ded5.6.2, like app/global-error.tsx).
    ignores: [...generatedAndVendored, "src/components/shell/root-error-boundary.tsx"],
    rules: {
      "eneo/no-hardcoded-text": [
        "error",
        {
          attributes: ["hint", "submitLabel"],
          ignore: [
            "Eneo\\.ai",
            "^(web-next|· backend)$",
            "^https?://$",
            "^(CSV|JSON|JSONL|PDF|URL|HTTP|HTTPS|OIDC|MCP|API|ID)$",
            "^SharePoint$",
            "^s$",
            "^(Ctrl|Enter|Shift|Alt|Cmd|Tab|Esc)$"
          ]
        }
      ]
    }
  },
  {
    // Accessibility: WCAG 2.2 AA, see ACCESSIBILITY.md. eslint-plugin-jsx-a11y's
    // strict set plus two rules it leaves out. Plugin registration is shared
    // above; this block owns the stricter policy for shipped UI.
    //
    // Existing violations are baselined in eslint-suppressions.json and new ones
    // fail `bun run lint`. Fix, don't suppress; after fixing a baselined
    // violation run `bunx eslint --prune-suppressions` so the baseline shrinks.
    files: ["src/**/*.tsx"],
    ignores: notShippedUi,
    settings: {
      "jsx-a11y": {
        // Astryx `as="…"` renders that element; Image and Link wrappers are
        // checked like <img> and <a>.
        polymorphicPropName: "as",
        components: { Image: "img", Link: "a" }
      }
    },
    rules: {
      ...jsxA11y.flatConfigs.strict.rules,
      // Added to strict: focusable content inside aria-hidden (4.1.2) and
      // invalid lang values (3.1.1, 3.1.2).
      "jsx-a11y/no-aria-hidden-on-focusable": "error",
      "jsx-a11y/lang": "error",
      // Configured: text up to three levels deep counts as a wrapping label's
      // text (label + description spans), and the shadcn form primitives count
      // as controls.
      "jsx-a11y/label-has-associated-control": [
        "error",
        {
          depth: 3,
          labelComponents: ["Label"],
          controlComponents: [
            "Input",
            "Textarea",
            "Checkbox",
            "Switch",
            "RadioGroupItem",
            "SelectTrigger",
            "Slider"
          ]
        }
      ],
      // Relaxed from strict: a scrollable region must be focusable to scroll by
      // keyboard (2.1.1), so tabIndex={0} is allowed on role="region" (with an
      // accessible name) and on role="tabpanel" (WAI-ARIA tabs pattern).
      "jsx-a11y/no-noninteractive-tabindex": ["error", { roles: ["tabpanel", "region"], tags: [] }],
      // Accessible names and descriptions come from use-intl, never literals.
      "eneo/no-literal-accessible-name": "error"
    }
  },
  {
    // Toasts (2.2.1): errors and warnings stay until the user closes them.
    // src/lib/toast.ts owns that policy, so it and the Toaster are the only
    // shipped code that talks to sonner. Loading placeholders (4.1.3):
    // LoadingState is the only one, a status region with a translated label.
    files: ["src/**/*.{ts,tsx}"],
    ignores: [
      "src/lib/toast.ts",
      "src/components/ui/sonner.tsx",
      "src/**/*.test.{ts,tsx}",
      "src/test/**"
    ],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "sonner",
              message:
                "Use `toast` from @/lib/toast: it keeps errors and warnings up until they are closed."
            },
            {
              name: "@/components/ui/skeleton",
              message:
                "Use `LoadingState` from @/components/composites/loading-state: it tells screen readers the content is loading."
            }
          ]
        }
      ]
    }
  },
  {
    // Tests take their translator from testTranslator: createTranslator handed
    // a catalog literal makes use-intl infer every key, minutes of type
    // checking. The block above leaves tests out, so this rule is the only
    // no-restricted-imports that applies to them.
    files: ["src/**/*.test.{ts,tsx}", "src/test/**"],
    ignores: ["src/test/i18n.ts"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "use-intl",
              importNames: ["createTranslator"],
              message: "Use `testTranslator` from @/test/i18n: it keeps the catalog's types cheap."
            },
            {
              name: "use-intl/core",
              importNames: ["createTranslator"],
              message: "Use `testTranslator` from @/test/i18n: it keeps the catalog's types cheap."
            }
          ]
        }
      ]
    }
  },
  {
    // Visible focus (2.4.7, 1.4.11): no translucent focus rings (`ring-ring/50`
    // is about 2:1) and no `outline-none` without a focus-visible replacement
    // in the same class list. Class strings live in .ts files too.
    files: ["src/**/*.{ts,tsx}"],
    ignores: [...notShippedUi, "src/**/*.test.ts"],
    rules: {
      "eneo/no-weak-focus-indicator": "error"
    }
  },
  {
    // Busy buttons keep focus (2.4.3; ACCESSIBILITY.md → Forms): a button
    // that disables itself while its own action runs drops focus to the page.
    // Cancel, Back, Close and the discard/reset of a form may wait while the
    // action runs: the action holds the focus then.
    files: ["src/**/*.tsx"],
    ignores: notShippedUi,
    rules: {
      "eneo/no-busy-disabled-button": [
        "error",
        {
          dismissLabels: [
            "cancel",
            "back",
            "go_back",
            "close",
            "discard_changes",
            "discard_all_changes",
            "reset"
          ]
        }
      ]
    }
  },
  {
    // Astryx parts we wrap (astryxWrappedImports), and server code. A separate
    // rule from no-restricted-imports above, so neither block replaces the
    // other's options. Flat config replaces a rule's options per file instead
    // of merging them: later restrictions extend this block's `paths`; never
    // add a competing block with the same rule.
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/components/astryx/**"],
    rules: {
      "@typescript-eslint/no-restricted-imports": [
        "error",
        {
          paths: [
            ...astryxWrappedImports,
            { name: "server-only", message: "Server behavior belongs to FastAPI." }
          ]
        }
      ]
    }
  },
  {
    // Deprecated APIs (TanStack Query methods, React types, DOM properties)
    // are replaced while their successors exist, not when a major upgrade
    // removes them. The rule needs type information, so this block turns on
    // typed linting for app source.
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/lib/api/schema.d.ts"],
    languageOptions: {
      parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname }
    },
    rules: {
      "@typescript-eslint/no-deprecated": "error"
    }
  }
]);

export default eslintConfig;
