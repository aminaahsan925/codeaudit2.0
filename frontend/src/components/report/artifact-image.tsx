"use client";

import { ImageOff } from "lucide-react";
import { useState } from "react";

import { cn } from "@/lib/utils";

export const SCREENSHOT_MISSING = "This screenshot is no longer available.";

/**
 * A run screenshot that degrades to a calm placeholder when it cannot load
 * (deleted from storage, expired share link, network error) instead of a
 * broken-image icon. With `linkToFull`, a loaded image opens full size in a
 * new tab; the placeholder is never a link.
 *
 * A plain img on purpose: the screenshot is served by the API through the
 * same-origin /api proxy with the viewer's cookie or share token, and
 * next/image would fetch it server-side without either.
 */
export function ArtifactImage({
  src,
  alt,
  linkToFull = false,
  className,
  placeholderClassName,
}: {
  src: string;
  alt: string;
  linkToFull?: boolean;
  className?: string;
  placeholderClassName?: string;
}) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);

  if (failedSrc === src) {
    return (
      <div
        role="img"
        aria-label={SCREENSHOT_MISSING}
        className={cn(
          "flex flex-col items-center justify-center gap-1.5 bg-sunken px-3 py-6 text-center text-xs text-muted-foreground",
          placeholderClassName,
        )}
      >
        <ImageOff aria-hidden="true" className="size-4" />
        <span aria-hidden="true">{SCREENSHOT_MISSING}</span>
      </div>
    );
  }

  const image = (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={src}
      alt={alt}
      loading="lazy"
      onError={() => setFailedSrc(src)}
      className={className}
    />
  );

  if (!linkToFull) return image;
  return (
    <a href={src} target="_blank" rel="noreferrer" className="block size-full">
      {image}
      <span className="sr-only"> (opens full size in a new tab)</span>
    </a>
  );
}
