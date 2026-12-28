import { memo } from "react";
import type { CSSProperties } from "react";
import { Play } from "lucide-react";
import { api } from "../lib/api";
import type { Media } from "../lib/api";
import { formatDateTime } from "../lib/format";

export interface PostGroup {
  shortcode: string;
  /** Index of the group's first item in the flat gallery list. */
  start: number;
  items: Media[];
}

/** Consecutive items of the same post (the API keeps a carousel together). */
export function groupByPost(items: Media[]): PostGroup[] {
  const groups: PostGroup[] = [];
  items.forEach((media, index) => {
    const last = groups[groups.length - 1];
    if (last && last.shortcode === media.shortcode) last.items.push(media);
    else groups.push({ shortcode: media.shortcode, start: index, items: [media] });
  });
  return groups;
}

/** Width/height, clamped to Instagram's range; 4:5 when unknown. */
export function aspectOf(media: Media): number {
  if (!media.width || !media.height) return 0.8;
  return Math.min(1.91, Math.max(0.5625, media.width / media.height));
}

interface PostRowsProps {
  groups: PostGroup[];
  onSelect: (index: number) => void;
}

export default function PostRows({ groups, onSelect }: PostRowsProps) {
  return (
    <div className="flex flex-col gap-7">
      {groups.map((group) => (
        <PostRow key={group.shortcode} group={group} onSelect={onSelect} />
      ))}
    </div>
  );
}

const PostRow = memo(function PostRow({
  group,
  onSelect,
}: {
  group: PostGroup;
  onSelect: (index: number) => void;
}) {
  const first = group.items[0];
  const count = group.items.length;
  return (
    // content-visibility lets the browser skip laying out and painting rows
    // that are far off screen; the intrinsic size keeps the scrollbar stable.
    <section
      aria-label={`Post by ${first.username ?? "unknown"}`}
      className="[contain-intrinsic-size:auto_16rem] [content-visibility:auto]"
    >
      <header className="mb-2 flex flex-wrap items-baseline gap-x-2 text-sm">
        <span className="font-medium text-thistle-200">
          {first.username ? `@${first.username}` : "Unknown account"}
        </span>
        <span className="text-thistle-500">{formatDateTime(first.taken_at)}</span>
        {count > 1 && <span className="text-thistle-600">· {count} items</span>}
      </header>
      {first.caption && (
        <p className="mb-2 line-clamp-1 max-w-3xl text-xs text-thistle-500">{first.caption}</p>
      )}
      <div className="flex snap-x snap-proximity gap-2 overflow-x-auto pb-2 [scrollbar-width:thin]">
        {group.items.map((media, offset) => (
          <MediaTile
            key={media.id}
            media={media}
            onClick={() => onSelect(group.start + offset)}
            style={{ aspectRatio: aspectOf(media) }}
            className="h-44 shrink-0 snap-start sm:h-56"
          />
        ))}
      </div>
    </section>
  );
});

interface MediaTileProps {
  media: Media;
  onClick: () => void;
  /** Sizing only; the look is the same everywhere. */
  className: string;
  style?: CSSProperties;
}

export function MediaTile({ media, onClick, className, style }: MediaTileProps) {
  const label = media.caption
    ? media.caption.slice(0, 80)
    : `Post by ${media.username ?? "unknown"}`;
  return (
    <button
      type="button"
      onClick={onClick}
      style={style}
      className={`group relative overflow-hidden rounded-xl border border-mauve-800/70 bg-carbon-700 transition-colors hover:border-rose-500/60 ${className}`}
    >
      {media.media_type === "video" ? (
        <>
          <video
            src={api.mediaFileUrl(media.id)}
            muted
            playsInline
            preload="metadata"
            tabIndex={-1}
            aria-hidden="true"
            className="h-full w-full object-cover"
          />
          <span className="absolute inset-0 flex items-center justify-center bg-carbon-950/25 transition-colors group-hover:bg-carbon-950/10">
            <Play className="h-8 w-8 text-thistle-100 drop-shadow-lg" aria-hidden="true" />
          </span>
          <span className="sr-only">{`Video: ${label}`}</span>
        </>
      ) : (
        <img
          src={api.mediaThumbUrl(media)}
          alt={label}
          loading="lazy"
          decoding="async"
          draggable={false}
          className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.03]"
        />
      )}
    </button>
  );
}
