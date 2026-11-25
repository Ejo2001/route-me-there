import { cn, formatTokens } from "@/lib/utils";

/** Token usage, always as three explicit numbers: prompt (input), completion (output) and their total. */
export function TokenSplit({ prompt, completion, total, estimated = false, className }: { prompt: number; completion: number; total?: number; estimated?: boolean; className?: string }) {
  const sum = total ?? prompt + completion;
  const rows: Array<[string, number, string]> = [
    ["Prompt", prompt, "text-cyan-600 dark:text-cyan-400"],
    ["Completion", completion, "text-emerald-600 dark:text-emerald-400"],
    ["Total", sum, "font-semibold text-foreground"],
  ];
  return (
    <dl className={cn("grid grid-cols-[auto_auto] items-baseline justify-start gap-x-3 gap-y-0.5 text-[11px]", className)} data-testid="token-split" title={`${prompt} prompt + ${completion} completion = ${sum} total tokens${estimated ? " (estimated)" : ""}`}>
      {rows.map(([label, value, tone]) => (
        <div key={label} className="contents">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className={cn("text-right font-mono tabular-nums", tone)}>
            {formatTokens(value)}
          </dd>
        </div>
      ))}
    </dl>
  );
}
