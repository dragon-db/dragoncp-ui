import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Dialog } from "@base-ui/react/dialog";
import {
  IconChevronLeft,
  IconChevronRight,
  IconPhoto,
  IconPhotoOff,
  IconLoader2,
  IconZoomIn,
  IconZoomOut,
  IconX,
} from "@tabler/icons-react";
import { useLocalPicture } from "@/hooks/useLocalFiles";
import type { FileEntry, FileLibrary } from "@/lib/local-files-types";
import { sizeText } from "./vocab";

/**
 * The pop-up that shows one picture from the folder open in Explore's Local
 * view: a poster, a backdrop, an episode thumbnail. A bottom sheet on a phone.
 *
 * It only looks. The picture is read from the media server as it is, and the
 * other pictures of the same folder are one step away with the arrow keys.
 */

export interface PictureTarget {
  library: FileLibrary;
  /** The picture on screen, as a path inside the library. */
  path: string;
  /** Every picture in the same folder, in the order the list shows them. */
  pictures: FileEntry[];
}

/** "image/jpeg" as a person says it. */
function kindWord(type: string): string {
  const word = type.replace(/^image\//, "").toUpperCase();
  return word === "JPEG" ? "JPG" : word;
}

/** An address the page can draw the file from, for as long as it is on screen. */
function usePictureAddress(file: Blob | undefined): string | null {
  const [made, setMade] = useState<{ file: Blob; address: string } | null>(null);
  useEffect(() => {
    if (!file) return;
    const address = URL.createObjectURL(file);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the address exists only once the browser has made it, and is handed back when the picture leaves
    setMade({ file, address });
    return () => URL.revokeObjectURL(address);
  }, [file]);
  return made && made.file === file ? made.address : null;
}

function Body({ target, onMove }: { target: PictureTarget; onMove: (path: string) => void }) {
  const { library, path, pictures } = target;
  const index = pictures.findIndex((entry) => entry.path === path);
  const entry = index >= 0 ? pictures[index] : null;
  const name = entry?.name ?? path.split("/").pop() ?? path;
  const before = index > 0 ? pictures[index - 1] : null;
  const after = index >= 0 && index < pictures.length - 1 ? pictures[index + 1] : null;

  const picture = useLocalPicture(library, path);
  const address = usePictureAddress(picture.data);
  // What the browser found once it had drawn the picture, or that it could not.
  const [drawn, setDrawn] = useState<{
    address: string;
    width: number;
    height: number;
    failed: boolean;
  } | null>(null);
  const seen = drawn && drawn.address === address ? drawn : null;

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      if (event.key === "ArrowLeft" && before) {
        event.preventDefault();
        onMove(before.path);
      } else if (event.key === "ArrowRight" && after) {
        event.preventDefault();
        onMove(after.path);
      }
    }
    // Heard before the pop-up itself, which keeps arrow keys to itself.
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  });

  const stage = useRef<HTMLDivElement>(null);
  const image = useRef<HTMLImageElement>(null);
  const touch = useRef<{ x: number; y: number } | null>(null);
  const [zoom, setZoom] = useState<{ address: string; width: number } | null>(null);
  const width = zoom && zoom.address === address ? zoom.width : undefined;
  // Give small icons a readable footprint without stretching a narrow banner.
  const tiny = seen && Math.max(seen.width, seen.height) < 96 && !seen.failed;

  function toggleZoom() {
    const img = image.current;
    if (!img || !address || !seen) return;
    setZoom(width ? null : { address, width: Math.max(img.naturalWidth, img.clientWidth * 2) });
  }

  useLayoutEffect(() => {
    const box = stage.current;
    if (!box || !width) return;
    box.scrollLeft = (box.scrollWidth - box.clientWidth) / 2;
    box.scrollTop = (box.scrollHeight - box.clientHeight) / 2;
  }, [width]);

  useEffect(() => {
    const box = stage.current;
    if (!box || width) return;
    // A fling on a fitted image can swallow the next tap. Keep native
    // scrolling for zoomed pictures and allow two-finger gestures.
    function preventFling(event: TouchEvent) {
      if (event.cancelable && event.touches.length === 1) event.preventDefault();
    }
    box.addEventListener("touchmove", preventFling, { passive: false });
    return () => box.removeEventListener("touchmove", preventFling);
  }, [width]);

  const problem = picture.isError
    ? picture.error instanceof Error
      ? picture.error.message
      : "That picture could not be read."
    : seen?.failed
      ? "This browser could not draw the picture."
      : null;

  return (
    <>
      <div className="pic-head">
        <IconPhoto className="pic-symbol" aria-hidden />
        <div className="min-w-0" aria-live="polite" aria-atomic="true">
          <Dialog.Title render={<h2 />} key={path}>
            {name}
          </Dialog.Title>
          <p className="pic-meta">
            {picture.data && <span>{kindWord(picture.data.type)}</span>}
            {seen && !seen.failed && (
              <span>
                {seen.width} × {seen.height} px
              </span>
            )}
            <span>{sizeText(picture.data?.size ?? entry?.size ?? null)}</span>
          </p>
        </div>
      </div>
      <div
        ref={stage}
        className="pic-stage"
        data-zoomed={!!width}
        onTouchStart={(event) => {
          const point = event.touches[0];
          touch.current =
            !width && event.touches.length === 1 ? { x: point.clientX, y: point.clientY } : null;
        }}
        onTouchEnd={(event) => {
          const start = touch.current;
          touch.current = null;
          if (!start || width || event.touches.length) return;
          const end = event.changedTouches[0];
          const dx = end.clientX - start.x;
          if (Math.abs(dx) < Math.max(48, 2 * Math.abs(end.clientY - start.y))) return;
          const next = dx < 0 ? after : before;
          if (next) onMove(next.path);
        }}
      >
        {problem ? (
          <p className="pic-note" role="alert">
            <IconPhotoOff aria-hidden />
            {problem}
          </p>
        ) : (
          <>
            {!seen && (
              <p className="pic-note" role="status">
                <IconLoader2 className="spin" aria-hidden />
                Loading picture…
              </p>
            )}
            {address && (
              <img
                key={address}
                ref={image}
                className="pic-img"
                hidden={!seen}
                style={{
                  width:
                    width ??
                    (tiny ? (96 * seen.width) / Math.max(seen.width, seen.height) : undefined),
                  imageRendering: tiny ? "pixelated" : undefined,
                }}
                src={address}
                alt={name}
                draggable={false}
                onLoad={(event) =>
                  setDrawn({
                    address,
                    width: event.currentTarget.naturalWidth,
                    height: event.currentTarget.naturalHeight,
                    failed: false,
                  })
                }
                onError={() => setDrawn({ address, width: 0, height: 0, failed: true })}
              />
            )}
          </>
        )}
      </div>
      <div className="pic-foot">
        <button
          type="button"
          className="btn quiet"
          onClick={toggleZoom}
          disabled={!seen || !!problem}
        >
          {width ? (
            <IconZoomOut className="ico" aria-hidden />
          ) : (
            <IconZoomIn className="ico" aria-hidden />
          )}
          {width ? "Fit" : "Zoom in"}
        </button>
        {pictures.length > 1 && index >= 0 && (
          <div className="pic-pager">
            <button
              type="button"
              className="btn"
              title="Previous picture (←)"
              aria-label="Previous picture"
              disabled={!before}
              onClick={() => before && onMove(before.path)}
            >
              <IconChevronLeft className="ico" aria-hidden />
              <span>Previous</span>
            </button>
            <span className="pic-count">
              {index + 1} of {pictures.length}
            </span>
            <button
              type="button"
              className="btn"
              title="Next picture (→)"
              aria-label="Next picture"
              disabled={!after}
              onClick={() => after && onMove(after.path)}
            >
              <span>Next</span>
              <IconChevronRight className="ico" aria-hidden />
            </button>
          </div>
        )}
      </div>
    </>
  );
}

export function PicturePop({
  target,
  onMove,
  onClose,
}: {
  target: PictureTarget | null;
  /** Step to another picture of the same folder. */
  onMove: (path: string) => void;
  onClose: () => void;
}) {
  // Kept while the pop-up animates out, so it does not empty before it is gone.
  const [shown, setShown] = useState(target);
  if (target && target !== shown) setShown(target);
  const closeRef = useRef<HTMLButtonElement>(null);

  return (
    <Dialog.Root
      open={target !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Dialog.Portal>
        <Dialog.Backdrop className="rs-backdrop" />
        <Dialog.Popup className="rs-pop fm-pop pic-pop" initialFocus={closeRef}>
          <div className="pop-top">
            <Dialog.Close ref={closeRef} className="btn quiet x" aria-label="Close">
              <IconX className="ico" aria-hidden />
            </Dialog.Close>
          </div>
          {shown && <Body target={shown} onMove={onMove} />}
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
