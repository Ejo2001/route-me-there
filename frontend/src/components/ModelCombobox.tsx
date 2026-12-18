import { ChevronsUpDown } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

export interface ModelComboboxProps {
  id?: string;
  value: string;
  onChange: (value: string) => void;
  /** Suggestions (discovered models). Anything typed is accepted as a custom model name. */
  options: string[];
  placeholder?: string;
  "aria-label"?: string;
  /** Label of the extra first option that means "keep the value empty" (e.g. "Same as requested model"). */
  emptyOptionLabel?: string;
  /** Display labels for special option values (e.g. "*" -> "* (Any Model — Catch-All)"). */
  labels?: Record<string, string>;
  /** A small tag after an option, saying what it is (e.g. "voice", "classifier · manual"). */
  tags?: Record<string, string>;
  /** Headed groups of the options (e.g. per request type); options in no group come first, without a heading. */
  groups?: Array<{ label: string; options: string[] }>;
  className?: string;
  autoFocus?: boolean;
  disabled?: boolean;
  /**
   * Explicit commit (Enter, or a click on a suggestion), e.g. to add a chip. Typing only ever calls `onChange`:
   * a typed name that happens to match (or prefix) a suggestion is never applied on its own.
   */
  onCommit?: (value: string) => void;
}

/** Text input + filtered dropdown: pick any discovered model or type a brand-new custom model name. */
export function ModelCombobox({ id, value, onChange, options, placeholder, emptyOptionLabel, labels, tags, groups, className, autoFocus, disabled, onCommit, ...rest }: ModelComboboxProps) {
  const generated = useId();
  const inputId = id ?? generated;
  const listId = `${inputId}-list`;
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  // Enter takes a suggestion only after the user moved onto it with the arrow keys; otherwise it keeps what was typed.
  const [navigated, setNavigated] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const filtered = useMemo(() => {
    const q = value.trim().toLowerCase();
    // Pinned options (those with a display label, e.g. "*") always stay at the top of the list.
    const list = q ? options.filter((o) => (labels && o in labels) || o.toLowerCase().includes(q) || (labels?.[o] ?? "").toLowerCase().includes(q)) : options;
    // grouped options are listed group by group, after the ones in no group
    const groupOf = new Map<string, number>();
    groups?.forEach((g, i) => g.options.forEach((o) => groupOf.has(o) || groupOf.set(o, i)));
    const ordered = groups ? [...list].sort((a, b) => (groupOf.get(a) ?? -1) - (groupOf.get(b) ?? -1)) : list;
    return ordered.slice(0, 50).map((o) => ({ value: o, group: groupOf.get(o) }));
  }, [options, value, labels, groups]);
  const items: Array<{ value: string; label: string; custom?: boolean; group?: number }> = [
    ...(emptyOptionLabel ? [{ value: "", label: emptyOptionLabel }] : []),
    ...filtered.map((o) => ({ value: o.value, label: labels?.[o.value] ?? o.value, group: o.group })),
  ];
  const typed = value.trim();
  if (typed && !options.includes(typed)) items.push({ value: typed, label: `Use custom name "${typed}"`, custom: true });

  useEffect(() => {
    if (!open) return;
    const onDocClick = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, [open]);

  useEffect(() => {
    setActive(0);
    setNavigated(false);
  }, [value, open]);

  // runs of items of one group (or of none), in list order; keyboard navigation goes through `items` as one list
  const sections: Array<{ group?: number; items: Array<{ item: (typeof items)[number]; i: number }> }> = [];
  items.forEach((item, i) => {
    const last = sections[sections.length - 1];
    if (last && last.group === item.group) last.items.push({ item, i });
    else sections.push({ group: item.group, items: [{ item, i }] });
  });
  const renderItem = ({ item, i }: { item: (typeof items)[number]; i: number }) => (
    <li
      key={`${item.value}-${item.custom ? "custom" : "opt"}`}
      role="option"
      aria-selected={navigated && i === active}
      className={cn("cursor-pointer rounded px-2 py-1.5", item.custom ? "text-emerald-500" : "font-mono", navigated && i === active && "bg-accent", item.value === value && !item.custom && "font-semibold")}
      onMouseDown={(e) => e.preventDefault()}
      onMouseEnter={() => setActive(i)}
      onClick={() => pick(item.value)}
    >
      {item.label}
      {!item.custom && tags?.[item.value] && (
        <span className="ml-2 rounded bg-muted px-1 py-px font-sans text-[10px] font-normal text-muted-foreground" data-testid="model-tag">
          {tags[item.value]}
        </span>
      )}
    </li>
  );

  const pick = (v: string) => {
    onChange(v);
    onCommit?.(v);
    setOpen(false);
  };

  return (
    <div ref={rootRef} className={cn("relative nodrag nopan nowheel", className)}>
      <Input
        id={inputId}
        role="combobox"
        aria-expanded={open}
        aria-controls={open && items.length > 0 ? listId : undefined}
        aria-autocomplete="list"
        autoComplete="off"
        className="pr-8 font-mono"
        value={value}
        placeholder={placeholder}
        autoFocus={autoFocus}
        disabled={disabled}
        onChange={(e) => {
          onChange(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") {
            e.preventDefault();
            setOpen(true);
            // the first press lands on the first item (the highlight before it was only a hint)
            setActive((a) => (navigated ? Math.min(items.length - 1, a + 1) : 0));
            setNavigated(true);
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setActive((a) => Math.max(0, a - 1));
            setNavigated(true);
          } else if (e.key === "Enter" && open && navigated && items[active]) {
            e.preventDefault();
            pick(items[active].value);
          } else if (e.key === "Enter" && (open || onCommit)) {
            // no suggestion chosen: the typed text stands as it is (a custom name, e.g. "Load_2" next to "Load")
            e.preventDefault();
            pick(value.trim());
          } else if (e.key === "Escape") {
            setOpen(false);
          }
        }}
        {...rest}
      />
      <button
        type="button"
        tabIndex={-1}
        aria-label="Show models"
        className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded p-1 text-muted-foreground hover:text-foreground"
        onClick={() => setOpen((o) => !o)}
        disabled={disabled}
      >
        <ChevronsUpDown className="h-3.5 w-3.5" />
      </button>
      {open && items.length > 0 && (
        <ul id={listId} role="listbox" className="absolute left-0 right-0 top-full z-50 mt-1 max-h-56 overflow-y-auto rounded-md border border-border bg-popover p-1 text-sm shadow-xl scrollbar-thin">
          {sections.map((section) =>
            section.group === undefined ? (
              section.items.map(renderItem)
            ) : (
              <li key={`group-${section.group}`} role="presentation">
                <ul role="group" aria-labelledby={`${listId}-g${section.group}`} data-testid="model-group">
                  <li role="presentation" id={`${listId}-g${section.group}`} className="px-2 pb-0.5 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                    {groups![section.group].label}
                  </li>
                  {section.items.map(renderItem)}
                </ul>
              </li>
            ),
          )}
        </ul>
      )}
    </div>
  );
}
