import { useState } from "react";
import { AnimatePresence } from "framer-motion";
import { Loader2 } from "lucide-react";
import { api, errorMessage } from "../lib/api";
import type { Media } from "../lib/api";
import Lightbox from "./Lightbox";
import { MediaTile } from "./PostRows";
import { useToast } from "./Toast";

const PAGE_SIZE = 60;

interface JobGalleryProps {
  /** null while loading. */
  items: Media[] | null;
  /** The job is still queued or running. */
  active: boolean;
  onDeleted: (id: number) => void;
}

/** A job's downloads as a compact grid; a tile opens the full-size viewer. */
export default function JobGallery({ items, active, onDeleted }: JobGalleryProps) {
  // The open item is tracked by id, not position: a running job can add new
  // items ahead of it, which must not swap the picture being looked at.
  const [openId, setOpenId] = useState<number | null>(null);
  const [shown, setShown] = useState(PAGE_SIZE);
  const { toast } = useToast();

  if (items === null) {
    return (
      <div className="flex justify-center py-10">
        <Loader2 className="h-6 w-6 animate-spin text-thistle-500" aria-label="Loading downloads" />
      </div>
    );
  }

  const openIndex = items.findIndex((m) => m.id === openId);

  const deleteMedia = async (media: Media) => {
    try {
      await api.deleteMedia(media.id);
    } catch (err) {
      toast(errorMessage(err));
      return;
    }
    // Move on to the next item (or the previous one at the end).
    const next = items[openIndex + 1] ?? items[openIndex - 1];
    setOpenId(next?.id ?? null);
    onDeleted(media.id);
    toast("Deleted from disk.", "success");
  };

  return (
    <>
      {items.length === 0 ? (
        <p className="rounded-xl border border-dashed border-mauve-700/60 px-4 py-10 text-center text-sm text-thistle-500">
          {active
            ? "Downloads will appear here as they finish."
            : "No downloads to show. Anything this job skipped was already in your gallery."}
        </p>
      ) : (
        <div className="grid grid-cols-3 gap-2 sm:grid-cols-4 md:grid-cols-6">
          {items.slice(0, shown).map((media) => (
            <MediaTile
              key={media.id}
              media={media}
              onClick={() => setOpenId(media.id)}
              className="aspect-square"
            />
          ))}
        </div>
      )}

      {items.length > shown && (
        <div className="mt-6 flex justify-center">
          <button
            type="button"
            onClick={() => setShown((n) => n + PAGE_SIZE)}
            className="rounded-xl border border-mauve-500/60 bg-carbon-700/70 px-6 py-2.5 text-sm font-medium text-thistle-200 transition-colors hover:border-rose-500/60 hover:text-thistle-100"
          >
            Show more ({items.length - shown} remaining)
          </button>
        </div>
      )}

      <AnimatePresence>
        {openIndex !== -1 && (
          <Lightbox
            items={items}
            index={openIndex}
            onClose={() => setOpenId(null)}
            onNavigate={(i) => setOpenId(items[i].id)}
            onDelete={deleteMedia}
          />
        )}
      </AnimatePresence>
    </>
  );
}
