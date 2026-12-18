import { Check, ChevronDown, ChevronRight, ChevronsUpDown, Search } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { CapabilityIcons } from "@/components/CapabilityIcons";
import { PROVIDER_GROUPS, PROVIDER_META } from "@/components/ProviderIcon";
import type { ProviderType } from "@/lib/api";
import { providerCapabilities } from "@/lib/media";
import type { ProviderMatrix } from "@/lib/providers";
import { cn } from "@/lib/utils";

/** The group a provider is listed under. */
export const groupOf = (provider: ProviderType): string => PROVIDER_GROUPS.find((g) => g.providers.includes(provider))?.label ?? PROVIDER_GROUPS[0].label;

/** Providers whose name, type or group matches a filter text, group by group (empty groups stay, with no options). */
export function filterProviders(query: string): Array<{ label: string; providers: ProviderType[] }> {
  const q = query.trim().toLowerCase();
  if (!q) return PROVIDER_GROUPS;
  return PROVIDER_GROUPS.map((g) => ({
    label: g.label,
    providers: g.label.toLowerCase().includes(q) ? g.providers : g.providers.filter((p) => PROVIDER_META[p].label.toLowerCase().includes(q) || p.toLowerCase().includes(q)),
  }));
}

/**
 * The provider picker of the backend form: closed, only the chosen provider's name. Open, a filter box over a list of
 * collapsible groups (only the chosen provider's group is open at first; typing opens every group with a match, and
 * moving into a closed group with the arrow keys opens it). Each row is the provider's name with what it can serve as
 * small, muted icons at the right (read out as its description). A select-only combobox that opens a filterable
 * listbox: ↑ ↓ Home End move, Enter picks, Escape closes, typing a letter on the closed picker opens it filtered.
 * Built from plain elements, inline (not portaled), so it works inside the modal dialog.
 */
export function ProviderPicker({ id, value, onChange, matrix, "aria-label": ariaLabel = "Provider" }: { id?: string; value: ProviderType; onChange: (provider: ProviderType) => void; matrix: ProviderMatrix | null; "aria-label"?: string }) {
  const uid = useId();
  const triggerId = id ?? `${uid}-trigger`;
  const listId = `${uid}-list`;
  const optionId = (p: ProviderType) => `${uid}-option-${p}`;
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set([groupOf(value)]));
  const [active, setActive] = useState<ProviderType>(value);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const filterRef = useRef<HTMLInputElement>(null);

  const groups = useMemo(() => filterProviders(query), [query]);
  // A filter opens every group with a match; otherwise only those the admin (or the selection) opened.
  const isOpen = (label: string) => (query.trim() ? groups.some((g) => g.label === label && g.providers.length > 0) : expanded.has(label));
  /** Every option the arrow keys can reach, in list order (a closed group's too: moving into it opens it). */
  const navigable = useMemo(() => groups.flatMap((g) => g.providers), [groups]);

  const show = (filter = "") => {
    setQuery(filter);
    setExpanded(new Set([groupOf(value)]));
    setActive(value);
    setOpen(true);
  };
  const close = (refocus = true) => {
    setOpen(false);
    setQuery("");
    if (refocus) triggerRef.current?.focus();
  };
  const pick = (provider: ProviderType) => {
    onChange(provider);
    close();
  };
  const moveTo = (provider: ProviderType | undefined) => {
    if (!provider) return;
    setActive(provider);
    const group = groupOf(provider);
    setExpanded((e) => (e.has(group) ? e : new Set([...e, group])));
    document.getElementById(optionId(provider))?.scrollIntoView?.({ block: "nearest" });
  };

  useEffect(() => {
    if (!open) return;
    filterRef.current?.focus();
    const onDocClick = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) close(false);
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, [open]);

  // A filter keeps the highlight on a visible match.
  useEffect(() => {
    if (open && !navigable.includes(active)) setActive(navigable[0] ?? value);
  }, [navigable]);

  const onListKey = (e: React.KeyboardEvent) => {
    const at = navigable.indexOf(active);
    if (e.key === "ArrowDown") {
      e.preventDefault();
      moveTo(navigable[at < 0 ? 0 : Math.min(navigable.length - 1, at + 1)]);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      moveTo(navigable[at < 0 ? 0 : Math.max(0, at - 1)]);
    } else if (e.key === "Home") {
      e.preventDefault();
      moveTo(navigable[0]);
    } else if (e.key === "End") {
      e.preventDefault();
      moveTo(navigable[navigable.length - 1]);
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (navigable.includes(active)) pick(active);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation(); // closes the picker, not the dialog around it
      close();
    } else if (e.key === "Tab") {
      close(false);
    }
  };

  return (
    <div ref={rootRef} className="relative">
      <button
        ref={triggerRef}
        id={triggerId}
        type="button"
        role="combobox"
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        className="flex h-10 w-full items-center justify-between gap-2 rounded-md border border-input bg-background px-3 py-2 text-left text-sm ring-offset-background focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        onClick={() => (open ? close() : show())}
        onKeyDown={(e) => {
          if (open) return;
          if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            show();
          } else if (e.key.length === 1 && /\S/.test(e.key) && !e.ctrlKey && !e.metaKey && !e.altKey) {
            // type-ahead: a letter opens the picker filtered by it
            e.preventDefault();
            show(e.key);
          }
        }}
      >
        <span className="truncate">{PROVIDER_META[value].label}</span>
        <ChevronsUpDown className="h-4 w-4 shrink-0 opacity-50" aria-hidden />
      </button>
      {open && (
        <div className="absolute left-0 right-0 top-full z-50 mt-1 rounded-md border border-border bg-popover text-popover-foreground shadow-xl" data-testid="provider-popup">
          <div className="flex items-center gap-2 border-b border-border px-2.5">
            <Search className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
            <input
              ref={filterRef}
              role="combobox"
              aria-label="Filter providers"
              aria-expanded
              aria-controls={listId}
              aria-autocomplete="list"
              aria-activedescendant={navigable.includes(active) ? optionId(active) : undefined}
              autoComplete="off"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={onListKey}
              placeholder="Type to filter…"
              className="h-9 w-full bg-transparent text-sm outline-none placeholder:text-muted-foreground"
            />
          </div>
          <div id={listId} role="listbox" aria-label="Providers" className="max-h-72 overflow-y-auto p-1 scrollbar-thin">
            {groups.map((group) => {
              const headerId = `${uid}-group-${PROVIDER_GROUPS.findIndex((g) => g.label === group.label)}`;
              const shown = isOpen(group.label);
              const Chevron = shown ? ChevronDown : ChevronRight;
              return (
                <div key={group.label} role="group" aria-labelledby={headerId} data-expanded={shown || undefined}>
                  {/* clicking a heading folds its group; the keyboard opens groups by moving into them */}
                  <div
                    role="presentation"
                    className={cn("flex cursor-pointer select-none items-center gap-1 rounded px-1.5 py-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground hover:text-foreground", !group.providers.length && "opacity-50")}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => !query.trim() && setExpanded((e) => (e.has(group.label) ? new Set([...e].filter((l) => l !== group.label)) : new Set([...e, group.label])))}
                    data-testid={`provider-group-${group.label}`}
                  >
                    <Chevron className="h-3 w-3" aria-hidden />
                    <span id={headerId}>{group.label}</span>
                  </div>
                  {shown &&
                    group.providers.map((p) => {
                      const caps = matrix ? providerCapabilities(p, matrix) : [];
                      const labelId = `${optionId(p)}-label`;
                      const capsId = `${optionId(p)}-caps`;
                      return (
                        <div
                          key={p}
                          id={optionId(p)}
                          role="option"
                          aria-selected={p === value}
                          aria-labelledby={labelId}
                          aria-describedby={caps.length ? capsId : undefined}
                          data-active={p === active || undefined}
                          data-testid={`provider-option-${p}`}
                          className={cn("flex cursor-pointer items-center gap-2 rounded py-1.5 pl-6 pr-2 text-sm", p === active && "bg-accent text-accent-foreground")}
                          onMouseDown={(e) => e.preventDefault()}
                          onMouseEnter={() => setActive(p)}
                          onClick={() => pick(p)}
                        >
                          <span id={labelId} className="min-w-0 flex-1 truncate">
                            {PROVIDER_META[p].label}
                          </span>
                          {caps.length > 0 && <CapabilityIcons id={capsId} capabilities={caps} srLabel="Can serve: " className="shrink-0 flex-nowrap text-[10px] opacity-60" />}
                          {p === value ? <Check className="h-3.5 w-3.5 shrink-0 text-emerald-500" aria-hidden /> : <span className="w-3.5 shrink-0" aria-hidden />}
                        </div>
                      );
                    })}
                </div>
              );
            })}
          </div>
          {!navigable.length && (
            <p className="px-3 py-2 text-xs text-muted-foreground" role="status">
              No provider matches “{query.trim()}”.
            </p>
          )}
        </div>
      )}
    </div>
  );
}
