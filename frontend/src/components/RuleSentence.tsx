import { sentenceSegments } from "@/lib/flow";
import { cn } from "@/lib/utils";

/** Renders a describeFlow() sentence with model / server names as code chips. */
export function RuleSentence({ sentence, className }: { sentence: string; className?: string }) {
  return (
    <p className={cn("text-sm leading-relaxed", className)} data-testid="rule-sentence">
      {sentenceSegments(sentence).map((seg, i) =>
        seg.code ? (
          <code key={i} className="rounded bg-muted px-1 py-0.5 font-mono text-[0.85em] text-foreground">
            {seg.text}
          </code>
        ) : (
          <span key={i}>{seg.text}</span>
        ),
      )}
    </p>
  );
}
