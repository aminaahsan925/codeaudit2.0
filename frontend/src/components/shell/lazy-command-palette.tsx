"use client";

import dynamic from "next/dynamic";
import { useEffect, useState } from "react";

import { useShell } from "./shell-context";

const loadPalette = () => import("./command-palette");

// The palette's code is not part of the page bundle. It is fetched once the
// browser is idle after load, so the first Ctrl/Cmd+K, "/" or search click
// opens it at once, and it only mounts the first time it is opened.
const CommandPalette = dynamic(() => loadPalette().then((mod) => mod.CommandPalette), {
  ssr: false,
});

/** Fetches the palette's code when the main thread is idle (or soon, where idle callbacks are missing). */
function usePreloadPalette() {
  useEffect(() => {
    const preload = () => {
      // A failed preload is harmless: opening the palette loads it again.
      loadPalette().catch(() => {});
    };
    if (typeof window.requestIdleCallback === "function") {
      const handle = window.requestIdleCallback(preload, { timeout: 3_000 });
      return () => window.cancelIdleCallback(handle);
    }
    const handle = window.setTimeout(preload, 1_500);
    return () => window.clearTimeout(handle);
  }, []);
}

export function LazyCommandPalette() {
  const { paletteOpen } = useShell();
  const [opened, setOpened] = useState(false);
  usePreloadPalette();
  if (paletteOpen && !opened) setOpened(true);
  return opened ? <CommandPalette /> : null;
}
