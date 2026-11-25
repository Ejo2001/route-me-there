import { motion } from "framer-motion";
import { Moon } from "lucide-react";
import { displayState, type BackendStatus, type DisplayState } from "@/lib/api";
import { cn } from "@/lib/utils";

const STYLES: Record<DisplayState, { dot: string; text: string; label: string; ring?: string }> = {
  online: { dot: "bg-emerald-400", text: "text-emerald-500 dark:text-emerald-400", label: "Online" },
  degraded: { dot: "bg-yellow-400", text: "text-yellow-600 dark:text-yellow-400", label: "Degraded" },
  waking: { dot: "bg-amber-400", text: "text-amber-500 dark:text-amber-400", label: "Waking…" },
  sleeping: { dot: "bg-indigo-400", text: "text-indigo-500 dark:text-indigo-300", label: "Sleeping (WoL Ready)" },
  offline: { dot: "bg-red-500/80", text: "text-zinc-500 dark:text-zinc-400", label: "Offline" },
};

export function stateOf(status: BackendStatus, wolEnabled = false): DisplayState {
  return displayState(status, wolEnabled);
}

export function StatusDot({ status, wolEnabled = false, className }: { status: BackendStatus; wolEnabled?: boolean; className?: string }) {
  const state = stateOf(status, wolEnabled);
  const s = STYLES[state];
  if (state === "sleeping") return <Moon className={cn("h-3 w-3 text-indigo-600 dark:text-indigo-400", className)} aria-label="Sleeping (WoL Ready)" />;
  return (
    <span className={cn("relative inline-flex h-2.5 w-2.5", className)} aria-hidden>
      {state === "waking" && <span className={cn("absolute inline-flex h-full w-full rounded-full opacity-70 animate-pulse-ring", s.dot)} />}
      {state === "online" && <span className={cn("absolute inline-flex h-full w-full animate-ping rounded-full opacity-40", s.dot)} style={{ animationDuration: "2.4s" }} />}
      <span className={cn("relative inline-flex h-2.5 w-2.5 rounded-full", s.dot)} />
    </span>
  );
}

export function StatusBadge({ status, wolEnabled = false, className, size = "sm" }: { status: BackendStatus; wolEnabled?: boolean; className?: string; size?: "sm" | "md" }) {
  const state = stateOf(status, wolEnabled);
  const s = STYLES[state];
  return (
    <motion.span
      key={state}
      initial={{ scale: 0.9, opacity: 0.6 }}
      animate={{ scale: 1, opacity: 1 }}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border bg-background/60 font-medium",
        size === "sm" ? "px-2 py-0.5 text-xs" : "px-2.5 py-1 text-sm",
        state === "sleeping" ? "border-indigo-500/40 bg-indigo-500/10" : state === "online" ? "border-emerald-500/30" : state === "waking" ? "border-amber-500/40" : "border-border",
        s.text,
        className,
      )}
    >
      <StatusDot status={status} wolEnabled={wolEnabled} />
      {s.label}
    </motion.span>
  );
}
