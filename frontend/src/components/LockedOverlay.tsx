import { Lock } from "lucide-react";
import type { ReactNode } from "react";
import { ACCESS_DENIED } from "@/lib/api";
import { cn } from "@/lib/utils";

/** Small badge for actions a standard user lacks permission for. */
export function LockedBadge({ message = ACCESS_DENIED, className }: { message?: string; className?: string }) {
  return (
    <span role="note" className={cn("inline-flex items-center gap-1.5 rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-xs font-medium text-amber-600 dark:text-amber-400", className)}>
      <Lock className="h-3 w-3" /> {message}
    </span>
  );
}

/**
 * Wraps a read-only view of something the current user may look at but not change. When `locked`, interaction is
 * blocked and a clean centred badge explains how to get access.
 */
export function LockedOverlay({ locked, message = ACCESS_DENIED, title = "Read-only", children, className }: { locked: boolean; message?: string; title?: string; children: ReactNode; className?: string }) {
  if (!locked) return <>{children}</>;
  return (
    <div className={cn("relative", className)} data-testid="locked-overlay">
      <div className="pointer-events-none select-none opacity-60" aria-hidden>
        {children}
      </div>
      <div className="absolute inset-0 z-10 flex items-center justify-center rounded-xl bg-background/40 backdrop-blur-[1px]">
        <div role="status" className="flex items-center gap-3 rounded-xl border border-amber-500/40 bg-card px-4 py-3 shadow-xl">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-amber-500/15 text-amber-500">
            <Lock className="h-4 w-4" />
          </div>
          <div>
            <div className="text-sm font-semibold">{title}</div>
            <div className="text-xs text-muted-foreground">{message}</div>
          </div>
        </div>
      </div>
    </div>
  );
}
