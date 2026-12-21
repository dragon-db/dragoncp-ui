import { useEffect } from "react";

/**
 * Mobile keyboards can shorten and pan the visual viewport while fixed
 * elements and dvh still use the full layout viewport. The dialogs live in
 * portals, so share the visible bounds with them for this route's lifetime.
 */
export function useExploreViewport() {
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const root = document.documentElement;
    let frame = 0;

    function reset() {
      root.style.removeProperty("--ex-visible");
      root.style.removeProperty("--ex-bottom");
      root.style.removeProperty("--ex-top");
      root.style.removeProperty("--ex-room");
      root.removeAttribute("data-ex-short");
      root.removeAttribute("data-ex-keyboard");
    }

    const update = () => {
      frame = 0;
      // Leave pinch zoom and panning to the browser.
      if (viewport.scale !== 1 || !viewport.height) {
        reset();
        return;
      }
      const top = Math.max(0, viewport.offsetTop);
      const bottom = Math.max(0, window.innerHeight - top - viewport.height);
      root.style.setProperty("--ex-visible", `${viewport.height}px`);
      root.style.setProperty("--ex-bottom", `${bottom}px`);
      root.style.setProperty("--ex-top", `${top}px`);
      const covered = window.innerHeight - viewport.height > 100;
      const short = viewport.height < 520 || covered;
      root.toggleAttribute("data-ex-keyboard", covered);
      root.toggleAttribute("data-ex-short", short);
      const page = short && document.querySelector(".explore");
      if (page) {
        const room = top + viewport.height - page.getBoundingClientRect().top;
        root.style.setProperty("--ex-room", `${Math.max(0, room)}px`);
      }

      // The browser may have scrolled to the field before resizing its pane.
      const input = document.activeElement;
      if (!short || !(input instanceof HTMLInputElement || input instanceof HTMLTextAreaElement))
        return;
      const pane = input.closest<HTMLElement>(
        ".pop-body, .track-options, .track-preview, .ex-dialog, .explore"
      );
      if (!pane || pane.scrollHeight <= pane.clientHeight) return;
      const field = input.getBoundingClientRect();
      const bounds = pane.getBoundingClientRect();
      const below = field.bottom - bounds.bottom + 16;
      const above = field.top - bounds.top - 16;
      if (below > 0) pane.scrollTop += below;
      else if (above < 0) pane.scrollTop += above;
    };

    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(update);
    };
    update();
    viewport.addEventListener("resize", schedule);
    viewport.addEventListener("scroll", schedule);
    window.addEventListener("resize", schedule);
    document.addEventListener("focusin", schedule);
    return () => {
      cancelAnimationFrame(frame);
      viewport.removeEventListener("resize", schedule);
      viewport.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      document.removeEventListener("focusin", schedule);
      reset();
    };
  }, []);
}
