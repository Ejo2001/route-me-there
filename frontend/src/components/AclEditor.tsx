import { Plus, X } from "lucide-react";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { ACL_ALL } from "@/lib/api";
import { cn } from "@/lib/utils";

export interface AclOption {
  value: string;
  label: string;
  hint?: string;
  /** Small pill next to the name, e.g. "route". */
  badge?: string;
}

export const isAllAcl = (acl: string[]): boolean => acl.includes(ACL_ALL);

/**
 * Resource ACL picker: "All" (["*"]) or a restricted list of ids / names, with optional free-text entries
 * (e.g. a model name that is not discovered yet).
 */
export function AclEditor({
  label,
  allLabel,
  options,
  value,
  onChange,
  allowCustom = false,
  customPlaceholder = "custom name",
  emptyHint,
  testId,
}: {
  label: string;
  allLabel: string;
  options: AclOption[];
  value: string[];
  onChange: (next: string[]) => void;
  allowCustom?: boolean;
  customPlaceholder?: string;
  emptyHint?: string;
  testId?: string;
}) {
  const all = isAllAcl(value);
  const [custom, setCustom] = useState("");
  const toggle = (v: string, checked: boolean) => {
    const set = new Set(value.filter((x) => x !== ACL_ALL));
    if (checked) set.add(v);
    else set.delete(v);
    onChange([...set]);
  };
  const known = new Set(options.map((o) => o.value));
  const extras = value.filter((v) => v !== ACL_ALL && !known.has(v));
  return (
    <div className="grid gap-2" data-testid={testId}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium">{label}</span>
        <div className="flex rounded-md border border-border p-0.5 text-xs" role="radiogroup" aria-label={`${label} scope`}>
          <button type="button" role="radio" aria-checked={all} onClick={() => onChange([ACL_ALL])} className={cn("rounded px-2.5 py-1 font-medium", all ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" : "text-muted-foreground hover:text-foreground")}>
            {allLabel}
          </button>
          <button type="button" role="radio" aria-checked={!all} onClick={() => onChange(value.filter((v) => v !== ACL_ALL))} className={cn("rounded px-2.5 py-1 font-medium", !all ? "bg-amber-500/15 text-amber-600 dark:text-amber-400" : "text-muted-foreground hover:text-foreground")}>
            Custom (restricted)
          </button>
        </div>
      </div>
      {!all && (
        <div className="rounded-lg border border-border bg-background/40 p-2">
          {options.length === 0 && <div className="px-1 py-1 text-xs text-muted-foreground" data-testid="acl-empty">{emptyHint ?? "Nothing to pick from yet."}</div>}
          <ul className="grid max-h-44 gap-1 overflow-y-auto pr-1 scrollbar-thin sm:grid-cols-2">
            {options.map((o) => (
              <li key={o.value}>
                <label className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-sm hover:bg-accent/60">
                  <Checkbox checked={value.includes(o.value)} onCheckedChange={(c) => toggle(o.value, Boolean(c))} aria-label={o.label} />
                  <span className="truncate font-mono text-xs">{o.label}</span>
                  {o.badge && <span className="shrink-0 rounded-full border border-indigo-400/50 bg-indigo-500/10 px-1.5 py-px text-[10px] font-medium text-indigo-500 dark:text-indigo-300" data-testid="route-badge">{o.badge}</span>}
                  {o.hint && <span className="ml-auto truncate text-[10px] text-muted-foreground">{o.hint}</span>}
                </label>
              </li>
            ))}
          </ul>
          {extras.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1">
              {extras.map((v) => (
                <Badge key={v} variant="muted" className="font-mono">
                  {v}
                  <button type="button" aria-label={`Remove ${v}`} onClick={() => toggle(v, false)} className="ml-0.5 text-muted-foreground hover:text-red-500">
                    <X className="h-3 w-3" />
                  </button>
                </Badge>
              ))}
            </div>
          )}
          {allowCustom && (
            <div className="mt-2 flex items-center gap-2">
              <Input
                value={custom}
                onChange={(e) => setCustom(e.target.value)}
                placeholder={customPlaceholder}
                className="h-8 font-mono text-xs"
                aria-label={`Add custom ${label.toLowerCase()}`}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && custom.trim()) {
                    e.preventDefault();
                    toggle(custom.trim(), true);
                    setCustom("");
                  }
                }}
              />
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={!custom.trim()}
                onClick={() => {
                  toggle(custom.trim(), true);
                  setCustom("");
                }}
              >
                <Plus className="h-3.5 w-3.5" /> Add
              </Button>
            </div>
          )}
          {value.filter((v) => v !== ACL_ALL).length === 0 && <p className="mt-1 px-1 text-[11px] text-amber-500">Nothing selected: this grants access to nothing.</p>}
        </div>
      )}
    </div>
  );
}

/** Short human summary of an ACL for tables. */
export function aclSummary(acl: string[], options: AclOption[], noun: string): string {
  if (isAllAcl(acl)) return `all ${noun}`;
  if (acl.length === 0) return `no ${noun}`;
  const names = acl.map((v) => options.find((o) => o.value === v)?.label ?? v);
  return names.length <= 2 ? names.join(", ") : `${names.slice(0, 2).join(", ")} +${names.length - 2}`;
}

/** Numeric limit input: empty = unlimited. */
export function LimitInput({ id, label, value, onChange, hint }: { id: string; label: string; value: number | null; onChange: (v: number | null) => void; hint?: string }) {
  return (
    <div className="grid min-w-0 content-start gap-1.5">
      <label htmlFor={id} className="text-xs font-medium text-muted-foreground">
        {label}
      </label>
      <Input id={id} inputMode="numeric" value={value === null ? "" : String(value)} onChange={(e) => onChange(e.target.value.replace(/\D/g, "") ? Number(e.target.value.replace(/\D/g, "")) : null)} placeholder="unlimited" className="h-9 min-w-0 font-mono text-sm" />
      {hint && <span className="text-[10px] text-muted-foreground">{hint}</span>}
    </div>
  );
}
