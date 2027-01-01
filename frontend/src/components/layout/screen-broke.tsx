import type { ErrorComponentProps } from "@tanstack/react-router";
import { IconAlertTriangle, IconRefresh } from "@tabler/icons-react";
import { Button } from "@/components/ui/button";

/** In place of a screen that could not be drawn. The error is in the log by now. */
export function ScreenBroke({ error }: ErrorComponentProps) {
  return (
    <div role="alert" className="flex flex-col items-center gap-3 px-5 py-20 text-center">
      <IconAlertTriangle className="size-8 text-rose-300" />
      <h1 className="text-lg font-semibold text-foreground">This page stopped working</h1>
      <p className="max-w-md text-[15px] text-pretty text-muted-foreground">
        Syncs go on as usual. Reload the page. If it happens again, the reason is under Settings,
        Logs.
      </p>
      <Button className="max-sm:h-11" onClick={() => window.location.reload()}>
        <IconRefresh className="size-4" />
        Reload
      </Button>
      <p className="max-w-md font-mono text-[13px] break-words text-muted-foreground">
        {error instanceof Error ? error.message : String(error)}
      </p>
    </div>
  );
}
