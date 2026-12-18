import type { Capability } from "@/lib/api";
import { CAPABILITY_META } from "@/lib/media";
import { cn } from "@/lib/utils";

/** "Chat, Completions, Text to speech": what a list of capabilities reads as for screen readers and tooltips. */
export function capabilityNames(capabilities: readonly Capability[]): string {
  return capabilities.map((c) => CAPABILITY_META[c].label).join(", ");
}

/**
 * The capability icons the topology and the request log use (💬 chat, 🔊 speech, ...), small and in a row. They are
 * decoration: pass `srLabel` to have them read out ("Serves: Chat, Embeddings"), or describe them elsewhere.
 */
export function CapabilityIcons({ capabilities, className, srLabel, id }: { capabilities: readonly Capability[]; className?: string; srLabel?: string; id?: string }) {
  if (!capabilities.length) return null;
  return (
    <span id={id} className={cn("inline-flex flex-wrap items-center gap-0.5 text-[11px] leading-none", className)} title={capabilityNames(capabilities)} data-testid="capability-icons">
      {capabilities.map((c) => (
        <span key={c} aria-hidden>
          {CAPABILITY_META[c].icon}
        </span>
      ))}
      {srLabel !== undefined && <span className="sr-only">{`${srLabel}${capabilityNames(capabilities)}`}</span>}
    </span>
  );
}
