import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/** Where to go after a login: a path inside this app ("/backends"), never another origin. `state.from` reaches
 * navigate(), so "//host", "/\host" (browsers read a backslash as "/"), "https://host", whitespace and control
 * characters (URL parsing strips tabs: "/<TAB>/host" becomes "//host") fall back to `fallback`. */
export function safeRedirectPath(from: unknown, fallback = "/"): string {
  if (typeof from !== "string" || !from.startsWith("/") || from.startsWith("//")) return fallback;
  return /[\\\s\u0000-\u001f\u007f]/.test(from) ? fallback : from;
}

/** True when this page is shown inside another page's frame (an iframe card on a dashboard). The parent is only
 * compared, never read, so a cross-origin parent stays opaque. */
export function isFramed(win: Window = window): boolean {
  return win.self !== win.top;
}

export function formatMs(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  if (value >= 1000) return `${(value / 1000).toFixed(digits ? digits : 2)} s`;
  return `${value.toFixed(digits)} ms`;
}

export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(value);
}

/** Short form for jumbo stat tiles ("1.2M", "48.3K"); the full number belongs in a tooltip. */
export function formatCompact(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(value);
}

/** Token counts are always shown as clean, non-negative integers: no "~" or sign prefix (reads as a minus). */
export function formatTokens(value: number | null | undefined): string {
  const count = Number.isFinite(value) ? Math.max(0, Math.round(value as number)) : 0;
  return new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 }).format(count);
}

/** Memory sizes in binary units with one decimal: "6.0 GB", "512.0 MB" (the gateway's memory meter). */
export function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value) || value < 0) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${unit === 0 ? size : size.toFixed(1)} ${units[unit]}`;
}

/** Colours of a usage meter (text and bar fill): emerald below 70 %, amber from 70 %, red from 90 %. */
export function usageTone(percent: number | null | undefined): { text: string; bar: string } {
  if (percent === null || percent === undefined || !Number.isFinite(percent)) return { text: "text-muted-foreground", bar: "bg-muted" };
  if (percent >= 90) return { text: "text-red-600 dark:text-red-400", bar: "bg-red-500" };
  if (percent >= 70) return { text: "text-amber-600 dark:text-amber-400", bar: "bg-amber-500" };
  return { text: "text-emerald-600 dark:text-emerald-400", bar: "bg-emerald-500" };
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "never";
  const diff = Date.now() - new Date(iso).getTime();
  const s = Math.max(0, Math.round(diff / 1000));
  if (s < 5) return "just now";
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h}h ago`;
  return `${Math.round(h / 24)}d ago`;
}

export function formatDateTime(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleString(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    try {
      const el = document.createElement("textarea");
      el.value = text;
      el.setAttribute("readonly", "");
      el.style.position = "absolute";
      el.style.left = "-9999px";
      document.body.appendChild(el);
      el.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(el);
      return ok;
    } catch {
      return false;
    }
  }
}
