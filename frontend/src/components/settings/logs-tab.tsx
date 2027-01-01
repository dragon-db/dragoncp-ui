import { BackendLogPanel } from "./backend-log-panel";
import { LiveConnectionTiles, SessionsCard } from "./websocket-panel";

/** Where to look when something is off: the log first, then the live connections. */
export function LogsTab() {
  return (
    <div className="space-y-4">
      <BackendLogPanel />
      <LiveConnectionTiles />
      <SessionsCard />
    </div>
  );
}
