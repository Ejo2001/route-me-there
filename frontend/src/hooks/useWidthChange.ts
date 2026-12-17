import { useEffect, useRef, type RefObject } from "react";

/**
 * Calls `onChange` once an element's width (in whole pixels) has changed and then held still for `delay` ms: the
 * window, the zoom, a panel beside it collapsing. Its first size, height-only changes and sub-pixel jitter are ignored.
 */
export function useWidthChange(ref: RefObject<HTMLElement>, onChange: (width: number) => void, delay = 120): void {
  const callback = useRef(onChange);
  callback.current = onChange;
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    let last: number | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const observer = new ResizeObserver((entries) => {
      const width = Math.round(entries[entries.length - 1].contentRect.width);
      if (last === null || width === last) {
        last = width;
        return;
      }
      last = width;
      clearTimeout(timer);
      timer = setTimeout(() => callback.current(width), delay);
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
      clearTimeout(timer);
    };
  }, [ref, delay]);
}
