import { Check, Copy, Globe, Loader2, Pencil, Plug, Settings as SettingsIcon, ShieldCheck, Waypoints } from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useOptionalAuth } from "@/auth";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useToast } from "@/components/ui/toast";
import { api, ApiError, endpointUrls, isAdmin, type GatewaySettings } from "@/lib/api";
import { copyToClipboard } from "@/lib/utils";

export function CopyButton({ text, label = "Copy URL", size = "sm", variant = "secondary", className }: { text: string; label?: string; size?: "sm" | "default" | "icon-sm"; variant?: "secondary" | "outline" | "ghost" | "default"; className?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      type="button"
      variant={variant}
      size={size}
      aria-label={label}
      className={className}
      onClick={async () => {
        if (await copyToClipboard(text)) {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        }
      }}
    >
      {copied ? <Check className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-500" /> : <Copy className="h-3.5 w-3.5" />}
      {size !== "icon-sm" && (copied ? "Copied" : label)}
    </Button>
  );
}

/** Code block for the Quick Connect modal: wraps long lines, never scrolls horizontally, 1-click copy. */
function Snippet({ code, title }: { code: string; title: string }) {
  return (
    <div className="overflow-x-hidden rounded-lg border border-border bg-background/60" data-testid={`snippet-${title}`}>
      <div className="flex items-center justify-between gap-2 border-b border-border bg-muted/40 px-3 py-1.5">
        <span className="text-xs font-medium text-muted-foreground">{title}</span>
        <CopyButton text={code} label="Copy" variant="outline" />
      </div>
      <pre className="max-w-full overflow-x-hidden whitespace-pre-wrap break-all p-4 font-mono text-xs leading-relaxed">{code}</pre>
    </div>
  );
}

/**
 * Copy-pasteable snippets. `insecure` adds `-k` to curl so a self-signed HTTPS admin port works immediately;
 * it defaults to "on" whenever the URL is https (RMT's own certificate is self-signed).
 */
export function quickConnectSnippets(baseUrl: string, model: string, apiKey = "rmt-sk-...", insecure: boolean = baseUrl.startsWith("https://")) {
  const curlFlags = insecure ? "curl -k " : "curl ";
  return {
    curl: `${curlFlags}${baseUrl}/chat/completions \\
  -H "Authorization: Bearer ${apiKey}" \\
  -H "Content-Type: application/json" \\
  -d '{"model": "${model}", "messages": [{"role": "user", "content": "Hello"}], "stream": true}'`,
    python: `from openai import OpenAI

client = OpenAI(base_url="${baseUrl}", api_key="${apiKey}")

response = client.chat.completions.create(
    model="${model}",
    messages=[{"role": "user", "content": "Hello"}],
)
print(response.choices[0].message.content)`,
    javascript: `import OpenAI from "openai";

const client = new OpenAI({ baseURL: "${baseUrl}", apiKey: "${apiKey}" });

const response = await client.chat.completions.create({
  model: "${model}",
  messages: [{ role: "user", content: "Hello" }],
});
console.log(response.choices[0].message.content);`,
    openwebui: `# Open WebUI  →  Admin Settings → Connections → OpenAI API
API Base URL:  ${baseUrl}
API Key:       ${apiKey}
# (models are listed automatically from ${baseUrl}/models)

# Cline / Roo Code / Continue  →  provider "OpenAI Compatible"
Base URL:      ${baseUrl}
API Key:       ${apiKey}
Model ID:      ${model}

# Claude Code / generic OpenAI-compatible agents (environment variables)
export OPENAI_BASE_URL="${baseUrl}"
export OPENAI_API_KEY="${apiKey}"
export OPENAI_MODEL="${model}"`,
  };
}

/** Snippets for the one advertised endpoint (the dedicated inference port whenever it exists). */
export function QuickConnectModal({ open, onOpenChange, baseUrl, model }: { open: boolean; onOpenChange: (o: boolean) => void; baseUrl: string; model: string }) {
  const url = baseUrl;
  const snippets = useMemo(() => quickConnectSnippets(url, model), [url, model]);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl overflow-x-hidden">
        <DialogHeader>
          <DialogTitle>Quick Connect</DialogTitle>
          <DialogDescription className="break-all">
            Point any OpenAI-compatible client at <code className="font-mono">{url}</code> with an RMT API key. Request models by name; RMT finds the server that hosts them.
          </DialogDescription>
        </DialogHeader>
        <Tabs defaultValue="curl" className="min-w-0">
          <TabsList className="flex-wrap">
            <TabsTrigger value="curl">curl</TabsTrigger>
            <TabsTrigger value="python">Python SDK</TabsTrigger>
            <TabsTrigger value="javascript">JavaScript SDK</TabsTrigger>
            <TabsTrigger value="openwebui">Open WebUI / agents</TabsTrigger>
          </TabsList>
          <TabsContent value="curl">
            <Snippet title="curl" code={snippets.curl} />
            {url.startsWith("https://") && <p className="mt-2 text-xs text-muted-foreground">`-k` skips certificate verification for a self-signed certificate. Remove it when the endpoint has a trusted one.</p>}
          </TabsContent>
          <TabsContent value="python">
            <Snippet title="python" code={snippets.python} />
          </TabsContent>
          <TabsContent value="javascript">
            <Snippet title="javascript" code={snippets.javascript} />
          </TabsContent>
          <TabsContent value="openwebui">
            <Snippet title="clients" code={snippets.openwebui} />
          </TabsContent>
        </Tabs>
        <p className="text-xs text-muted-foreground">Create API keys on the API Keys page. Replace <code className="font-mono">{model}</code> with any model from your servers or a custom routing rule.</p>
      </DialogContent>
    </Dialog>
  );
}

function RenameDialog({ open, onOpenChange, settings, onSaved }: { open: boolean; onOpenChange: (o: boolean) => void; settings: GatewaySettings; onSaved: (s: GatewaySettings) => void }) {
  const [name, setName] = useState(settings.name);
  const [slug, setSlug] = useState(settings.endpoint_slug ?? "");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    if (open) {
      setName(settings.name);
      setSlug(settings.endpoint_slug ?? "");
      setError(null);
    }
  }, [open, settings]);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      onSaved(await api.gateway.update({ name: name.trim(), endpoint_slug: slug.trim() }));
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save");
    } finally {
      setSaving(false);
    }
  };
  const base = endpointUrls(settings).primaryUrl.replace(/\/v1$/, "");
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Name your endpoint</DialogTitle>
          <DialogDescription>
            A friendly name for this gateway and, optionally, a named alias path that works exactly like /v1. Network, authentication and privacy options live in{" "}
            <Link to="/settings" className="underline">
              Settings
            </Link>
            .
          </DialogDescription>
        </DialogHeader>
        <form className="grid gap-4" onSubmit={submit}>
          <div className="grid gap-1.5">
            <Label htmlFor="gw-name">Endpoint name</Label>
            <Input id="gw-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="Homelab AI Gateway" autoFocus />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="gw-slug">Custom alias (optional)</Label>
            <div className="flex items-center gap-1 font-mono text-xs text-muted-foreground">
              <span className="whitespace-nowrap">{base}/api/</span>
              <Input id="gw-slug" className="h-8 font-mono" value={slug} onChange={(e) => setSlug(e.target.value)} placeholder="homelab-ai" />
              <span>/v1</span>
            </div>
            <p className="text-xs text-muted-foreground">Lowercase letters, digits and dashes. Leave empty to only use {base}/v1.</p>
          </div>
          {error && (
            <div role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-600 dark:text-red-500">
              {error}
            </div>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={saving || !name.trim()}>
              {saving && <Loader2 className="h-4 w-4 animate-spin" />} Save
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function UrlRow({ label, url, testId, badge, hint }: { label: string; url: string; testId?: string; badge?: React.ReactNode; hint?: string }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <dt className="w-32 shrink-0 text-xs font-medium uppercase tracking-wide text-muted-foreground">{label}</dt>
      <dd className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
        <code className="max-w-full truncate rounded-md border border-border bg-background/80 px-2.5 py-1.5 font-mono text-sm" data-testid={testId}>
          {url}
        </code>
        <CopyButton text={url} />
        {badge}
        {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
      </dd>
    </div>
  );
}

/**
 * High-visibility "Unified API Endpoint" banner: the dedicated inference URL (http://<host>:8000/v1), copy buttons,
 * inline rename (admins) and a Quick Connect modal full of snippets. The admin port is never advertised for
 * inference; its /v1 URL only appears when no dedicated inference listener exists.
 */
export function EndpointBanner({ exampleModel, compact = false }: { exampleModel?: string; compact?: boolean }) {
  const { toast } = useToast();
  const auth = useOptionalAuth();
  const user = auth?.user ?? null;
  const [settings, setSettings] = useState<GatewaySettings | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [quick, setQuick] = useState(false);

  const load = useCallback(async () => {
    try {
      setSettings(await api.gateway.get());
    } catch (err) {
      toast({ title: "Could not load gateway settings", description: err instanceof ApiError ? err.message : undefined, variant: "error" });
    }
  }, [toast]);
  useEffect(() => {
    void load();
  }, [load]);

  const urls = useMemo(() => endpointUrls(settings), [settings]);
  const model = exampleModel ?? "your-model";
  // Outside an AuthProvider (standalone rendering) the banner behaves as it does for admins.
  const admin = auth === null || isAdmin(user);

  return (
    <section aria-label="Unified API Endpoint" className="relative overflow-hidden rounded-xl border border-emerald-500/40 bg-gradient-to-r from-emerald-500/10 via-cyan-500/10 to-transparent p-4 shadow-lg shadow-emerald-500/5">
      <div aria-hidden className="pointer-events-none absolute -right-8 -top-8 h-32 w-32 rounded-full bg-emerald-400/10 blur-2xl" />
      <div className="flex flex-wrap items-start gap-4">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-emerald-500/20 text-emerald-600 dark:text-emerald-500">
          <Waypoints className="h-5 w-5" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-[11px] font-semibold uppercase tracking-[0.18em] text-emerald-600 dark:text-emerald-400">Unified API Endpoint</div>
          <div className="mt-0.5 flex flex-wrap items-center gap-2">
            <h2 className="text-lg font-semibold tracking-tight" data-testid="endpoint-name">
              {settings ? settings.name : "…"}
            </h2>
            {settings && admin && (
              <>
                <Button variant="ghost" size="icon-sm" aria-label="Rename endpoint" onClick={() => setRenaming(true)}>
                  <Pencil className="h-3.5 w-3.5" />
                </Button>
                <Button variant="ghost" size="icon-sm" aria-label="Open server settings" asChild>
                  <Link to="/settings">
                    <SettingsIcon className="h-3.5 w-3.5" />
                  </Link>
                </Button>
              </>
            )}
            {settings && !settings.require_api_keys && (
              <Badge variant="warning" title="Clients may call /v1 without an Authorization header (Settings → Authentication)">
                open access · no API key required
              </Badge>
            )}
          </div>
          {!compact && <p className="mt-0.5 text-sm text-muted-foreground">Use these URLs in Open WebUI, Cline, Claude Code, the OpenAI SDKs or curl. Every model on your servers and every routing rule is available here by name.</p>}
          <dl className="mt-3 grid gap-2">
            {urls.apiUrl && (
              <UrlRow
                label="Inference API"
                url={urls.apiUrl}
                testId="api-url"
                badge={
                  <Badge variant="success">
                    <Globe className="h-3 w-3" /> {settings?.public_base_url ? "public URL" : `dedicated port :${settings?.api_port}`}
                    {urls.apiTls ? " · HTTPS" : " · HTTP"}
                  </Badge>
                }
                hint={settings?.public_base_url ? undefined : "only /v1 is served here · safe to expose on your LAN"}
              />
            )}
            {!urls.apiUrl && urls.adminUrl && (
              <UrlRow
                label="Base URL"
                url={urls.adminUrl}
                testId="base-url"
                badge={
                  urls.adminTls ? (
                    <Badge variant="info">
                      <ShieldCheck className="h-3 w-3" /> HTTPS · self-signed · curl -k
                    </Badge>
                  ) : undefined
                }
              />
            )}
            <UrlRow label="Chat" url={`${urls.primaryUrl}/chat/completions`} />
            {urls.aliasUrl && <UrlRow label="Alias" url={urls.aliasUrl} testId="alias-url" hint="works exactly like /v1" />}
          </dl>
        </div>
        <div className="flex shrink-0 flex-col gap-2 self-center">
          <Button onClick={() => setQuick(true)}>
            <Plug className="h-4 w-4" /> Quick Connect / Examples
          </Button>
        </div>
      </div>
      {settings && <RenameDialog open={renaming} onOpenChange={setRenaming} settings={settings} onSaved={(s) => setSettings(s)} />}
      <QuickConnectModal open={quick} onOpenChange={setQuick} baseUrl={urls.primaryUrl} model={model} />
    </section>
  );
}
