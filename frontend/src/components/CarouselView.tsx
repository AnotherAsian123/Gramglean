import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, WheelEvent as ReactWheelEvent } from "react";
import { ChevronLeft, ChevronRight, Maximize2, Play } from "lucide-react";
import { api } from "../lib/api";
import type { Media } from "../lib/api";
import { formatDateTime } from "../lib/format";
import { isSettled, stepSpring } from "../lib/spring";
import type { SpringConfig, SpringState } from "../lib/spring";
import { aspectOf } from "./PostRows";

/*
 * Physics carousel.
 *
 * One continuous value — `pos`, the item index under the centre, e.g. 4.37
 * mid-swipe — drives every slide: offset, size, tilt, depth and fade are all
 * interpolated from each slide's distance to `pos`, so nothing snaps between
 * states. Drags and trackpad swipes move `pos` 1:1; on release (or on a
 * button / key press) a damped spring carries it to the next whole index,
 * starting from the gesture's own velocity and retargetable mid-flight.
 *
 * Cheap by construction: one requestAnimationFrame loop that runs only while
 * something moves, writing transform/opacity to at most 7 elements (no React
 * re-render per frame, no layout). Only the centre loads its full-size file,
 * and only once motion has settled, so scrubbing touches thumbnails only.
 */

const VISIBLE = 2; // neighbours shown each side
const WINDOW = VISIBLE + 1; // plus one staged (invisible) each side
const SCALE = [1, 0.4, 0.25, 0.2];
const SCALE_NARROW = [1, 0.6, 0.4, 0.3]; // phones: sides overlap behind the centre
const OPACITY = [1, 1, 1, 0]; // whole slide: opaque, so overlaps don't show through
const DIM = [1, 0.82, 0.5, 0.5]; // its picture, over the slide's stage-coloured backing
const TILT = [0, 14, 22, 26]; // degrees of rotateY, facing the centre
const DEPTH = [0, -60, -120, -170]; // px translateZ
const GAP = 18; // px between items on wide screens
// px each slide keeps clear of the stage's edge, by distance: slides that
// would run past it tuck behind the one in front. Leaves room for the arrows,
// and for the outer neighbour to show from behind the inner one.
const INSET = [0, 96, 56, 56];
const INSET_NARROW = [0, 20, 6, 6];
const PERSPECTIVE = 1600;
const OVERLAP_NARROW = 0.45;
// Apple-style tuning: ~0.6 s perceptual duration, bounce 0.18 (≈1% overshoot,
// a soft landing rather than a wobble). Slower
// reads as sluggish, faster as a jerk; the small bounce makes it feel alive.
const SPRING: SpringConfig = { duration: 0.6, bounce: 0.18 };
const FLICK = 0.16; // seconds of release velocity projected into the stop
const RUBBER = 0.55; // resistance past the first/last item
const MAX_FLING = 3; // items one flick may travel

const interp = (table: number[], d: number) => {
  const a = Math.min(Math.abs(d), table.length - 1);
  const i = Math.floor(a);
  return i >= table.length - 1 ? table[i] : table[i] + (table[i + 1] - table[i]) * (a - i);
};
const rubber = (over: number) => (1 - 1 / (over * RUBBER + 1)) / RUBBER;
const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

interface CarouselViewProps {
  items: Media[];
  index: number;
  total: number;
  /** Keyboard drives the carousel only while this is true. */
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
  const last = items.length - 1;
  const stageRef = useRef<HTMLDivElement>(null);
  const [stage, setStage] = useState({ w: 0, h: 0 });
  const [centre, setCentre] = useState(() => clamp(index, 0, Math.max(0, last)));
  const [settled, setSettled] = useState(true);

  // ---- motion state (refs: written every frame, never re-render) -------------
  const spring = useRef<SpringState>({ x: centre, v: 0 });
  const target = useRef(centre);
  const frame = useRef(0);
  const lastTime = useRef(0);
  const centreRef = useRef(centre);
  const settledRef = useRef(true);
  const reported = useRef(centre);
  const slotEls = useRef(new Map<number, HTMLDivElement>());
  const reduceMotion = useRef(
    typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches,
  );

  useLayoutEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => {
      setStage({ w: entry.contentRect.width, h: entry.contentRect.height });
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // ---- geometry -------------------------------------------------------------------
  const narrow = stage.w < 768;
  const scales = narrow ? SCALE_NARROW : SCALE;
  const capH = stage.h * 0.9;
  const capW = stage.w * (narrow ? 0.9 : 0.6);
  // Every item gets the same area (that of a 4:5 portrait this wide), so
  // landscapes don't end up looking smaller than portraits.
  const portraitW = stage.w * (narrow ? 0.72 : 0.425);
  const area = portraitW ** 2 / 0.8;
  const boxOf = (media: Media) => {
    const aspect = aspectOf(media);
    const w = Math.min(Math.sqrt(area * aspect), capW, capH * aspect);
    return { w, h: w / aspect };
  };

  const first = Math.max(0, centre - WINDOW);
  const windowItems = items.slice(first, centre + WINDOW + 1).map((media, k) => ({
    media,
    index: first + k,
    ...boxOf(media),
  }));

  // Everything the frame loop needs, refreshed on every React render.
  const view = useRef({ windowItems, scales, narrow, last, stageW: stage.w });
  view.current = { windowItems, scales, narrow, last, stageW: stage.w };

  /** Position every mounted slide for the current `pos`. */
  const paint = useCallback(() => {
    const { windowItems: win, scales: sc, narrow: nar, last: lastIndex, stageW } = view.current;
    const inset = nar ? INSET_NARROW : INSET;
    const pos = spring.current.x;
    if (win.length) {
      // Lay the window out left-to-right at its *current* sizes, then shift
      // so the point at `pos` sits in the middle: continuous for any `pos`.
      const shown = win.map((it) => it.w * interp(sc, it.index - pos));
      const centres = [0];
      for (let k = 1; k < win.length; k++) {
        const half = (shown[k - 1] + shown[k]) / 2;
        centres.push(centres[k - 1] + (nar ? half * OVERLAP_NARROW : half + GAP));
      }
      let focus: number;
      if (win.length === 1) {
        focus = (pos - win[0].index) * win[0].w;
      } else {
        const k0 = clamp(Math.floor(pos) - win[0].index, 0, win.length - 2);
        focus = centres[k0] + (centres[k0 + 1] - centres[k0]) * (pos - win[k0].index);
      }
      win.forEach((it, k) => {
        const el = slotEls.current.get(it.media.id);
        if (!el) return;
        const d = it.index - pos;
        const s = interp(sc, d);
        const tilt = -Math.sign(d) * interp(TILT, d);
        const z = interp(DEPTH, d);
        const zoom = PERSPECTIVE / (PERSPECTIVE - z); // how much depth shrinks it on screen
        const room = Math.max(0, (stageW / 2 - interp(inset, d)) / zoom - shown[k] / 2);
        const x = clamp(centres[k] - focus, -room, room);
        el.style.transform =
          `translate3d(${x - it.w / 2}px, ${-it.h / 2}px, ${z}px) ` +
          `rotateY(${tilt}deg) scale(${s})`;
        el.style.opacity = String(interp(OPACITY, d));
        (el.firstElementChild as HTMLElement).style.opacity = String(interp(DIM, d));
        el.style.zIndex = String(100 - Math.round(Math.abs(d) * 10));
        el.style.pointerEvents = Math.abs(d) <= VISIBLE + 0.5 ? "auto" : "none";
      });
    }
    const c = clamp(Math.round(pos), 0, Math.max(0, lastIndex));
    if (c !== centreRef.current) {
      centreRef.current = c;
      setCentre(c);
    }
  }, []);

  const markSettled = (value: boolean) => {
    if (settledRef.current !== value) {
      settledRef.current = value;
      setSettled(value);
    }
  };

  const tick = useCallback(
    (now: number) => {
      const dt = (now - lastTime.current) / 1000;
      lastTime.current = now;
      spring.current = stepSpring(spring.current, target.current, dt, SPRING);
      if (isSettled(spring.current, target.current)) {
        spring.current = { x: target.current, v: 0 };
        paint();
        frame.current = 0;
        markSettled(true);
        return;
      }
      paint();
      frame.current = requestAnimationFrame(tick);
    },
    [paint],
  );

  const stopLoop = () => {
    if (frame.current) cancelAnimationFrame(frame.current);
    frame.current = 0;
  };

  const animate = useCallback(() => {
    markSettled(false);
    if (reduceMotion.current) {
      spring.current = { x: target.current, v: 0 };
      paint();
      markSettled(true);
      return;
    }
    if (!frame.current) {
      lastTime.current = performance.now();
      frame.current = requestAnimationFrame(tick);
    }
  }, [paint, tick]);

  const goTo = useCallback(
    (next: number) => {
      target.current = clamp(Math.round(next), 0, Math.max(0, view.current.last));
      animate();
    },
    [animate],
  );

  useEffect(() => stopLoop, []);
  // New slides (and resizes) are positioned before the browser paints.
  useLayoutEffect(() => paint(), [paint, centre, stage.w, stage.h, items]);

  // Report the centred item; follow external changes (the viewer, a delete).
  useEffect(() => {
    if (centre !== reported.current) {
      reported.current = centre;
      onIndexChange(centre);
    }
  }, [centre, onIndexChange]);
  useEffect(() => {
    if (index === reported.current || index === target.current) return;
    reported.current = index;
    if (Math.abs(index - spring.current.x) > WINDOW * 2) {
      // Far jump: no point animating through dozens of items.
      stopLoop();
      target.current = clamp(index, 0, Math.max(0, last));
      spring.current = { x: target.current, v: 0 };
      paint();
      markSettled(true);
    } else {
      goTo(index);
    }
  }, [index, last, goTo, paint]);
  useEffect(() => {
    if (target.current > last && last >= 0) goTo(last);
  }, [last, goTo]);

  useEffect(() => {
    if (items.length < total && centre >= items.length - 1 - WINDOW) onNeedMore();
  }, [centre, items.length, total, onNeedMore]);

  // ---- keyboard ---------------------------------------------------------------------
  useEffect(() => {
    if (!active) return;
    const onKey = (event: KeyboardEvent) => {
      const el = event.target as HTMLElement | null;
      if (el && (/^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) || el.isContentEditable)) return;
      const moves: Record<string, () => number> = {
        ArrowRight: () => target.current + 1,
        ArrowLeft: () => target.current - 1,
        Home: () => 0,
        End: () => view.current.last,
      };
      const move = moves[event.key];
      if (!move) return;
      event.preventDefault();
      goTo(move()); // from the current *target*: repeated presses glide on
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active, goTo]);

  // ---- gestures: drag / swipe and trackpad, both 1:1 with velocity handoff ----
  /** px of movement that equals one item, at rest. */
  const stepPx = () => {
    const { windowItems: win, scales: sc, narrow: nar } = view.current;
    const here = win.find((it) => it.index === centreRef.current) ?? win[0];
    const width = here ? here.w : 300;
    const half = (width * (1 + sc[1])) / 2;
    return Math.max(80, nar ? half * OVERLAP_NARROW : half + GAP);
  };
  /** Rubber-band a raw position past either end. */
  const bounded = (raw: number) => {
    const end = view.current.last;
    if (raw < 0) return -rubber(-raw);
    if (raw > end) return end + rubber(raw - end);
    return raw;
  };
  const velocityOf = (samples: { t: number; x: number }[], now: number) => {
    const recent = samples.filter((s) => now - s.t <= 100);
    if (recent.length < 2 || now - recent[recent.length - 1].t > 60) return 0;
    const a = recent[0];
    const b = recent[recent.length - 1];
    return b.t > a.t ? ((b.x - a.x) / (b.t - a.t)) * 1000 : 0;
  };
  const release = (velocity: number, origin: number, projection: number) => {
    const pos = spring.current.x;
    const stop = clamp(
      Math.round(pos + velocity * projection),
      Math.round(origin) - MAX_FLING,
      Math.round(origin) + MAX_FLING,
    );
    spring.current = { x: pos, v: velocity }; // the gesture's speed carries on
    goTo(stop);
  };

  const drag = useRef<{
    id: number;
    x0: number;
    y0: number;
    raw0: number;
    step: number;
    moving: boolean;
    wasAnimating: boolean;
    samples: { t: number; x: number }[];
  } | null>(null);
  const suppressClick = useRef(false);

  const onPointerDown = (event: ReactPointerEvent) => {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    const wasAnimating = frame.current !== 0;
    stopLoop(); // catch it mid-flight
    drag.current = {
      id: event.pointerId,
      x0: event.clientX,
      y0: event.clientY,
      raw0: spring.current.x,
      step: stepPx(),
      moving: false,
      wasAnimating,
      samples: [],
    };
  };

  const onPointerMove = (event: ReactPointerEvent) => {
    const d = drag.current;
    if (!d || d.id !== event.pointerId) return;
    const native = event.nativeEvent;
    const points = native.getCoalescedEvents?.() ?? [];
    for (const p of points.length ? points : [native]) {
      const dx = p.clientX - d.x0;
      if (!d.moving) {
        // Mostly-vertical movement belongs to the page (touch-action: pan-y).
        if (Math.abs(dx) < 8 || Math.abs(dx) < Math.abs(p.clientY - d.y0)) continue;
        d.moving = true;
        stageRef.current?.setPointerCapture(event.pointerId);
        markSettled(false);
      }
      const x = bounded(d.raw0 - dx / d.step);
      d.samples.push({ t: p.timeStamp, x });
    }
    if (d.moving && d.samples.length) {
      spring.current = { x: d.samples[d.samples.length - 1].x, v: 0 };
      if (d.samples.length > 24) d.samples.splice(0, d.samples.length - 24);
      paint();
    }
  };

  const onPointerEnd = (event: ReactPointerEvent) => {
    const d = drag.current;
    if (!d || d.id !== event.pointerId) return;
    drag.current = null;
    if (!d.moving) {
      if (d.wasAnimating) animate(); // a tap mid-glide doesn't freeze it
      return;
    }
    suppressClick.current = true;
    requestAnimationFrame(() => {
      suppressClick.current = false;
    });
    release(velocityOf(d.samples, event.timeStamp), d.raw0, FLICK);
  };

  // Trackpads: horizontal two-finger swipes scrub 1:1 (the OS supplies its
  // own inertia), then settle on the nearest item once the events stop.
  const wheel = useRef<{ raw: number; origin: number; samples: { t: number; x: number }[]; timer: number } | null>(null);
  const onWheel = (event: ReactWheelEvent) => {
    if (Math.abs(event.deltaX) <= Math.abs(event.deltaY)) return;
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? stage.w : 1;
    stopLoop();
    markSettled(false);
    let w = wheel.current;
    if (!w) {
      w = { raw: spring.current.x, origin: spring.current.x, samples: [], timer: 0 };
      wheel.current = w;
    }
    w.raw += (event.deltaX * unit) / stepPx();
    spring.current = { x: bounded(w.raw), v: 0 };
    w.samples.push({ t: event.timeStamp, x: spring.current.x });
    if (w.samples.length > 24) w.samples.splice(0, w.samples.length - 24);
    paint();
    window.clearTimeout(w.timer);
    w.timer = window.setTimeout(() => {
      const done = wheel.current;
      wheel.current = null;
      if (!done) return;
      const lastT = done.samples[done.samples.length - 1]?.t ?? 0;
      release(velocityOf(done.samples, lastT), done.origin, FLICK * 0.5);
    }, 90);
  };

  // ---- full-size images, only once settled ---------------------------------
  // The neighbours' full-size files are decoded ahead (dropped references
  // let the browser free the bitmaps), so the next one is sharp on arrival.
  const preloaded = useRef(new Map<number, HTMLImageElement>());
  useEffect(() => {
    if (!settled) return;
    const keep = new Map<number, HTMLImageElement>();
    for (const step of [1, -1]) {
      const media = items[centre + step];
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
  }, [settled, centre, items]);

  const current = items[centre];

  return (
    <div role="region" aria-roledescription="carousel" aria-label="Gallery carousel" className="select-none">
      <div
        ref={stageRef}
        className="relative isolate h-[min(68vh,720px)] min-h-[300px] touch-pan-y overflow-hidden overscroll-x-contain rounded-2xl border border-mauve-800/50 bg-carbon-800/60"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerEnd}
        onPointerCancel={onPointerEnd}
        onWheel={onWheel}
      >
        <div className="absolute inset-0" style={{ perspective: PERSPECTIVE }}>
          {stage.w > 0 &&
            windowItems.map(({ media, index: i, w, h }) => (
              <div
                key={media.id}
                ref={(el) => {
                  if (el) slotEls.current.set(media.id, el);
                  else slotEls.current.delete(media.id);
                }}
                aria-hidden={Math.abs(i - centre) > VISIBLE}
                className="absolute left-1/2 top-1/2 rounded-2xl bg-carbon-800 will-change-transform"
                style={{ width: w, height: h }}
              >
                <div className="h-full w-full">
                  <Slot
                    media={media}
                    isCentre={i === centre}
                    sharp={settled && i === centre}
                    onClick={() => {
                      if (suppressClick.current) return;
                      if (i === centre) {
                        if (media.media_type !== "video") onOpen(i);
                      } else {
                        goTo(i);
                      }
                    }}
                  />
                </div>
              </div>
            ))}
        </div>

        {centre > 0 && (
          <button
            type="button"
            aria-label="Previous item"
            onClick={() => goTo(target.current - 1)}
            className="absolute left-3 top-1/2 z-[200] -translate-y-1/2 rounded-full bg-carbon-700/85 p-2 text-thistle-200 shadow-lg transition-colors hover:bg-mauve-700/80"
          >
            <ChevronLeft className="h-6 w-6" aria-hidden="true" />
          </button>
        )}
        {centre < last && (
          <button
            type="button"
            aria-label="Next item"
            onClick={() => goTo(target.current + 1)}
            className="absolute right-3 top-1/2 z-[200] -translate-y-1/2 rounded-full bg-carbon-700/85 p-2 text-thistle-200 shadow-lg transition-colors hover:bg-mauve-700/80"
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
                · {centre + 1} / {total}
              </span>
            </p>
            {current.caption && (
              <p className="mt-1 line-clamp-2 text-xs text-thistle-500">{current.caption}</p>
            )}
          </div>
          <button
            type="button"
            onClick={() => onOpen(centre)}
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
  sharp,
  onClick,
}: {
  media: Media;
  isCentre: boolean;
  /** Centre and settled: load the full-size file. */
  sharp: boolean;
  onClick: () => void;
}) {
  const label = media.caption ? media.caption.slice(0, 80) : `Post by ${media.username ?? "unknown"}`;
  if (media.media_type === "video") {
    return sharp ? (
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
          className="pointer-events-none h-full w-full object-cover"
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
      {sharp && <FullImage key={media.id} src={api.mediaFileUrl(media.id)} />}
    </button>
  );
}

/** Full-size file over the thumbnail: decoded off-screen first, then faded in,
 * so the swap never stalls a frame. */
function FullImage({ src }: { src: string }) {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    let live = true;
    const img = new Image();
    img.decoding = "async";
    img.src = src;
    img
      .decode()
      .catch(() => undefined)
      .then(() => {
        if (live) setReady(true);
      });
    return () => {
      live = false;
    };
  }, [src]);
  if (!ready) return null;
  return (
    <img
      src={src}
      alt=""
      draggable={false}
      className="gg-fade-in absolute inset-0 h-full w-full object-cover"
    />
  );
}
