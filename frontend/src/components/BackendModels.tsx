import { AlertTriangle, ChevronDown, Loader2, Plus, RefreshCw, WifiOff, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { BackendTestConfigResult, Capability, ProviderType } from "@/lib/api";
import { modelKind } from "@/lib/media";
import { cn } from "@/lib/utils";

/** At most this many names may be listed by hand (the API's limit), each at most MAX_MODEL_NAME characters. */
export const MAX_CUSTOM_MODELS = 200;
export const MAX_MODEL_NAME = 255;

/** Custom model rows as saved: trimmed, blank rows dropped, each name once (in the order typed). */
export function cleanModelRows(rows: readonly string[]): string[] {
  const names: string[] = [];
  for (const row of rows) {
    const name = row.trim();
    if (name && !names.includes(name)) names.push(name);
  }
  return names;
}

/** Problems that keep the custom model rows from being saved. */
export function customModelProblems(rows: readonly string[]): string[] {
  const names = cleanModelRows(rows);
  const errors: string[] = [];
  if (names.some((n) => n.length > MAX_MODEL_NAME)) errors.push(`Custom model names may be at most ${MAX_MODEL_NAME} characters.`);
  if (names.length > MAX_CUSTOM_MODELS) errors.push(`At most ${MAX_CUSTOM_MODELS} custom models can be listed.`);
  return errors;
}

/** Names typed in more than one row (saved once). */
export function duplicateRows(rows: readonly string[]): Set<string> {
  const seen = new Set<string>();
  const twice = new Set<string>();
  for (const row of rows) {
    const name = row.trim();
    if (!name) continue;
    if (seen.has(name)) twice.add(name);
    seen.add(name);
  }
  return twice;
}

/** What asking the server for its models came to, for the current connection settings (`key`). */
export interface Discovery {
  key: string;
  status: "loading" | "done" | "failed";
  result?: BackendTestConfigResult;
  /** The request itself failed (not the server): the reason. */
  error?: string;
}

/**
 * The Models section of the "Capabilities & models" tab: what the server reports (read-only, asked for with the
 * Connection tab's settings through the Test Connection probe, so nothing is saved), and the "Custom models" listed by hand.
 */
export function BackendModels({
  provider,
  capabilities,
  validUrl,
  discovery,
  onDiscover,
  keyNote,
  lastSeen,
  rows,
  onRowsChange,
}: {
  provider: ProviderType;
  capabilities: Capability[];
  /** The Connection tab holds a usable Base URL: the server can be asked. */
  validUrl: boolean;
  discovery: Discovery | null;
  /** Ask the server (again with `force`). */
  onDiscover: (force: boolean) => void;
  /** Why a stored API key is not used to ask (the address or provider changed), if it is not. */
  keyNote?: string;
  /** Models of a saved server as last discovered, shown while it cannot be reached. */
  lastSeen?: string[];
  rows: string[];
  onRowsChange: (rows: string[]) => void;
}) {
  // Asked when the tab opens (a cached answer for the same settings is reused).
  useEffect(() => {
    if (validUrl) onDiscover(false);
  }, [validUrl, onDiscover]);

  const kind = modelKind({ provider_type: provider, capabilities });
  const result = discovery?.result;
  const loading = discovery?.status === "loading";
  const unreachable = discovery?.status === "done" && result && !result.ok;
  const models = result?.ok ? result.discovered_models : [];
  const shownLastSeen = unreachable && lastSeen?.length ? lastSeen : [];

  return (
    <section className="grid gap-3 rounded-lg border border-border bg-background/40 p-4" aria-labelledby="b-models-heading" data-testid="models-section">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h3 id="b-models-heading" className="text-sm font-medium">
            Models
          </h3>
          <p className="text-xs text-muted-foreground">What the server reports (read-only). Clients can ask for these names; rules route them.</p>
        </div>
        <Button type="button" variant="ghost" size="sm" onClick={() => onDiscover(true)} disabled={!validUrl || loading} aria-label="Refresh models">
          <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> Refresh
        </Button>
      </div>
      <div aria-live="polite" data-testid="models-state">
        {!validUrl ? (
          <p className="text-xs text-muted-foreground">Enter a valid Base URL on the Connection tab to list the models this server reports.</p>
        ) : loading || !discovery ? (
          <p className="flex items-center gap-2 text-xs text-muted-foreground">
            <Loader2 className="h-3.5 w-3.5 animate-spin" /> Asking the server for its models…
          </p>
        ) : discovery.status === "failed" ? (
          <p className="flex items-start gap-1.5 text-xs text-red-500" role="alert">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" /> Could not ask the server: {discovery.error}
          </p>
        ) : unreachable ? (
          <div className="grid gap-1">
            <p className="flex items-start gap-1.5 text-xs text-amber-700 dark:text-amber-300">
              <WifiOff className="mt-0.5 h-3.5 w-3.5 shrink-0" /> Server not reachable: save anyway; models load once it's online.
            </p>
            {result?.detail && <p className="pl-5 text-[11px] text-muted-foreground">{result.detail}</p>}
          </div>
        ) : result?.discovery_error ? (
          <p className="flex items-start gap-1.5 text-xs text-amber-700 dark:text-amber-300">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" /> The server answers, but listing its models failed: {result.discovery_error}
          </p>
        ) : models.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            {provider === "whispercpp" ? "whisper.cpp does not list its models: add the names clients ask for under Custom models below." : "The server reports no models. Add the names clients ask for under Custom models below."}
          </p>
        ) : null}
        {keyNote && validUrl && <p className="mt-1 text-[11px] text-amber-700 dark:text-amber-300">{keyNote}</p>}
      </div>
      {(models.length > 0 || shownLastSeen.length > 0) && (
        <div className="grid gap-1">
          {shownLastSeen.length > 0 && <p className="text-[11px] text-muted-foreground">Last discovered while it was online:</p>}
          <ul aria-label="Discovered models" className="max-h-48 divide-y divide-border overflow-y-auto rounded-md border border-border scrollbar-thin">
            {(models.length ? models : shownLastSeen).map((name) => (
              <li key={name} className="flex items-center justify-between gap-2 px-2.5 py-1.5 text-xs">
                <span className="min-w-0 break-all font-mono">{name}</span>
                <span className="shrink-0 rounded bg-muted px-1.5 py-px text-[10px] text-muted-foreground" data-testid="model-kind">
                  {kind}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <CustomModels rows={rows} onChange={onRowsChange} startOpen={rows.some((r) => r.trim()) || provider === "whispercpp"} kind={kind} />
    </section>
  );
}

/** "Custom models": names listed by hand, one per row (the server's `manual_models`). Folded until opened. */
function CustomModels({ rows, onChange, startOpen, kind }: { rows: string[]; onChange: (rows: string[]) => void; startOpen: boolean; kind: string }) {
  const [open, setOpen] = useState(startOpen);
  const [focusRow, setFocusRow] = useState<number | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const count = cleanModelRows(rows).length;
  const twice = duplicateRows(rows);
  const problems = customModelProblems(rows);

  useEffect(() => {
    if (focusRow === null) return;
    listRef.current?.querySelectorAll<HTMLInputElement>("input")[focusRow]?.focus();
    setFocusRow(null);
  }, [focusRow, rows]);

  const add = (at = rows.length) => {
    onChange([...rows.slice(0, at), "", ...rows.slice(at)]);
    setFocusRow(at);
  };

  return (
    <div className="grid gap-2 border-t border-border pt-3">
      <button id="b-custom-models-toggle" type="button" className="flex items-center justify-between gap-2 text-left text-sm font-medium" aria-expanded={open} aria-controls={open ? "b-custom-models" : undefined} onClick={() => setOpen((o) => !o)}>
        <span>
          Custom models <span className="font-mono text-xs text-muted-foreground">({count})</span>
        </span>
        <ChevronDown className={cn("h-4 w-4 text-muted-foreground transition-transform", open && "rotate-180")} aria-hidden />
      </button>
      {open && (
        <div id="b-custom-models" className="grid gap-2" data-testid="custom-models">
          <p className="text-[11px] text-muted-foreground">Names routed to this server and listed on /v1/models although its own list does not have them (whisper.cpp has none). Each one is a {kind}.</p>
          {rows.length > 0 && (
            <ul ref={listRef} className="grid gap-1.5" aria-label="Custom models">
              {rows.map((row, i) => (
                <li key={i} className="flex items-center gap-1.5">
                  <Input
                    id={`b-model-${i}`}
                    value={row}
                    aria-label={`Custom model ${i + 1}`}
                    placeholder="e.g. whisper-1"
                    className={cn("h-8 font-mono text-xs", (row.trim().length > MAX_MODEL_NAME || twice.has(row.trim())) && "border-amber-500")}
                    onChange={(e) => onChange(rows.map((r, j) => (j === i ? e.target.value : r)))}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault(); // never submits the form
                        add(i + 1);
                      }
                    }}
                  />
                  <Button type="button" variant="ghost" size="icon-sm" aria-label={`Remove ${row.trim() || `custom model ${i + 1}`}`} onClick={() => onChange(rows.filter((_, j) => j !== i))}>
                    <X className="h-3.5 w-3.5" />
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {twice.size > 0 && <p className="text-[11px] text-amber-700 dark:text-amber-300">Listed more than once (saved once): {[...twice].join(", ")}</p>}
          {problems.map((p) => (
            <p key={p} className="text-[11px] text-red-500">
              {p}
            </p>
          ))}
          <div>
            <Button type="button" variant="secondary" size="sm" onClick={() => add()} disabled={rows.length >= MAX_CUSTOM_MODELS}>
              <Plus className="h-3.5 w-3.5" /> Add model
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
