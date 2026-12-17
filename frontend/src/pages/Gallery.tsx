import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence } from "framer-motion";
import { GalleryHorizontal, Loader2, Rows3, UserSearch } from "lucide-react";
import { api, errorMessage } from "../lib/api";
import type { Media, UsernameCount } from "../lib/api";
import { Page } from "../components/Layout";
import PostRows, { groupByPost } from "../components/PostRows";
import CarouselView from "../components/CarouselView";
import Lightbox from "../components/Lightbox";
import { useToast } from "../components/Toast";

type MediaTypeFilter = "" | "image" | "video";
type GalleryView = "rows" | "carousel";

const VIEW_KEY = "gramglean.galleryView";

function savedView(): GalleryView {
  try {
    return localStorage.getItem(VIEW_KEY) === "carousel" ? "carousel" : "rows";
  } catch {
    return "rows";
  }
}

const PAGE_SIZE = 60;

const TYPE_FILTERS: ReadonlyArray<{ value: MediaTypeFilter; label: string }> = [
  { value: "", label: "All" },
  { value: "image", label: "Images" },
  { value: "video", label: "Videos" },
];

export default function Gallery() {
  const [items, setItems] = useState<Media[]>([]);
  const [total, setTotal] = useState(0);
  const [usernames, setUsernames] = useState<UsernameCount[]>([]);
  const [username, setUsername] = useState("");
  const [mediaType, setMediaType] = useState<MediaTypeFilter>("");
  const [loading, setLoading] = useState(true);
  const [lightbox, setLightbox] = useState<number | null>(null);
  const [view, setView] = useState<GalleryView>(savedView);
  const [carouselIndex, setCarouselIndex] = useState(0);
  const { toast } = useToast();

  const changeView = (next: GalleryView) => {
    setView(next);
    try {
      localStorage.setItem(VIEW_KEY, next);
    } catch {
      // private mode / storage disabled: the choice just isn't remembered
    }
  };

  const groups = useMemo(() => groupByPost(items), [items]);

  // The offset for "Load more" is derived from a ref kept in sync with the
  // items state, so the callback never sees a stale item count.
  const itemsRef = useRef<Media[]>([]);
  useEffect(() => {
    itemsRef.current = items;
  }, [items]);

  const requestRef = useRef(0);
  const loadingRef = useRef(false);

  const fetchPage = useCallback(
    async (reset: boolean) => {
      if (!reset && loadingRef.current) return;
      const requestId = ++requestRef.current;
      loadingRef.current = true;
      setLoading(true);
      try {
        const offset = reset ? 0 : itemsRef.current.length;
        const page = await api.listMedia({
          username: username || undefined,
          media_type: mediaType === "" ? undefined : mediaType,
          offset,
          limit: PAGE_SIZE,
        });
        if (requestId !== requestRef.current) return; // superseded by a newer request
        setTotal(page.total);
        setItems((prev) => (reset ? page.items : [...prev, ...page.items]));
      } catch (err) {
        if (requestId === requestRef.current) toast(errorMessage(err));
      } finally {
        if (requestId === requestRef.current) {
          loadingRef.current = false;
          setLoading(false);
        }
      }
    },
    [username, mediaType, toast],
  );

  const deleteMedia = useCallback(
    async (media: Media) => {
      try {
        await api.deleteMedia(media.id);
      } catch (err) {
        toast(errorMessage(err));
        return;
      }
      const remaining = itemsRef.current.filter((m) => m.id !== media.id);
      setItems(remaining);
      setTotal((t) => Math.max(0, t - 1));
      const owner = media.username ?? "unknown";
      setUsernames((prev) =>
        prev
          .map((u) => (u.username === owner ? { ...u, count: u.count - 1 } : u))
          .filter((u) => u.count > 0),
      );
      // Stay on the same position (now the next item); close when none are left.
      setLightbox((i) =>
        i === null || remaining.length === 0 ? null : Math.min(i, remaining.length - 1),
      );
      setCarouselIndex((i) => Math.max(0, Math.min(i, remaining.length - 1)));
      toast("Deleted from disk.", "success");
    },
    [toast],
  );

  // Refetch from the start whenever a filter changes (fetchPage identity
  // changes with the filters).
  useEffect(() => {
    setLightbox(null);
    setCarouselIndex(0);
    void fetchPage(true);
  }, [fetchPage]);

  const loadMore = useCallback(() => void fetchPage(false), [fetchPage]);

  const [usernamesVersion, setUsernamesVersion] = useState(0);
  useEffect(() => {
    let stale = false;
    api
      .listUsernames()
      .then((u) => {
        if (!stale) setUsernames(u);
      })
      .catch((err: unknown) => {
        if (!stale) toast(errorMessage(err));
      });
    return () => {
      stale = true;
    };
  }, [toast, usernamesVersion]);

  const unknownCount = usernames.find((u) => u.username === "unknown")?.count ?? 0;
  const [repairing, setRepairing] = useState(false);
  const repairAccounts = async () => {
    setRepairing(true);
    try {
      const r = await api.repairAccounts();
      const parts = [];
      if (r.fixed_from_links) parts.push(`${r.fixed_from_links} named from their links`);
      if (r.job_id) parts.push(`re-checking ${r.rechecking} post(s) in job #${r.job_id}`);
      if (r.stories_unrecoverable)
        parts.push(`${r.stories_unrecoverable} expired story item(s) can't be looked up`);
      toast(parts.length ? `${parts.join("; ")}.` : "Nothing to fix.", "success");
      setUsernamesVersion((v) => v + 1);
      void fetchPage(true);
    } catch (err) {
      toast(errorMessage(err));
    } finally {
      setRepairing(false);
    }
  };

  return (
    <Page>
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold text-thistle-100">Gallery</h1>
        <span className="text-sm text-thistle-500">
          {total} {total === 1 ? "item" : "items"}
        </span>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label="Gallery view"
            className="flex overflow-hidden rounded-lg border border-mauve-500/60"
          >
            {(
              [
                { value: "rows", label: "Rows", Icon: Rows3 },
                { value: "carousel", label: "Carousel", Icon: GalleryHorizontal },
              ] as const
            ).map(({ value, label, Icon }) => (
              <button
                key={value}
                type="button"
                onClick={() => changeView(value)}
                aria-pressed={view === value}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-sm transition-colors ${
                  view === value
                    ? "bg-rose-600/50 text-thistle-100"
                    : "bg-carbon-700 text-thistle-400 hover:text-thistle-200"
                }`}
              >
                <Icon className="h-4 w-4" aria-hidden="true" />
                {label}
              </button>
            ))}
          </div>
          <label htmlFor="username-filter" className="sr-only">
            Filter by account
          </label>
          <select
            id="username-filter"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            className="rounded-lg border border-mauve-500/60 bg-carbon-700 px-3 py-1.5 text-sm text-thistle-200"
          >
            <option value="">All accounts</option>
            {usernames.map((u) => (
              <option key={u.username} value={u.username}>
                @{u.username} ({u.count})
              </option>
            ))}
          </select>
          <div
            role="group"
            aria-label="Media type"
            className="flex overflow-hidden rounded-lg border border-mauve-500/60"
          >
            {TYPE_FILTERS.map((filter) => (
              <button
                key={filter.value}
                type="button"
                onClick={() => setMediaType(filter.value)}
                aria-pressed={mediaType === filter.value}
                className={`px-3 py-1.5 text-sm transition-colors ${
                  mediaType === filter.value
                    ? "bg-rose-600/50 text-thistle-100"
                    : "bg-carbon-700 text-thistle-400 hover:text-thistle-200"
                }`}
              >
                {filter.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {unknownCount > 0 && (
        <div className="mb-5 flex flex-wrap items-center gap-3 rounded-xl border border-mauve-700/70 bg-carbon-800/70 px-4 py-2.5 text-sm">
          <span className="text-thistle-300">
            {unknownCount} {unknownCount === 1 ? "item has" : "items have"} no account name.
          </span>
          <button
            type="button"
            onClick={() => void repairAccounts()}
            disabled={repairing}
            className="ml-auto inline-flex items-center gap-1.5 rounded-lg border border-mauve-500/60 bg-carbon-700/80 px-3 py-1.5 text-thistle-200 transition-colors hover:border-rose-400/70 hover:text-thistle-100 disabled:opacity-60"
          >
            {repairing ? (
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            ) : (
              <UserSearch className="h-4 w-4" aria-hidden="true" />
            )}
            Find account names
          </button>
        </div>
      )}

      {items.length === 0 && !loading ? (
        <p className="rounded-xl border border-dashed border-mauve-700/60 px-4 py-16 text-center text-sm text-thistle-500">
          Nothing here yet — download some posts and they'll show up in your gallery.
        </p>
      ) : view === "carousel" ? (
        items.length > 0 && (
          <CarouselView
            items={items}
            index={Math.min(carouselIndex, items.length - 1)}
            total={total}
            active={lightbox === null}
            onIndexChange={setCarouselIndex}
            onOpen={setLightbox}
            onNeedMore={loadMore}
          />
        )
      ) : (
        <PostRows groups={groups} onSelect={setLightbox} />
      )}

      <div className="mt-6 flex justify-center">
        {loading ? (
          <Loader2 className="h-6 w-6 animate-spin text-thistle-500" aria-label="Loading media" />
        ) : view === "rows" && items.length < total ? (
          <button
            type="button"
            onClick={() => void fetchPage(false)}
            className="rounded-xl border border-mauve-500/60 bg-carbon-700/70 px-6 py-2.5 text-sm font-medium text-thistle-200 transition-colors hover:border-rose-500/60 hover:text-thistle-100"
          >
            Load more ({total - items.length} remaining)
          </button>
        ) : null}
      </div>

      <AnimatePresence>
        {lightbox !== null && lightbox < items.length && (
          <Lightbox
            items={items}
            index={lightbox}
            onClose={() => setLightbox(null)}
            onNavigate={(i) => {
              setLightbox(i);
              if (view === "carousel") setCarouselIndex(i);
            }}
            onDelete={deleteMedia}
          />
        )}
      </AnimatePresence>
    </Page>
  );
}
