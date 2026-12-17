import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, WheelEvent as ReactWheelEvent } from "react";
import { ChevronLeft, ChevronRight, Maximize2, Play } from "lucide-react";
import { api } from "../lib/api";
import type { Media } from "../lib/api";
import { formatDateTime } from "../lib/format";
import { aspectOf } from "./PostRows";

/*
 * Windowed carousel: only the centre item, two neighbours each side and one
 * hidden item beyond them (already in place to slide in) exist in the DOM,
 * so memory stays flat however large the gallery is. Each item is keyed by
 * its id and positioned purely with transform + opacity; moving to the next
 * item only changes those two values, which CSS transitions animate on the
 * compositor (smooth even while the main thread is busy). Neighbours use
 * the small server thumbnails; only the centre loads the full-size file.
 */

const VISIBLE = 2; // neighbours shown each side
const WINDOW = VISIBLE + 1; // plus one hidden each side, ready to slide in
const SCALE = [1, 0.52, 0.34, 0.26];
// Phones: neighbours overlap behind the centre (cover-flow) so all four
// still fit beside a usefully large centre image.
const SCALE_NARROW = [1, 0.6, 0.4, 0.3];
const OVERLAP_NARROW = 0.45; // fraction of the side-by-side spacing kept
const OPACITY = [1, 0.8, 0.5, 0];
const GAP = 18; // px between items, on screen
const EDGE = 40; // px kept clear at each side of the stage
const SWIPE_PX = 60; // drag distance that counts as a swipe
const EASE = "cubic-bezier(0.22, 1, 0.36, 1)";
const DURATION = 450; // ms

interface CarouselViewProps {
  items: Media[];
  index: number;
  total: number;
  /** Arrow keys drive the carousel only while this is true. */
  active: boolean;
  onIndexChange: (index: number) => void;
  onOpen: (index: number) => void;
  onNeedMore: () => void;
}

export default function CarouselView({
  items,
  index,
  total,
  active,
  onIndexChange,
  onOpen,
  onNeedMore,
}: CarouselViewProps) {
  const stageRef = useRef<HTMLDivElement>(null);
  const trackRef = useRef<HTMLDivElement>(null);
  const [stage, setStage] = useState({ w: 0, h: 0 });

  useLayoutEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => {
      setStage({ w: entry.contentRect.width, h: entry.contentRect.height });
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const go = useCallback(
    (next: number) => {
      const clamped = Math.max(0, Math.min(items.length - 1, next));
      if (clamped !== index) onIndexChange(clamped);
    },
    [items.length, index, onIndexChange],
  );

  useEffect(() => {
    if (!active) return;
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target && (/^(INPUT|SELECT|TEXTAREA)$/.test(target.tagName) || target.isContentEditable)) {
        return;
      }
      if (event.key === "ArrowRight") {
        event.preventDefault();
        go(index + 1);
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        go(index - 1);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active, go, index]);

  // Fetch the next page before the hidden slot runs out of items.
  useEffect(() => {
    if (items.length < total && index >= items.length - 1 - WINDOW) onNeedMore();
  }, [index, items.length, total, onNeedMore]);

  // Decode the full-size files either side of the centre ahead of time, so
  // the next one is sharp the moment it arrives. Anything further away is
  // released (dropping the reference lets the browser free the bitmap).
  const preloaded = useRef(new Map<number, HTMLImageElement>());
  useEffect(() => {
    const keep = new Map<number, HTMLImageElement>();
    for (const step of [1, -1]) {
      const media = items[index + step];
      if (!media || media.media_type !== "image") continue;
      let img = preloaded.current.get(media.id);
      if (!img) {
        img = new Image();
        img.decoding = "async";
        img.src = api.mediaFileUrl(media.id);
        img.decode().catch(() => undefined);
      }
      keep.set(media.id, img);
    }
    preloaded.current = keep;
  }, [index, items]);

  // ---- swipe (pointer) and trackpad (wheel) ----------------------------------
  const drag = useRef<{ id: number; x: number; y: number; dx: number; moving: boolean } | null>(null);
  const suppressClick = useRef(false);

  const setTrack = (dx: number, animate: boolean) => {
    const track = trackRef.current;
    if (!track) return;
    track.style.transition = animate ? `transform ${DURATION}ms ${EASE}` : "none";
    track.style.transform = `translate3d(${dx}px, 0, 0)`;
  };

  const onPointerDown = (event: ReactPointerEvent) => {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY, dx: 0, moving: false };
  };

  const onPointerMove = (event: ReactPointerEvent) => {
    const d = drag.current;
    if (!d || d.id !== event.pointerId) return;
    let dx = event.clientX - d.x;
    const dy = event.clientY - d.y;
    if (!d.moving) {
      // Mostly-vertical movement is left to the page (touch-action: pan-y).
      if (Math.abs(dx) < 8 || Math.abs(dx) < Math.abs(dy)) return;
      d.moving = true;
      stageRef.current?.setPointerCapture(event.pointerId);
    }
    const atEdge = (dx > 0 && index === 0) || (dx < 0 && index === items.length - 1);
    if (atEdge) dx *= 0.35; // rubber-band at the ends
    d.dx = dx;
    setTrack(dx, false);
  };

  const endDrag = (event: ReactPointerEvent) => {
    const d = drag.current;
    if (!d || d.id !== event.pointerId) return;
    drag.current = null;
    if (!d.moving) return;
    suppressClick.current = true;
    requestAnimationFrame(() => {
      suppressClick.current = false;
    });
    setTrack(0, true);
    if (d.dx <= -SWIPE_PX) go(index + (d.dx <= -SWIPE_PX * 4 ? 2 : 1));
    else if (d.dx >= SWIPE_PX) go(index - (d.dx >= SWIPE_PX * 4 ? 2 : 1));
  };

  // One step per sideways trackpad gesture, however many events it fires.
  const quietUntil = useRef(0);
  const onWheel = (event: ReactWheelEvent) => {
    if (Math.abs(event.deltaX) <= Math.abs(event.deltaY)) return;
    const now = performance.now();
    const fresh = now > quietUntil.current;
    quietUntil.current = now + 220;
    if (fresh && Math.abs(event.deltaX) > 4) go(index + (event.deltaX > 0 ? 1 : -1));
  };

  // ---- geometry -------------------------------------------------------------------
  // Each item's box is fitted once into the centre frame and never changes
  // while navigating, so moving costs no layout — only transforms.
  const narrow = stage.w < 768;
  const scales = narrow ? SCALE_NARROW : SCALE;
  const capH = stage.h * 0.9;
  const capW = narrow
    ? stage.w * 0.62
    : (stage.w - GAP * 4 - EDGE * 2) / (1 + 2 * (SCALE[1] + SCALE[2]));
  const boxOf = (media: Media) => {
    const aspect = aspectOf(media);
    let h = capH;
    let w = h * aspect;
    if (w > capW) {
      w = capW;
      h = w / aspect;
    }
    return { w, h };
  };

  const slots: { media: Media; offset: number; x: number; w: number; h: number }[] = [];
  if (stage.w > 0 && items[index]) {
    const centre = boxOf(items[index]);
    slots.push({ media: items[index], offset: 0, x: 0, ...centre });
    for (const dir of [1, -1]) {
      let x = 0;
      let prevHalf = centre.w / 2;
      for (let step = 1; step <= WINDOW; step++) {
        const media = items[index + dir * step];
        if (!media) break;
        const box = boxOf(media);
        const half = (box.w * scales[step]) / 2;
        x += dir * (narrow ? (prevHalf + half) * OVERLAP_NARROW : prevHalf + GAP + half);
        prevHalf = half;
        slots.push({ media, offset: dir * step, x, ...box });
      }
    }
  }

  const current = items[index];

  return (
    <div
      role="region"
      aria-roledescription="carousel"
      aria-label="Gallery carousel"
      className="select-none"
    >
      <div
        ref={stageRef}
        className="relative h-[min(68vh,720px)] min-h-[300px] touch-pan-y overflow-hidden rounded-2xl border border-mauve-800/50 bg-carbon-800/60"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onWheel={onWheel}
      >
        <div ref={trackRef} className="absolute inset-0 will-change-transform">
          {slots.map(({ media, offset, x, w, h }) => {
            const distance = Math.abs(offset);
            const isCentre = offset === 0;
            const reachable = distance <= VISIBLE;
            return (
              <div
                key={media.id}
                aria-hidden={!reachable}
                className="absolute left-1/2 top-1/2 will-change-transform motion-reduce:!transition-none"
                style={{
                  width: w,
                  height: h,
                  zIndex: 10 - distance,
                  opacity: OPACITY[distance],
                  transform: `translate3d(${x - w / 2}px, ${-h / 2}px, 0) scale(${scales[distance]})`,
                  transition: `transform ${DURATION}ms ${EASE}, opacity ${DURATION}ms ease`,
                  pointerEvents: reachable ? "auto" : "none",
                }}
              >
                <Slot
                  media={media}
                  isCentre={isCentre}
                  onClick={() => {
                    if (suppressClick.current) return;
                    if (isCentre) {
                      if (media.media_type !== "video") onOpen(index);
                    } else {
                      go(index + offset);
                    }
                  }}
                />
              </div>
            );
          })}
        </div>

        {index > 0 && (
          <button
            type="button"
            aria-label="Previous item"
            onClick={() => go(index - 1)}
            className="absolute left-3 top-1/2 z-20 -translate-y-1/2 rounded-full bg-carbon-700/85 p-2 text-thistle-200 transition-colors hover:bg-mauve-700/80"
          >
            <ChevronLeft className="h-6 w-6" aria-hidden="true" />
          </button>
        )}
        {index < items.length - 1 && (
          <button
            type="button"
            aria-label="Next item"
            onClick={() => go(index + 1)}
            className="absolute right-3 top-1/2 z-20 -translate-y-1/2 rounded-full bg-carbon-700/85 p-2 text-thistle-200 transition-colors hover:bg-mauve-700/80"
          >
            <ChevronRight className="h-6 w-6" aria-hidden="true" />
          </button>
        )}
      </div>

      {current && (
        <div className="mt-3 flex items-start gap-3" aria-live="polite">
          <div className="min-w-0 flex-1 text-sm">
            <p className="text-thistle-300">
              {current.username ? `@${current.username}` : "Unknown account"}
              <span className="text-thistle-500"> · {formatDateTime(current.taken_at)}</span>
              <span className="text-thistle-600">
                {" "}
                · {index + 1} / {total}
              </span>
            </p>
            {current.caption && (
              <p className="mt-1 line-clamp-2 text-xs text-thistle-500">{current.caption}</p>
            )}
          </div>
          <button
            type="button"
            onClick={() => onOpen(index)}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-mauve-500/60 bg-carbon-700/80 px-3 py-1.5 text-sm text-thistle-200 transition-colors hover:border-rose-400/70 hover:text-thistle-100"
          >
            <Maximize2 className="h-4 w-4" aria-hidden="true" />
            Open
          </button>
        </div>
      )}
    </div>
  );
}

function Slot({
  media,
  isCentre,
  onClick,
}: {
  media: Media;
  isCentre: boolean;
  onClick: () => void;
}) {
  const label = media.caption ? media.caption.slice(0, 80) : `Post by ${media.username ?? "unknown"}`;
  if (media.media_type === "video") {
    return isCentre ? (
      <video
        src={api.mediaFileUrl(media.id)}
        controls
        playsInline
        preload="metadata"
        className="h-full w-full rounded-2xl bg-carbon-950 object-contain shadow-2xl"
      />
    ) : (
      <button
        type="button"
        onClick={onClick}
        aria-label={`Video: ${label}`}
        className="relative block h-full w-full overflow-hidden rounded-2xl bg-carbon-950"
      >
        <video
          src={api.mediaFileUrl(media.id)}
          muted
          playsInline
          preload="metadata"
          tabIndex={-1}
          className="h-full w-full object-cover"
        />
        <span className="absolute inset-0 flex items-center justify-center bg-carbon-950/30">
          <Play className="h-10 w-10 text-thistle-100 drop-shadow-lg" aria-hidden="true" />
        </span>
      </button>
    );
  }
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={isCentre ? `Open ${label}` : label}
      className={`relative block h-full w-full overflow-hidden rounded-2xl bg-carbon-700 ${
        isCentre ? "cursor-zoom-in shadow-2xl" : "cursor-pointer"
      }`}
    >
      <img
        src={api.mediaThumbUrl(media)}
        alt=""
        decoding="async"
        draggable={false}
        className="h-full w-full object-cover"
      />
      {isCentre && <FullImage key={media.id} src={api.mediaFileUrl(media.id)} />}
    </button>
  );
}

/** Full-size file over the thumbnail; fades in once decoded. */
function FullImage({ src }: { src: string }) {
  const [ready, setReady] = useState(false);
  return (
    <img
      src={src}
      alt=""
      decoding="async"
      draggable={false}
      onLoad={() => setReady(true)}
      className={`absolute inset-0 h-full w-full object-cover transition-opacity duration-300 ${
        ready ? "opacity-100" : "opacity-0"
      }`}
    />
  );
}
