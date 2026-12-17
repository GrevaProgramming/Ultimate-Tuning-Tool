import { useEffect, useState } from "react";

const STORAGE_KEY = "utt_visual_guide_enabled";
const EVENT_NAME = "utt-visual-guide-changed";

export function readVisualGuideEnabled(): boolean {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw === "false" || raw === "0") return false;
    return true;
  } catch {
    return true;
  }
}

export function writeVisualGuideEnabled(enabled: boolean): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, enabled ? "true" : "false");
  } catch {
    // ignore storage quota / privacy mode errors
  }
  window.dispatchEvent(new CustomEvent<boolean>(EVENT_NAME, { detail: enabled }));
}

export function useVisualGuide(): [boolean, (next: boolean) => void] {
  const [enabled, setEnabled] = useState<boolean>(() => readVisualGuideEnabled());

  useEffect(() => {
    const onChanged = (e: Event) => {
      const detail = (e as CustomEvent<boolean>).detail;
      if (typeof detail === "boolean") {
        setEnabled(detail);
      } else {
        setEnabled(readVisualGuideEnabled());
      }
    };
    const onStorage = (e: StorageEvent) => {
      if (e.key === STORAGE_KEY) {
        setEnabled(readVisualGuideEnabled());
      }
    };
    window.addEventListener(EVENT_NAME, onChanged);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(EVENT_NAME, onChanged);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  const update = (next: boolean) => {
    setEnabled(next);
    writeVisualGuideEnabled(next);
  };

  return [enabled, update];
}
