import { Activity, Coins, Cpu, Delete, Expand, Gauge, Hash, Loader2, Lock, LogOut, MemoryStick, Server, Shrink, Timer, Tv } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useOptionalAuth } from "@/auth";
import { AnimatedNumber } from "@/components/KpiCard";
import { Logo } from "@/components/Navbar";
import { TopologyGraph, type TopologyUser } from "@/components/TopologyGraph";
import { useRealtimeEvents } from "@/hooks/useRealtimeEvents";
import { api, ApiError, websocketUrl, type ApiKey, type KioskStatus, type KioskTopologyData } from "@/lib/api";
import { averageTtft, backendLive, inFlightList, requestsPerMinute, type BackendLive, type HardwareSample } from "@/lib/events";
import { cn, formatMs, formatNumber, usageTone } from "@/lib/utils";

/** Every control (and the cursor) fades out this long after the last mouse movement or touch. */
export const KIOSK_IDLE_MS = 5000;
export const KIOSK_PASSCODE_LENGTH = 10;
const KIOSK_STREAM = "/api/kiosk/topology/stream";
const KIOSK_POLL_MS = 15_000;

/**
 * True for `delay` ms after the viewer moved the mouse or touched the screen; false before the first movement,
 * so a wall display starts without any visible control.
 */
export function useActivity(delay = KIOSK_IDLE_MS): boolean {
  const [active, setActive] = useState(false);
  const timer = useRef<number>();
  useEffect(() => {
    const poke = () => {
      setActive(true);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setActive(false), delay);
    };
    const events = ["mousemove", "touchstart", "pointerdown"] as const;
    for (const e of events) window.addEventListener(e, poke, { passive: true });
    return () => {
      window.clearTimeout(timer.current);
      for (const e of events) window.removeEventListener(e, poke);
    };
  }, [delay]);
  return active;
}

function useClock(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

function KioskStat({ icon: Icon, label, value, text, accent }: { icon: typeof Activity; label: string; value?: number; text?: string; accent: string }) {
  return (
    <div className="flex min-w-0 items-center gap-3 rounded-xl border border-border bg-card/90 px-4 py-2.5 shadow-sm backdrop-blur">
      <div className={cn("flex h-9 w-9 shrink-0 items-center justify-center rounded-lg", accent)}>
        <Icon className="h-4.5 w-4.5" />
      </div>
      <div className="min-w-0">
        <div className="truncate text-[11px] uppercase tracking-wide text-muted-foreground">{label}</div>
        <div className="font-mono text-2xl font-semibold tabular-nums leading-tight text-foreground">{text ?? <AnimatedNumber value={value ?? 0} />}</div>
      </div>
    </div>
  );
}

/** "Show Hardware Metrics on Kiosk": the gateway host's CPU and memory, small, under the clock. */
function KioskHardware({ hardware }: { hardware: HardwareSample | null }) {
  const items = [
    { key: "cpu", icon: Cpu, label: "CPU", percent: hardware?.cpuPercent ?? null },
    { key: "mem", icon: MemoryStick, label: "MEM", percent: hardware?.memoryPercent ?? null },
  ];
  return (
    <div className="mt-1 flex items-center justify-end gap-3 font-mono text-sm tabular-nums" data-testid="kiosk-hardware" aria-label="Gateway host hardware">
      {items.map(({ key, icon: Icon, label, percent }) => (
        <span key={key} className="inline-flex items-center gap-1 text-muted-foreground">
          <Icon className="h-3.5 w-3.5" /> {label} <span className={cn("font-semibold", usageTone(percent).text)}>{percent === null ? "—" : `${Math.round(percent)}%`}</span>
        </span>
      ))}
    </div>
  );
}

function KioskScreen({ children, testId }: { children: React.ReactNode; testId: string }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-6" data-testid={testId}>
      <div className="w-full max-w-sm rounded-2xl border border-border bg-card p-6 text-center shadow-xl">{children}</div>
    </div>
  );
}

/** Kiosk Mode is switched off in Settings: nothing to show, nothing to unlock. */
function KioskDisabled() {
  return (
    <KioskScreen testId="kiosk-disabled">
      <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-xl bg-muted text-muted-foreground">
        <Lock className="h-5 w-5" />
      </div>
      <h1 className="text-lg font-semibold text-foreground">Kiosk Mode is disabled</h1>
      <p className="mt-2 text-sm text-muted-foreground">An admin can switch on Kiosk Display Mode in Settings and generate the 10-digit kiosk passcode there.</p>
    </KioskScreen>
  );
}

/**
 * Unlock screen: the 10-digit kiosk passcode (keypad for touch screens, keyboard works too). There is no way
 * around it, not even for a signed-in admin (the server ignores admin cookies here and an admin login locks the
 * kiosk again); unlocking ends any admin session in this browser.
 */
function KioskUnlock({ gatewayName, passcodeSet, onUnlocked }: { gatewayName: string; passcodeSet: boolean; onUnlocked: () => void }) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const press = (digit: string) => setCode((c) => (c.length < KIOSK_PASSCODE_LENGTH ? c + digit : c));
  const submit = async (e?: FormEvent) => {
    e?.preventDefault();
    if (code.length !== KIOSK_PASSCODE_LENGTH) return;
    setBusy(true);
    setError(null);
    try {
      await api.kiosk.login(code);
      onUnlocked();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not unlock the kiosk");
      setCode("");
    } finally {
      setBusy(false);
    }
  };
  const input = useRef<HTMLInputElement>(null);
  const key = "flex h-16 items-center justify-center rounded-xl text-2xl font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400 disabled:cursor-not-allowed disabled:opacity-40";
  const digitKey = cn(key, "border border-slate-700 bg-slate-800 font-mono text-slate-100 hover:bg-slate-700 active:scale-95 active:bg-slate-600");
  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 p-4 sm:p-6" data-testid="kiosk-unlock">
      <form onSubmit={submit} className="mx-auto flex w-full max-w-md flex-col items-center space-y-6 rounded-2xl border border-slate-800 bg-slate-900 p-8 text-slate-100 shadow-2xl">
        {/* 1. icon and title */}
        <div className="flex flex-col items-center text-center">
          <div className="mb-3 flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-emerald-400 to-cyan-500 text-slate-950">
            <Tv className="h-6 w-6" />
          </div>
          <h1 className="text-xl font-semibold">{gatewayName} · Kiosk</h1>
          <p className="mt-1 text-sm text-slate-400">{passcodeSet ? "Enter the 10-digit kiosk passcode." : "No kiosk passcode has been generated yet (Settings → Kiosk Display Mode)."}</p>
        </div>

        {/* 2. progress dots; the real (visually hidden) input keeps keyboard entry and paste working */}
        <input
          ref={input}
          value={code}
          onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, KIOSK_PASSCODE_LENGTH))}
          inputMode="numeric"
          autoComplete="off"
          autoFocus
          aria-label="Kiosk passcode"
          className="sr-only"
        />
        <div className="w-full py-2" onClick={() => input.current?.focus()} data-testid="kiosk-passcode-dots" aria-hidden>
          <div className="flex items-center justify-center gap-2.5">
            {Array.from({ length: KIOSK_PASSCODE_LENGTH }, (_, i) => (
              <span key={i} className={cn("h-3.5 w-3.5 rounded-full border-2 transition-colors", i < code.length ? "border-emerald-400 bg-emerald-400" : "border-slate-600 bg-transparent")} />
            ))}
          </div>
          <div className="mt-2 text-center font-mono text-xs tabular-nums text-slate-500">
            {code.length} / {KIOSK_PASSCODE_LENGTH}
          </div>
        </div>

        {/* 3. keypad */}
        <div className="grid w-full grid-cols-3 gap-3" role="group" aria-label="Keypad">
          {["1", "2", "3", "4", "5", "6", "7", "8", "9"].map((d) => (
            <button key={d} type="button" className={digitKey} onClick={() => press(d)}>
              {d}
            </button>
          ))}
          <button type="button" className={cn(key, "text-slate-300 hover:bg-slate-800 active:scale-95 active:bg-slate-700")} aria-label="Delete digit" onClick={() => setCode((c) => c.slice(0, -1))}>
            <Delete className="h-6 w-6" />
          </button>
          <button type="button" className={digitKey} onClick={() => press("0")}>
            0
          </button>
          <button type="submit" className={cn(key, "bg-emerald-500 text-lg font-semibold text-slate-950 hover:bg-emerald-400 active:scale-95 active:bg-emerald-600")} disabled={busy || code.length !== KIOSK_PASSCODE_LENGTH} aria-label="Unlock kiosk">
            {busy ? <Loader2 className="h-5 w-5 animate-spin" /> : "OK"}
          </button>
        </div>
        {error && (
          <p role="alert" className="text-sm text-red-400">
            {error}
          </p>
        )}
      </form>
    </div>
  );
}

/** The unlocked kiosk: live topology full screen, fed only by the read-only kiosk endpoints. */
function KioskDisplay({ onLocked }: { onLocked: () => void }) {
  const navigate = useNavigate();
  const url = useMemo(() => websocketUrl(KIOSK_STREAM), []);
  const realtime = useRealtimeEvents({ enabled: true, url });
  const [data, setData] = useState<KioskTopologyData | null>(null);
  const [fullscreen, setFullscreen] = useState(false);
  const active = useActivity();
  const clock = useClock();
  const { dispatch } = realtime;

  const load = useCallback(async () => {
    try {
      const next = await api.kiosk.topology();
      setData(next);
      dispatch({ type: "seed", stats: next.stats });
      // the server cards paint from this snapshot at once, without waiting for the live socket's SNAPSHOT
      dispatch({ type: "backends", backends: (next.backends ?? []).map(backendLive) });
    } catch (err) {
      // The passcode was changed or the kiosk switched off: back to the lock screen.
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) onLocked();
    }
  }, [dispatch, onLocked]);
  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), KIOSK_POLL_MS);
    return () => window.clearInterval(timer);
  }, [load]);
  // The gateway closes the live socket when the kiosk session ends (new passcode, kiosk off): check at once.
  const wasConnected = useRef(false);
  useEffect(() => {
    if (realtime.connected) wasConnected.current = true;
    else if (wasConnected.current) void load();
  }, [realtime.connected, load]);

  useEffect(() => {
    const sync = () => setFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", sync);
    return () => document.removeEventListener("fullscreenchange", sync);
  }, []);
  const toggleFullscreen = useCallback(() => {
    if (document.fullscreenElement) void document.exitFullscreen?.();
    else void document.documentElement.requestFullscreen?.().catch(() => undefined);
  }, []);
  /** Exit = lock: the kiosk session ends and the screen goes to the sign-in page, never to the admin UI. */
  const exit = useCallback(async () => {
    try {
      await api.kiosk.logout();
    } finally {
      if (document.fullscreenElement) void document.exitFullscreen?.();
      navigate("/login", { replace: true });
    }
  }, [navigate]);

  const backends = useMemo(() => Object.values(realtime.backends).sort((a, b) => a.id - b.id) as BackendLive[], [realtime.backends]);
  const users = useMemo<TopologyUser[]>(() => data?.users ?? [], [data]);
  const apiKeys = useMemo(
    () => (data?.keys ?? []).map((k) => ({ ...k, username: users.find((u) => u.id === k.user_id)?.username ?? null }) as unknown as ApiKey),
    [data, users],
  );
  const modelsByBackend = useMemo(() => Object.fromEntries(Object.entries(data?.models_by_backend ?? {}).map(([id, names]) => [Number(id), names])), [data]);
  const inFlight = useMemo(() => inFlightList(realtime), [realtime]);
  const streaming = inFlight.filter((s) => s.phase === "response");
  const activeStreams = Math.max(realtime.activeStreams, streaming.length);
  const online = backends.filter((b) => b.status === "ONLINE" || b.status === "DEGRADED").length;
  const sleeping = backends.filter((b) => b.status === "OFFLINE" && b.wol_enabled).length;
  const rpm = Math.max(requestsPerMinute(realtime), data?.stats.requests_last_minute ?? 0);
  const ttft = averageTtft(realtime) ?? data?.stats.avg_ttft_ms ?? null;
  const hidden = !active && "pointer-events-none opacity-0";

  return (
    <div className={cn("relative h-screen w-screen overflow-hidden bg-background", !active && "cursor-none")} data-testid="kiosk-topology">
      <TopologyGraph
        className="h-full rounded-none border-0"
        backends={backends}
        modelsByBackend={modelsByBackend}
        totalModels={data?.total_models ?? 0}
        edges={realtime.edges}
        inFlight={inFlight}
        now={realtime.now || Date.now()}
        activeStreams={activeStreams}
        rpm={rpm}
        totalRequests={realtime.totalRequests}
        totalTokens={realtime.totalTokens}
        promptTokens={realtime.totalPromptTokens}
        completionTokens={realtime.totalCompletionTokens}
        requestsByBackend={realtime.requestsByBackend}
        mode={realtime.lastRoutingMode}
        apiKeys={apiKeys}
        keysSeen={realtime.keysSeen}
        users={users}
        usersSeen={realtime.usersSeen}
        anonymousRequests={realtime.anonymousRequests}
        showKeys={Boolean(data?.show_keys)}
        showUsers={Boolean(data?.show_users)}
        userFilter={null}
        kiosk
        autoFit={data?.auto_fit ?? true}
        showTags={data?.show_tags ?? false}
        maxLanes={data?.max_lanes}
        showHardware={data?.show_hardware ?? false}
        hardware={realtime.hardware}
        showModels={data?.show_models === true}
      />

      {/* every control is hidden until the mouse moves or the screen is touched, and fades out 5 s later */}
      <header
        className={cn("absolute inset-x-0 top-0 z-10 flex flex-wrap items-center gap-4 border-b border-border bg-background/90 px-5 py-2.5 backdrop-blur transition-opacity duration-500", hidden)}
        aria-label="Kiosk toolbar"
        aria-hidden={!active}
        data-visible={active}
      >
        <Logo />
        <span className="text-sm font-medium text-foreground">{data?.gateway_name ?? "RMT Gateway"}</span>
        <span className={cn("rounded-full border px-2 py-0.5 text-xs font-medium", realtime.connected ? "border-emerald-500/40 text-emerald-600 dark:text-emerald-400" : "border-border text-muted-foreground")}>{realtime.connected ? "● live" : "reconnecting…"}</span>
        <div className="ml-auto flex items-center gap-2">
          <button type="button" tabIndex={active ? 0 : -1} onClick={toggleFullscreen} className="flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-sm text-muted-foreground hover:bg-accent hover:text-foreground" aria-label={fullscreen ? "Exit full screen" : "Full screen"}>
            {fullscreen ? <Shrink className="h-4 w-4" /> : <Expand className="h-4 w-4" />} {fullscreen ? "Exit full screen" : "Full screen"}
          </button>
          <button type="button" tabIndex={active ? 0 : -1} onClick={() => void exit()} className="flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-sm text-muted-foreground hover:bg-accent hover:text-foreground" aria-label="Lock / Exit Kiosk">
            <LogOut className="h-4 w-4" /> Lock / Exit Kiosk
          </button>
        </div>
      </header>

      <div className={cn("pointer-events-none absolute right-5 z-10 text-right transition-all duration-300", active ? "top-16" : "top-4")}>
        <div className="font-mono text-3xl font-semibold tabular-nums text-foreground">{clock.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</div>
        <div className="text-xs text-muted-foreground">{clock.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" })}</div>
        {data?.show_hardware && <KioskHardware hardware={realtime.hardware} />}
      </div>
      <div className="pointer-events-none absolute inset-x-0 bottom-0 z-10 grid grid-cols-2 gap-3 p-4 sm:grid-cols-3 lg:grid-cols-6" role="status" aria-label="Live stats">
        <KioskStat icon={Hash} label="Total requests" value={realtime.totalRequests} accent="bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" />
        <KioskStat icon={Activity} label="Active streams" value={activeStreams} accent="bg-cyan-500/15 text-cyan-600 dark:text-cyan-400" />
        <KioskStat icon={Gauge} label="Requests / min" value={rpm} accent="bg-violet-500/15 text-violet-600 dark:text-violet-400" />
        <KioskStat icon={Server} label={`Online backends${sleeping ? ` · ${sleeping} asleep` : ""}`} text={`${online} / ${backends.length}`} accent="bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" />
        <KioskStat icon={Timer} label="Avg TTFT" text={formatMs(ttft)} accent="bg-sky-500/15 text-sky-600 dark:text-sky-400" />
        <KioskStat icon={Coins} label={inFlight.length ? `${inFlight.length} in flight · ${streaming.length} streaming` : "Total tokens"} text={formatNumber(realtime.totalTokens)} accent="bg-amber-500/15 text-amber-600 dark:text-amber-400" />
      </div>
    </div>
  );
}

/**
 * `/kioskTopology`: the live topology full screen for a wall display, a Raspberry Pi or a second monitor.
 * Off until an admin enables it in Settings; unlocked with the 10-digit kiosk passcode into a read-only session
 * that can never reach the admin UI (leaving the kiosk locks it and shows the sign-in page).
 */
export default function KioskTopology() {
  const auth = useOptionalAuth();
  const [status, setStatus] = useState<KioskStatus | null>(null);
  const [failed, setFailed] = useState(false);
  const refreshAuth = auth?.refresh;
  const load = useCallback(async () => {
    try {
      setStatus(await api.kiosk.status());
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);
  const unlocked = useCallback(() => {
    // Unlocking ended any admin session in this browser: forget it here as well.
    void refreshAuth?.();
    void load();
  }, [load, refreshAuth]);

  if (failed) return <KioskDisabled />;
  if (!status)
    return (
      <div className="flex min-h-screen items-center justify-center bg-background">
        <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
      </div>
    );
  if (!status.enabled) return <KioskDisabled />;
  // Only a valid, unexpired kiosk session (checked by the server on every load) gets past the passcode screen.
  if (!status.unlocked) return <KioskUnlock gatewayName={status.gateway_name} passcodeSet={status.passcode_set} onUnlocked={unlocked} />;
  return <KioskDisplay onLocked={() => void load()} />;
}
