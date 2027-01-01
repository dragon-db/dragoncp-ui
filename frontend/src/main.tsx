import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { RouterProvider, createRouter } from "@tanstack/react-router";

import "./index.css";
import { ScreenBroke } from "./components/layout/screen-broke";
import { ensureTimeRule } from "./lib/time";
import { routeTree } from "./routeTree.gen";
import { reportBrowserError, watchForErrors } from "./services/browser-errors";

// Create the router instance
const router = createRouter({
  routeTree,
  defaultErrorComponent: ScreenBroke,
  defaultOnCatch: (error, info) =>
    reportBrowserError("screen", error, info?.componentStack ?? undefined),
});
watchForErrors(router);

// Register router for type safety
declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}

// The first render waits for the display rule (zone and time format), so no
// time is ever drawn in the device's own format. Served by DragonCP, the page
// already carries the rule and this resolves at once.
void ensureTimeRule().then(() => {
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <RouterProvider router={router} />
    </StrictMode>
  );
});
