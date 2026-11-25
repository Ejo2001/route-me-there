import { Check, Plus, Search, X } from "lucide-react";
import { useState } from "react";
import { Input } from "@/components/ui/input";
import { ACL_ALL } from "@/lib/api";
import { cn } from "@/lib/utils";

export interface ChipOption {
  value: string;
  label: string;
  hint?: string;
  /** Small pill inside the chip, e.g. "route". */
  badge?: string;
}

const chipClass = (on: boolean, tone: "emerald" | "cyan" = "cyan") =>
  cn(
    "inline-flex max-w-full items-center gap-1 rounded-full border px-2.5 py-1 font-mono text-xs transition-colors",
    on
      ? tone === "emerald"
        ? "border-emerald-500/60 bg-emerald-500/15 font-semibold text-emerald-600 dark:text-emerald-400"
        : "border-cyan-500/60 bg-cyan-500/15 font-semibold text-cyan-600 dark:text-cyan-400"
      : "border-border bg-card text-muted-foreground hover:border-foreground/30 hover:text-foreground",
  );

/**
 * Permission picker made of clickable chips: an "All" chip (["*"]) followed by one chip per known option
 * (e.g. every discovered model), so nothing has to be typed. Picking an option while "All" is active narrows the
 * list to just that option. `allowCustom` adds a small field for names that are not discovered yet.
 */
export function ChipPicker({
  label,
  allLabel,
  options,
  value,
  onChange,
  allowCustom = false,
  customPlaceholder = "add a name that is not listed",
  emptyHint,
  testId,
}: {
  label: string;
  allLabel: string;
  options: ChipOption[];
  value: string[];
  onChange: (next: string[]) => void;
  allowCustom?: boolean;
  customPlaceholder?: string;
  emptyHint?: string;
  testId?: string;
}) {
  const all = value.includes(ACL_ALL);
  const [filter, setFilter] = useState("");
  const [custom, setCustom] = useState("");
  const selected = value.filter((v) => v !== ACL_ALL);
  const known = new Set(options.map((o) => o.value));
  const extras: ChipOption[] = selected.filter((v) => !known.has(v)).map((v) => ({ value: v, label: v, hint: "custom" }));
  const toggle = (v: string) => {
    if (all) return onChange([v]);
    onChange(selected.includes(v) ? selected.filter((x) => x !== v) : [...selected, v]);
  };
  const addCustom = () => {
    const name = custom.trim();
    if (!name) return;
    if (!selected.includes(name)) onChange([...selected, name]);
    setCustom("");
  };
  const needle = filter.trim().toLowerCase();
  const visible = [...options, ...extras].filter((o) => !needle || o.label.toLowerCase().includes(needle));
  return (
    <div className="grid content-start gap-2" data-testid={testId}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-medium">{label}</span>
        <span className="text-xs text-muted-foreground">{all ? "all" : `${selected.length} selected`}</span>
      </div>
      {options.length > 10 && (
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder={`Filter ${options.length} ${label.toLowerCase()}`} aria-label={`Filter ${label.toLowerCase()}`} className="h-8 pl-8 text-xs" />
        </div>
      )}
      <div className="flex max-h-44 flex-wrap content-start gap-1.5 overflow-y-auto rounded-lg border border-border bg-card/60 p-2.5 scrollbar-thin" role="group" aria-label={label}>
        <button type="button" role="checkbox" aria-checked={all} aria-label={allLabel} onClick={() => onChange(all ? [] : [ACL_ALL])} className={chipClass(all, "emerald")}>
          {all && <Check className="h-3 w-3" />} {allLabel}
        </button>
        {visible.map((o) => {
          const on = !all && selected.includes(o.value);
          return (
            <button key={o.value} type="button" role="checkbox" aria-checked={on} aria-label={o.label} title={[o.label, o.hint, o.badge].filter(Boolean).join(" · ")} onClick={() => toggle(o.value)} className={chipClass(on)}>
              {on && <Check className="h-3 w-3 shrink-0" />}
              <span className="truncate">{o.label}</span>
              {o.badge && <span className="shrink-0 rounded-full border border-indigo-400/50 bg-indigo-500/10 px-1.5 py-px font-sans text-[10px] font-medium text-indigo-500 dark:text-indigo-300" data-testid="route-badge">{o.badge}</span>}
              {o.hint && o.hint !== "custom" && <span className="shrink-0 font-sans text-[10px] font-normal opacity-70">{o.hint}</span>}
              {on && !known.has(o.value) && <X className="h-3 w-3 shrink-0 opacity-70" />}
            </button>
          );
        })}
        {options.length === 0 && <span className="px-1 py-1 text-xs text-muted-foreground" data-testid="acl-empty">{emptyHint ?? "Nothing discovered yet."}</span>}
      </div>
      {allowCustom && (
        <div className="flex items-center gap-2">
          <Input
            value={custom}
            onChange={(e) => setCustom(e.target.value)}
            placeholder={customPlaceholder}
            className="h-8 font-mono text-xs"
            aria-label={`Add custom ${label.toLowerCase()}`}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                addCustom();
              }
            }}
          />
          <button type="button" onClick={addCustom} disabled={!custom.trim()} className="inline-flex h-8 shrink-0 items-center gap-1 rounded-md border border-border px-2.5 text-xs font-medium hover:bg-accent disabled:opacity-50">
            <Plus className="h-3.5 w-3.5" /> Add
          </button>
        </div>
      )}
    </div>
  );
}
