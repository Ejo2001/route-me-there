import { isRemapped } from "@/lib/events";
import { cn } from "@/lib/utils";

/**
 * A model name as it travelled through the gateway. Remapped by a rule:
 *   bonsai-2:27b (requested) ➔ gemma4:e4b (gpu-node-1)
 * otherwise just the name. The parts wrap between each other and inside long names, so nothing is ever clipped.
 */
export function ModelRemap({ requested, upstream, server, className }: { requested: string; upstream?: string | null; server?: string | null; className?: string }) {
  if (!isRemapped(requested, upstream)) return <span className={cn("break-all font-mono", className)}>{requested}</span>;
  return (
    <span className={cn("inline-flex min-w-0 max-w-full flex-wrap items-baseline gap-x-1.5 gap-y-0.5 font-mono", className)} data-testid="model-remap" title={`Requested ${requested}, answered by ${upstream}${server ? ` on ${server}` : ""}`}>
      <span className="break-all">
        {requested} <span className="font-sans text-[0.85em] text-muted-foreground">(requested)</span>
      </span>
      {" "}
      <span className="break-all">
        <span className="text-muted-foreground">➔</span> <span className="font-semibold text-emerald-600 dark:text-emerald-400">{upstream}</span>
        {server ? <span className="font-sans text-[0.85em] text-muted-foreground"> ({server})</span> : null}
      </span>
    </span>
  );
}
