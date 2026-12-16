import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import tseslint from "typescript-eslint";
import { defineConfig, globalIgnores } from "eslint/config";

export default defineConfig([
  globalIgnores(["dist"]),
  {
    files: ["**/*.{ts,tsx}"],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    rules: {
      // One time layer. `src/lib/time.ts` is the only file that may build a
      // Date or format one; everything else calls it, so every time on screen
      // follows the display rule the backend declares. `Date.now()` stays
      // allowed: it is a plain number with no zone in it.
      "no-restricted-syntax": [
        "error",
        {
          selector: "NewExpression[callee.name='Date']",
          message:
            "Build no Date outside src/lib/time.ts. Use toMs(), parseApiTime() or nowIso() from @/lib/time.",
        },
        {
          selector: "CallExpression[callee.object.name='Date'][callee.property.name='parse']",
          message: "Use toMs() from @/lib/time: Date.parse guesses the zone of a zone-less time.",
        },
        {
          selector: "CallExpression[callee.property.name=/^toLocale(Time|Date)String$/]",
          message: "Use clock(), day(), dateTime() or stamp() from @/lib/time.",
        },
        {
          selector:
            "MemberExpression[object.name='Intl'][property.name=/^(DateTimeFormat|RelativeTimeFormat)$/]",
          message: "Use the formatters in @/lib/time.",
        },
      ],
      "react-refresh/only-export-components": [
        "error",
        {
          allowConstantExport: true,
          allowExportNames: [
            "badgeVariants",
            "buttonVariants",
            "tabsListVariants",
            "useComboboxAnchor",
            "useSidebar",
          ],
        },
      ],
    },
  },
  {
    files: ["src/lib/time.ts", "src/lib/time.test.ts"],
    rules: { "no-restricted-syntax": "off" },
  },
]);
