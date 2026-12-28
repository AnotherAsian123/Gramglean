import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "./api";
import type { Media } from "./api";
import { useToast } from "../components/Toast";

const REFRESH_MS = 1500;

/**
 * The files a job has downloaded (null until loaded), refetched as its
 * `downloaded` count grows. A running job reports every single file, so
 * refetches are spaced REFRESH_MS apart instead of one per file.
 */
export function useJobMedia(jobId: number | null, downloaded: number | undefined) {
  const [media, setMedia] = useState<Media[] | null>(null);
  const { toast } = useToast();
  const refresh = useRef(() => {});

  useEffect(() => {
    if (jobId === null) return;
    let stale = false;
    let timer: number | undefined;
    let delay = 0; // the first load is immediate
    setMedia(null);
    refresh.current = () => {
      if (timer !== undefined) return; // already due, and will include this file
      timer = window.setTimeout(() => {
        timer = undefined;
        delay = REFRESH_MS;
        api
          .getJobMedia(jobId)
          .then((items) => {
            if (!stale) setMedia(items);
          })
          .catch((err: unknown) => {
            if (stale) return;
            setMedia((prev) => prev ?? []);
            toast(errorMessage(err));
          });
      }, delay);
    };
    return () => {
      stale = true;
      window.clearTimeout(timer);
    };
  }, [jobId, toast]);

  useEffect(() => {
    if (downloaded !== undefined) refresh.current();
  }, [jobId, downloaded]);

  return [media, setMedia] as const;
}
