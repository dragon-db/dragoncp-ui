import { useSyncExternalStore } from "react";
import type { Socket } from "socket.io-client";
import { getSocket, onSocketReplaced } from "@/services/socket";

/**
 * The live connection, or null while live updates are off.
 *
 * Use this in a component, never `getSocket()` inside an effect that runs once:
 * live updates can be switched on while the page is open, and an effect that
 * found no socket the first time never binds its listeners.
 */
export function useSocket(): Socket | null {
  return useSyncExternalStore(onSocketReplaced, getSocket);
}
