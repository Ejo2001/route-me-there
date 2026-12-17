import {
  Background,
  BackgroundVariant,
  BaseEdge,
  Controls,
  EdgeLabelRenderer,
  getBezierPath,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useConnection,
  useNodesState,
  useReactFlow,
  type Connection,
  type FinalConnectionState,
  type Edge,
  type EdgeChange,
  type EdgeProps,
  type EdgeTypes,
  type Node,
  type NodeChange,
  type NodeProps,
  type NodeTypes,
  type OnEdgesDelete,
  type OnNodesDelete,
} from "@xyflow/react";
import { AdvancedSettingsDrawer } from "@/components/AdvancedSettingsDrawer";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { AlertTriangle, Boxes, Brain, Check, ChevronRight, FlaskConical, GitBranch, GripVertical, LayoutDashboard, Loader2, Maximize2, Minimize2, MousePointerClick, PanelLeftClose, PanelLeftOpen, Play, Plus, Scale, Scan, Server, Settings2, Sparkles, Timer, Trash2, Trophy, Undo2, X, Zap } from "lucide-react";
import { memo, useCallback, useEffect, useMemo, useRef, useState, type DragEvent } from "react";
import { CapabilityIcons } from "@/components/CapabilityIcons";
import { ModelMissingHint } from "@/components/FormHints";
import { ModelCombobox } from "@/components/ModelCombobox";
import { ModelRemap } from "@/components/ModelRemap";
import { Avatar } from "@/components/Avatar";
import { ProviderIcon } from "@/components/ProviderIcon";
import { RuleSentence } from "@/components/RuleSentence";
import { StatusDot } from "@/components/StatusBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { hasSettings, settingsSummary } from "@/lib/advanced";
import { api, ApiError, RACE_STRATEGIES, type Backend, type Capability, type RaceStrategy, type Route, type RouteTestEvent, type RouteTestResult, type TargetSettings } from "@/lib/api";
import { capabilitiesOf, CAPABILITY_META, modelSuggestions, REQUEST_TYPES, requestTypeParts, requestTypeState, requestTypesLabel, requestTypesOf, scopeFit, scopeFitReason, scopeLabel, serverSuggestions } from "@/lib/media";
import {
  addGroupMember,
  allSteps,
  cableSummary,
  cardRequestTypes,
  cardHandles,
  cardName,
  cardsOf,
  cardTypes,
  COLUMN_X,
  connect,
  connectAcrossWhy,
  freeSpot,
  linkBlockWhy,
  RACE_STEP_H,
  compileCards,
  hasCard,
  looseCard,
  moveType,
  removeStale,
  setTypesEnabled,
  triggerScope,
  triggerTypes,
  targetRequestTypes,
  wireCard,
  withServers,
  type CardHandles,
  type TriggerTypes,
  type TypesChange,
  autoArrange,
  copySettingsToMembers,
  findAnyStep,
  membersOf,
  setStepSettings,
  CATCH_ALL,
  CATCH_ALL_LABEL,
  compileFlow,
  DEFAULT_WORKSPACE,
  describeFlow,
  disconnectEdge,
  dropLooseLinks,
  findStep,
  flowFromRoute,
  flowsInWorkspace,
  isEmptyStandalone,
  layoutFlows,
  listWorkspaces,
  loadPositions,
  migratePositions,
  modelMissingOnServer,
  newFlow,
  newStep,
  NODE_H,
  nodeId,
  parseNodeId,
  pinPositions,
  planTestRun,
  removeGroupBlock,
  removeGroupMember,
  removeBalancerBlock,
  removeRaceBlock,
  removeStep,
  removeTimeoutBlock,
  savePositions,
  settleSimulation,
  simulateFlow,
  standaloneBlock,
  syncLinked,
  testModelFor,
  timeoutStyleOf,
  unlinkRemoved,
  updateGroup,
  updateGroupMember,
  updateStep,
  updateTimeout,
  workspaceOf,
  type Flow,
  type FlowEdgeKind,
  type FlowHandle,
  type FlowStep,
  type Position as FlowPosition,
  type PositionMap,
  type SimTone,
  type Slot,
} from "@/lib/flow";
import { mergeNodes } from "@/lib/graph";
import { useAppTheme } from "@/hooks/useAppTheme";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { useWidthChange } from "@/hooks/useWidthChange";
import { cn, formatMs, formatTokens } from "@/lib/utils";

// ------------------------------------------------------------------ palette
export type BlockType = "trigger" | "server" | "race" | "test" | "timeout" | "group" | "balancer";
export const PALETTE: Array<{ type: BlockType; step: number; title: string; kind: string; hint: string; icon: typeof Play; accent: string }> = [
  { type: "trigger", step: 1, title: "Incoming Model Request", kind: "Trigger", hint: "“When a client asks for…” a specific model, a custom alias or Any Model (*). Drag its “Route to ➔” port onto a server or race block.", icon: Play, accent: "text-cyan-600 dark:text-cyan-500 border-cyan-500/40 bg-cyan-500/10" },
  { type: "server", step: 2, title: "Route to Server", kind: "Action", hint: "Dropped on its own, with no trigger attached. Pick the server and the model on it, optionally wake it via WoL. Drag “If Offline / Fails ➔” to another server block for a fallback.", icon: Server, accent: "text-emerald-600 dark:text-emerald-500 border-emerald-500/40 bg-emerald-500/10" },
  { type: "race", step: 3, title: "Race Multiple Servers (Fastest Wins)", kind: "Action", hint: "Dropped on its own, with no trigger attached. Connect 2+ Route to Server blocks and pick the win condition: fastest complete answer (default), first token or first ping. The others are cancelled.", icon: Trophy, accent: "text-violet-600 dark:text-violet-500 border-violet-500/40 bg-violet-500/10" },
  { type: "test", step: 4, title: "Test Request (Live Simulator)", kind: "Tool", hint: "Wire “Send Test ➔” into an Incoming Model Request block and press Run Test: a real request travels through that flow, saved or still a draft, and the result appears inside the block.", icon: FlaskConical, accent: "text-indigo-600 dark:text-indigo-500 border-indigo-500/40 bg-indigo-500/10" },
  { type: "timeout", step: 5, title: "Timeout Switch (If Slow ➔ Reroute)", kind: "Action", hint: "If server 1 does not respond within X seconds, cancel it and connect to server 2. Wire a trigger's Route to ➔ into it (Try Primary ➔ / If No Response ➔), or put it behind a server's If Offline / Timeout ➔ port.", icon: Timer, accent: "text-amber-600 dark:text-amber-500 border-amber-500/40 bg-amber-500/10" },
  { type: "group", step: 6, title: "Group (Backup Servers)", kind: "Action", hint: "A lightweight, collapsible container of the servers that can serve one model: add as many as you like inside the block; if one is busy or fails the next takes over. Wire a trigger's Route to ➔ into it.", icon: Boxes, accent: "text-purple-600 dark:text-purple-400 border-purple-500/40 bg-purple-500/10" },
  { type: "balancer", step: 7, title: "Load Balancer", kind: "Action", hint: "Sits between an Incoming Model Request and your servers: wire the trigger's Route to ➔ into it, then wire as many Route to Server blocks as you like into its BACKENDS ➔ port. Each request goes to the backend with the fewest requests in flight, the fastest recent first token and the lowest ping; the others take over if it fails.", icon: Scale, accent: "text-teal-600 dark:text-teal-400 border-teal-500/40 bg-teal-500/10" },
];
/** The palette beside the canvas: expanded (names and hints) or a rail of icons; a choice made is kept per browser. */
export const PALETTE_KEY = "rmt-flow-palette";
/** Without a remembered choice the palette starts as a rail below this width, so the canvas keeps the room. */
export const PALETTE_RAIL_QUERY = "(max-width: 1279px)";

/** Whether the palette is expanded, and the toggle that remembers the choice. */
function usePaletteOpen(): [boolean, () => void] {
  const narrow = useMediaQuery(PALETTE_RAIL_QUERY);
  const [chosen, setChosen] = useState<boolean | null>(() => {
    try {
      const stored = window.localStorage.getItem(PALETTE_KEY);
      return stored === "open" ? true : stored === "rail" ? false : null;
    } catch {
      return null;
    }
  });
  const open = chosen ?? !narrow;
  const toggle = useCallback(() => {
    try {
      window.localStorage.setItem(PALETTE_KEY, open ? "rail" : "open");
    } catch {
      /* ignore */
    }
    setChosen(!open);
  }, [open]);
  return [open, toggle];
}
export const DEFAULT_TEST_PROMPT = "Reply with a short greeting.";
/** Every Test Request block is its own node (`test:<id>`) with its own wire (`test-wire:<id>`) and run. */
export const testNodeId = (id: string) => `test:${id}`;
export const testWireId = (id: string) => `test-wire:${id}`;
const isTestNode = (nodeId: string | null | undefined) => Boolean(nodeId?.startsWith("test:"));
const TEST_BLOCKS_KEY = "rmt-flow-test-blocks";
/** The single block of older versions; read once and carried over. */
const LEGACY_TEST_BLOCK_KEY = "rmt-flow-test-block";
/** Gap between the last rule and the Smart Auto-Routing card, which sits below every rule (it runs last). */
const AUTO_GAP = 220;
const BAND_PREFIX = "band:";
const WORKSPACES_KEY = "rmt-flow-workspaces";
const WORKSPACE_TAB_KEY = "rmt-flow-workspace";
/** Tab value of "All Flows". */
const ALL_FLOWS = "";

/** What a Test Request block sends: the endpoints the live test can try ("embeddings" and "video" only explain why
 * they cannot). */
export type TestKind = "chat" | "embeddings" | "classify" | "tts" | "stt" | "image" | "video";
export const TEST_KINDS: Array<{ value: TestKind; label: string; input: string; placeholder: string }> = [
  { value: "chat", label: "Chat", input: "Prompt Input", placeholder: "The user message sent to the model" },
  { value: "embeddings", label: "Embeddings", input: "", placeholder: "" },
  { value: "classify", label: "Classify", input: "Text to Classify", placeholder: "The text the classifier labels" },
  { value: "tts", label: "Text to speech", input: "Text to Speak", placeholder: "The text the voice reads out" },
  { value: "stt", label: "Speech to text", input: "Audio File", placeholder: "" },
  { value: "image", label: "Images", input: "Image Prompt", placeholder: "What to draw" },
  { value: "video", label: "Video (experimental)", input: "", placeholder: "" },
];
/** The test kind a trigger taking `scope` starts with: its first request type, in the order of its chips (chat for
 * every request type). */
export function testKindFor(scope: readonly Capability[] | null | undefined): TestKind {
  return scope?.length ? (requestTypesOf(scope)[0]?.id ?? "chat") : "chat";
}

/** The request type (capability) a test kind goes through. */
export function testCapability(kind: TestKind): Capability {
  return kind;
}

/** A test block's picked kind once it is wired to a trigger taking `selection`: kept while the trigger takes it, else
 * dropped, so the block follows the trigger (its first request type). */
export function modeOnWiring(mode: TestKind | undefined, selection: Capability[] | null): TestKind | undefined {
  return mode && selection && !selection.includes(testCapability(mode)) ? undefined : mode;
}

/** State of the Test Request block: what to send and what came back so far. */
export interface TestRun {
  model: string;
  prompt: string;
  /** Which endpoint the test goes through (undefined = the wired trigger's first request type, else chat). */
  mode?: TestKind;
  /** tts: the voice to ask for ("" = alloy). */
  voice?: string;
  /** image: ask for base64 (response_format b64_json). */
  b64?: boolean;
  /** stt: the audio file to transcribe (never stored) and an optional language. */
  file?: File | null;
  language?: string;
  status: "idle" | "running" | "done";
  /** Model the current / last run asked for. */
  requested: string;
  /** Flow the current / last run travelled through (lights up on the canvas). */
  flowKey: string | null;
  events: RouteTestEvent[];
  text: string;
  /** Thinking of a reasoning model (`reasoning_content` / `reasoning`), shown apart from the answer. */
  reasoning: string;
  result: RouteTestResult | null;
  error: string | null;
}
const EMPTY_TEST: TestRun = { model: "", prompt: DEFAULT_TEST_PROMPT, status: "idle", requested: "", flowKey: null, events: [], text: "", reasoning: "", result: null, error: null };
/** Id of the Smart Auto-Routing card (the default rule) on the Default / All Flows canvas. */
export const AUTO_NODE_ID = "auto:route";
export const DND_TYPE = "application/rmt-block";

// ------------------------------------------------------------------ node data
interface Shared {
  flow: Flow;
  backends: Backend[];
  allModels: string[];
  active: boolean;
  dirty: boolean;
  workspaces: string[];
  /** How the running / last test request lights this block. */
  sim?: SimTone;
  onChange: (flow: Flow) => void;
  onRemoveFlow: (flow: Flow) => void;
  /** Open the Advanced Settings drawer of step `stepKey` (a group member too). */
  onTune: (flow: Flow, stepKey: string) => void;
  /** The block is a card of a trigger (the first block after it): what it handles, and its conflict if any. */
  handles?: CardHandles;
  /** Trigger blocks: how many cards hang off it. */
  cardCount?: number;
  /** The request types the flow's trigger routes (null = every type: no server wired yet, or no trigger). */
  selection: Capability[] | null;
  /** The request types this flow's blocks are sent (cardRequestTypes: its card's list, else what no other card of
   * its trigger handles; null = every type): what their model pickers suggest. */
  handled: Capability[] | null;
  /** Trigger blocks: its Request types (what its wired servers serve, which of them are on, what is stored stale). */
  types?: TriggerTypes;
  /** Trigger blocks: request types switched on or off (the canvas asks first when a saved card would handle nothing). */
  onRequestTypes?: (flow: Flow, capabilities: Capability[], on: boolean) => void;
  /** Trigger blocks: "Remove" of the stored types no wired server serves. */
  onRemoveStale?: (flow: Flow) => void;
  /** A card's Handles chip: which of two cards serving a type handles it. */
  onMoveType?: (flow: Flow, capability: Capability) => void;
  /** "Race with…" / "Load-balance with…" on a card's server: puts a Race or Load Balancer block in front of it. */
  onConvert?: (flow: Flow, to: "race" | "balancer") => void;
}

/** One step back of the canvas's undo: the flows, block positions and test blocks as they were before an action. */
interface UndoStep {
  flows: Map<string, Flow | null>;
  positions?: PositionMap;
  tests?: TestBlock[];
  at: number;
}

/** Which port a wire may end on: a Test Request's wire on a trigger's Test Input, every other wire on a block's input.
 * React Flow draws any other as invalid while it is dragged and never connects it (onConnectEnd says why). */
export const wireFits = (c: { source: string; targetHandle?: string | null }): boolean => isTestNode(c.source) === (c.targetHandle === "test");

/** A port that takes the wire being dragged: bigger, with a glow, above everything of its block. */
const targetGlow = (style: React.CSSProperties, color: string): React.CSSProperties => ({ ...style, width: 22, height: 22, opacity: 1, zIndex: 7, boxShadow: `0 0 0 4px ${color}55, 0 0 14px 4px ${color}` });

/** A wire is being dragged from another block's output port; `test` = from a Test Request block. */
function useWireFrom(nodeId: string, test: boolean): boolean {
  return useConnection((c) => c.inProgress && c.fromNode?.id !== nodeId && c.fromHandle?.type === "source" && isTestNode(c.fromNode?.id) === test);
}

/**
 * A block's input port. Its dot is always there and visible; while a wire is dragged from another block it glows
 * ("drop here"), and an invisible drop area behind it covers the whole block ("easy connect": letting go anywhere on
 * the block connects, not only on the dot). The area is a port of its own, never the dot, and goes when the drag ends.
 */
function InputHandle({ nodeId }: { nodeId: string }) {
  const wiring = useWireFrom(nodeId, false);
  const dot: React.CSSProperties = { ...handleStyle("hsl(var(--muted-foreground))"), top: 24 };
  return (
    <>
      {wiring && <Handle id="in-area" type="target" position={Position.Left} isConnectableStart={false} style={{ top: 0, left: 0, width: "100%", height: "100%", transform: "none", borderRadius: 12, opacity: 0, border: "none", background: "transparent", zIndex: 5 }} />}
      <Handle id="in" type="target" position={Position.Left} style={wiring ? targetGlow(dot, "#34d399") : dot} data-connect-target={wiring || undefined} />
    </>
  );
}
interface TriggerData extends Record<string, unknown>, Shared {}
interface ServerData extends Record<string, unknown>, Shared {
  step: FlowStep;
  slot: Slot;
  /** Requested models of the other rules wired into this very block (a shared block). */
  sharedWith?: string[];
}
interface RaceData extends Record<string, unknown>, Shared {}
interface TimeoutData extends Record<string, unknown>, Shared {}
interface GroupData extends Record<string, unknown>, Shared {}
interface BalancerData extends Record<string, unknown>, Shared {}
interface AutoData extends Record<string, unknown> {
  models: number;
  servers: number;
  onDelete?: () => void;
}
interface TestData extends Record<string, unknown> {
  test: TestRun;
  models: string[];
  /** The Incoming Model Request block this test is wired into (null = not wired). */
  connected: Flow | null;
  /** The connected flow has unsaved changes or was never saved: the draft itself is tested. */
  draft: boolean;
  /** What the wired trigger takes (null = every request type, or not wired), and the test kind it starts with. */
  selection: Capability[] | null;
  defaultMode: TestKind;
  routeLabel: string | null;
  onChange: (patch: Partial<TestRun>) => void;
  onSend: () => void;
  onRemove: () => void;
}
/** A Test Request block on the canvas: where it sits, which flow it is wired into and its own run. */
interface TestBlock {
  id: string;
  x: number;
  y: number;
  target: string | null;
  /** Model of the wired flow, to find it again once a draft is saved under a new key. */
  targetModel?: string;
  run: TestRun;
  /** When its last run started (the newest run wins where two runs light the same block). */
  ranAt?: number;
}
type WireKind = FlowEdgeKind | "test";
interface WireData extends Record<string, unknown> {
  kind: WireKind;
  sim?: SimTone;
  /** A trigger's wire into a card: the request types that go down it (shown on the cable), and that as a sentence. */
  handles?: Capability[];
  summary?: string;
  conflict?: boolean;
  /** The × on the wire's midpoint: removes this connection. */
  onDelete?: (edgeId: string) => void;
}
type TriggerNode = Node<TriggerData, "trigger">;
type ServerNode = Node<ServerData, "server">;
type RaceNode = Node<RaceData, "race">;
type TimeoutNode = Node<TimeoutData, "timeout">;
// Not "group": React Flow styles its built-in group node (padding, border, grey translucent fill, 150px width).
type GroupNode = Node<GroupData, "groupBlock">;
type BalancerNode = Node<BalancerData, "balancer">;
type AutoNode = Node<AutoData, "auto">;
type TestNode = Node<TestData, "test">;
type WireEdge = Edge<WireData, "wire">;
type BandNode = Node<{ workspace: string }, "band">;
type CanvasNode = TriggerNode | ServerNode | RaceNode | TimeoutNode | GroupNode | BalancerNode | AutoNode | TestNode | BandNode;

const SIM_RING: Record<SimTone, string> = {
  request: "ring-2 ring-cyan-400 ring-offset-2 ring-offset-background shadow-[0_0_24px_rgba(34,211,238,0.55)] animate-pulse",
  response: "ring-2 ring-emerald-400 ring-offset-2 ring-offset-background shadow-[0_0_24px_rgba(52,211,153,0.6)]",
  fallback: "ring-2 ring-amber-400 ring-offset-2 ring-offset-background shadow-[0_0_24px_rgba(251,191,36,0.55)] animate-pulse",
  failed: "ring-2 ring-red-500 ring-offset-2 ring-offset-background opacity-80",
  done: "ring-2 ring-emerald-400/80 ring-offset-2 ring-offset-background",
};
const SIM_COLOR: Record<SimTone, string> = { request: "#22d3ee", response: "#34d399", fallback: "#fbbf24", failed: "#ef4444", done: "#34d399" };

const handleStyle = (color: string): React.CSSProperties => ({ width: 16, height: 16, background: color, border: "2px solid hsl(var(--card))", opacity: 1, pointerEvents: "all", boxShadow: `0 0 0 3px ${color}33` });
const NODE_W = 320;
/** The Test Request block is roomier than the others: it holds the inputs and the whole result. */
export const TEST_NODE_W = 480;
/** Accent of the Test Request block, its ports and its wire. */
const TEST_COLOR = "#818cf8";
/** Vertical centre of the first row inside a block (below the header), where the test ports sit. */
const PORT_ROW_TOP = 60;

function Frame({ accent, active, sim, conflict, children, title, step, kind, icon: Icon, badge, actions, onRemove, removeLabel, width = NODE_W, bodyClassName }: { accent: string; active: boolean; sim?: SimTone; conflict?: boolean; children: React.ReactNode; title: string; step: number | string; kind: string; icon: typeof Play; badge?: React.ReactNode; actions?: React.ReactNode; onRemove?: () => void; removeLabel?: string; width?: number; bodyClassName?: string }) {
  return (
    <div className={cn("rounded-xl border-2 bg-card shadow-lg transition-shadow", accent, sim ? SIM_RING[sim] : conflict ? "ring-2 ring-red-500 ring-offset-2 ring-offset-background" : active && "ring-2 ring-emerald-400 ring-offset-2 ring-offset-background")} style={{ width }} data-sim={sim} data-conflict={conflict || undefined}>
      <div className="flex items-center gap-2 rounded-t-[10px] border-b border-border/60 bg-muted/40 px-3 py-2">
        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-current font-mono text-[10px] font-bold" aria-label={`Step ${step}`}>
          {step}
        </span>
        <Icon className="h-4 w-4 shrink-0" />
        <span className="min-w-0 truncate text-xs font-semibold uppercase tracking-wide">{title}</span>
        <span className="ml-auto flex items-center gap-1">
          <span className="rounded px-1 text-[9px] font-semibold uppercase tracking-wider text-muted-foreground">{kind}</span>
          {badge}
          {actions}
          {onRemove && (
            <button type="button" aria-label={removeLabel ?? "Remove block"} className="nodrag rounded p-0.5 text-muted-foreground hover:text-red-500" onClick={onRemove}>
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </span>
      </div>
      <div className={cn("grid gap-2 p-3", bodyClassName)}>{children}</div>
    </div>
  );
}

function PortLabel({ children, className, title }: { children: React.ReactNode; className?: string; title?: string }) {
  return (
    <span className={cn("rounded-md border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide", className)} title={title}>
      {children}
    </span>
  );
}

/** Opens a target's Advanced Settings, styled like Race with…; with settings, a compact summary of them next to it
 * ("Thinking off · temp 0.2 · 2 headers": never a header name or value). */
function AdvancedSettingsButton({ settings, label, onClick, className }: { settings?: TargetSettings | null; label: string; onClick: () => void; className?: string }) {
  const summary = hasSettings(settings) ? settingsSummary(settings) : "";
  return (
    <div className={cn("nodrag flex min-w-0 items-center gap-1.5", className)}>
      <Button type="button" variant="ghost" size="sm" aria-label={label} title={summary ? `Advanced settings: ${summary}` : "Generation parameters, thinking, custom headers and extra body for this server"} className={cn("h-6 shrink-0 px-1.5 text-[10px]", summary ? "text-sky-600 dark:text-sky-400" : "text-muted-foreground")} onClick={onClick}>
        <Settings2 className="h-3 w-3" /> Advanced settings
      </Button>
      {summary && (
        <span className="min-w-0 truncate text-[10px] text-sky-700 dark:text-sky-300" title={summary} data-testid="settings-summary">
          {summary}
        </span>
      )}
    </div>
  );
}

/** Tag / group selector of a rule: which workspace tab it is filed under. */
function WorkspaceSelect({ flow, workspaces, onChange, className }: { flow: Flow; workspaces: string[]; onChange: (flow: Flow) => void; className?: string }) {
  const current = workspaceOf(flow);
  const options = workspaces.includes(current) ? workspaces : [...workspaces, current];
  return (
    <label className={cn("nodrag flex min-w-0 items-center gap-1.5 text-[11px] text-muted-foreground", className)} title="Workspace tab this rule is filed under">
      <GitBranch className="h-3 w-3 shrink-0" aria-hidden />
      <span className="sr-only">Workspace of this rule</span>
      <select aria-label="Workspace of this rule" value={current} onChange={(e) => onChange({ ...flow, workspace: e.target.value })} className="h-6 min-w-0 max-w-[150px] rounded-md border border-border bg-background px-1.5 text-[11px] text-foreground">
        {options.map((w) => (
          <option key={w} value={w}>
            {w}
          </option>
        ))}
      </select>
    </label>
  );
}

/** A server of a rule that cannot serve (all of) what the rule applies to: the engine skips it for those requests. */
function ScopeWarning({ reason, className }: { reason: string; className?: string }) {
  if (!reason) return null;
  return (
    <p role="note" data-testid="scope-warning" className={cn("flex items-start gap-1.5 rounded-md border border-amber-500/40 bg-amber-500/10 px-2 py-1.5 text-[11px] leading-snug text-amber-700 dark:text-amber-300", className)}>
      <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden />
      <span>{reason}</span>
    </p>
  );
}

/** A server in a block's picker: its capability icons, greyed out (with the reason) when it cannot serve any of
 * what the rule applies to. The server already picked stays selectable, so a rule is never changed behind its back. */
function ServerItem({ backend, flow, current, taken }: { backend: Backend; flow: Flow; current: number | null; taken?: boolean }) {
  const fit = scopeFit(backend, flow.appliesTo);
  const greyed = fit.fit === "none";
  const why = greyed ? scopeFitReason(backend.name, fit) : "";
  return (
    <SelectItem
      value={String(backend.id)}
      disabled={(greyed || taken) && backend.id !== current}
      data-testid={`server-option-${backend.id}`}
      aria-describedby={`server-caps-${flow.key}-${backend.id}`}
      description={
        <span id={`server-caps-${flow.key}-${backend.id}`} className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
          <CapabilityIcons capabilities={capabilitiesOf(backend)} srLabel="Serves: " className="text-muted-foreground" />
          {why && <span className="text-[10px] text-amber-600 dark:text-amber-400">{why}</span>}
        </span>
      }
    >
      <span className="flex items-center gap-2">
        <StatusDot status={backend.status} wolEnabled={backend.wol_enabled} />
        {backend.name}
        {backend.wol_enabled ? <Zap className="h-3 w-3 text-amber-600 dark:text-amber-400" /> : null}
      </span>
    </SelectItem>
  );
}

/** Request types as small chips (icon + name), read only. */
function TypeList({ capabilities, testId }: { capabilities: Capability[]; testId?: string }) {
  return (
    <span className="flex flex-wrap gap-1" data-testid={testId}>
      {requestTypeParts(capabilities).map((part) => (
        <span key={part.label} className="inline-flex items-center gap-1 rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 text-[10px] text-emerald-700 dark:text-emerald-300">
          <span aria-hidden>{part.icon}</span>
          {part.label}
        </span>
      ))}
    </span>
  );
}

/**
 * "Handles" of a card (the first block after a trigger): what goes down its cable, read only. A type another card of
 * the trigger can serve too gets a chip that decides which of them handles it (pressed: this one; clicking moves it
 * to the other card). Switching a type on or off is done on the trigger. Two cards for one request type (or a card
 * with a server that handles nothing) are a conflict: the card says so and the rules cannot be saved until then.
 */
function HandlesChips({ flow, handles, onMove }: { flow: Flow; handles: CardHandles; onMove?: (flow: Flow, capability: Capability) => void }) {
  const { shared, owner, conflict } = handles;
  const on = new Set(handles.handles);
  return (
    <div className="nodrag grid gap-1 rounded-md border border-border/60 px-2 py-1.5" data-testid="card-handles">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px]">
        <span className="font-medium text-foreground">Handles</span>
        {handles.handles.length ? (
          <TypeList capabilities={handles.handles} testId="card-handles-list" />
        ) : (
          <span className="text-[10px] text-muted-foreground" data-testid="card-handles-empty">
            {handles.serves.length ? "nothing: switched off on the trigger, or handled by another card" : "nothing yet: pick a server"}
          </span>
        )}
      </div>
      {shared.length > 0 && onMove && (
        <div className="grid gap-1">
          <span className="text-[10px] text-muted-foreground">Another card serves these too: which card handles each?</span>
          <div className="flex flex-wrap gap-1" role="group" aria-label="Request types another card can serve too">
            {shared.map((c) => {
              const pressed = on.has(c);
              const by = owner[c];
              const off = !pressed && !by;
              return (
                <button
                  key={c}
                  type="button"
                  aria-pressed={pressed}
                  disabled={off}
                  title={off ? `${CAPABILITY_META[c].label} is switched off in the trigger's Request types: switch it on there first.` : pressed ? `This card handles ${CAPABILITY_META[c].label}: click to hand it to the other card` : `Handled by the ${by} card: click to handle it here`}
                  onClick={() => onMove(flow, c)}
                  className={cn(
                    "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] transition-colors disabled:cursor-not-allowed disabled:opacity-60",
                    pressed ? "border-emerald-500/60 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" : "border-dashed border-border text-muted-foreground enabled:hover:text-foreground",
                  )}
                  data-testid={`handles-${c}`}
                >
                  <span aria-hidden>{CAPABILITY_META[c].icon}</span>
                  {CAPABILITY_META[c].label}
                  {by && <span className="text-muted-foreground">· {by}</span>}
                </button>
              );
            })}
          </div>
        </div>
      )}
      {conflict && (
        <p role="alert" className="flex items-start gap-1 text-[10px] leading-snug text-red-600 dark:text-red-400" data-testid="card-conflict">
          <AlertTriangle className="mt-px h-3 w-3 shrink-0" aria-hidden />
          {conflict}
        </p>
      )}
    </div>
  );
}

/**
 * The trigger's "Request types": only what its wired cards' servers serve, every one switched on until the user
 * switches it off (then requests of that type for this name follow the * rule or Smart Auto-Routing). Without a server
 * wired there is nothing to choose yet. Types stored on a card whose servers cannot serve them are listed apart, in
 * amber, with Remove: they are never compiled, so the next save leaves them out.
 */
function RequestTypesChips({ flow, types, onChange, onRemoveStale }: { flow: Flow; types: TriggerTypes; onChange: (capabilities: Capability[], on: boolean) => void; onRemoveStale: () => void }) {
  const label = `trigger-types-${flow.key}`;
  const shown = REQUEST_TYPES.filter((t) => t.capabilities.some((c) => types.offered.includes(c)));
  const chip = (pressed: boolean | "mixed") =>
    cn(
      "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] transition-colors",
      pressed === true ? "border-cyan-500/60 bg-cyan-500/15 text-cyan-700 dark:text-cyan-300" : pressed === "mixed" ? "border-dashed border-cyan-500/60 bg-cyan-500/5 text-cyan-700 dark:text-cyan-300" : "border-dashed border-border text-muted-foreground hover:text-foreground",
    );
  const unserved = types.stale.filter((s) => !s.served);
  const elsewhere = types.stale.filter((s) => s.served);
  return (
    <div className="nodrag grid gap-1" data-testid="trigger-request-types">
      <span id={label} className="text-xs text-foreground">
        Request types:
      </span>
      {shown.length ? (
        <div className="flex flex-wrap gap-1" role="group" aria-labelledby={label}>
          {shown.map((t) => {
            const offered = t.capabilities.filter((c) => types.offered.includes(c));
            const state = requestTypeState(types.enabled, t.id, types.offered);
            const mixed = state === "mixed" ? `${offered.filter((c) => types.enabled.includes(c)).map((c) => CAPABILITY_META[c].label).join(", ")} only: click to switch on ${t.label}` : undefined;
            return (
              <button
                key={t.id}
                type="button"
                aria-pressed={state}
                title={mixed ?? `${state ? "Switch off" : "Switch on"} ${t.label} (${offered.map((c) => CAPABILITY_META[c].endpoints).join(", ")})`}
                onClick={() => onChange(offered, state !== true)}
                className={chip(state)}
                data-testid={`request-type-${t.id}`}
              >
                <span aria-hidden>{t.icon}</span>
                {t.label}
              </button>
            );
          })}
        </div>
      ) : (
        <p className="text-[11px] text-muted-foreground" data-testid="trigger-types-hint">
          {types.wired ? "Pick a server to choose request types" : "Wire a server to choose request types"}
        </p>
      )}
      {types.stale.length > 0 && (
        <div role="note" className="flex items-start gap-1.5 rounded-md border border-amber-500/40 bg-amber-500/10 px-2 py-1.5 text-[11px] leading-snug text-amber-700 dark:text-amber-300" data-testid="trigger-types-stale">
          <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden />
          <span className="min-w-0 flex-1">
            {unserved.length > 0 && <span className="block">{requestTypesLabel(unserved.map((s) => s.type))}: not served by any wired server</span>}
            {elsewhere.map((s) => (
              <span key={s.type} className="block">
                {CAPABILITY_META[s.type].label}: not served by the {s.cards.join(", ")} {s.cards.length === 1 ? "card's" : "cards'"} servers
              </span>
            ))}
            <span className="block text-[10px] opacity-80">Never saved with the rule: saving leaves {types.stale.length === 1 ? "it" : "them"} out.</span>
          </span>
          <Button type="button" variant="ghost" size="sm" className="h-6 shrink-0 px-1.5 text-[10px] text-amber-700 dark:text-amber-300" onClick={onRemoveStale} aria-label="Remove request types no wired server serves" data-testid="trigger-types-remove">
            Remove
          </Button>
        </div>
      )}
    </div>
  );
}

function TriggerNodeComponent({ id, data }: NodeProps<TriggerNode>) {
  const { flow, backends, allModels, active, dirty, workspaces, sim, onChange, onRemoveFlow, cardCount = 1, selection, types, onRequestTypes, onRemoveStale } = data;
  // the models, voices and classifiers of servers that serve what the trigger routes, grouped by request type
  const suggestions = useMemo(() => modelSuggestions(backends, selection, allModels.filter((m) => m !== CATCH_ALL)), [backends, selection, allModels]);
  const options = useMemo(() => [CATCH_ALL, ...suggestions.options], [suggestions]);
  const testing = useWireFrom(id, true);
  const testDot: React.CSSProperties = { ...handleStyle(TEST_COLOR), top: PORT_ROW_TOP };
  return (
    <div className="relative">
      {/* input port: drag the Test Request block's "Send Test ➔" here */}
      <Handle id="test" type="target" position={Position.Left} style={testing ? targetGlow(testDot, TEST_COLOR) : testDot} data-connect-target={testing || undefined} />
      <Frame
        accent="border-cyan-500/50 text-cyan-600 dark:text-cyan-300"
        active={active}
        sim={sim}
        title="Incoming Model Request"
        step={1}
        kind="Trigger"
        icon={Play}
        badge={dirty ? <Badge variant="warning">unsaved</Badge> : flow.routeId === null ? <Badge variant="info">new</Badge> : !flow.enabled ? <Badge variant="muted">disabled</Badge> : null}
        onRemove={() => onRemoveFlow(flow)}
        removeLabel={cardCount > 1 ? (flow.routeId === null ? "Discard these rules" : "Delete the rules of this name") : flow.routeId === null ? "Discard this rule" : "Delete this rule"}
      >
        <div className="flex">
          <PortLabel className="border-indigo-400/50 text-indigo-500 dark:text-indigo-300" title="Input port: wire a Test Request block here to try this flow">⬅ Test Input</PortLabel>
        </div>
        <label className="text-xs text-foreground" htmlFor={`trigger-${flow.key}`}>
          When a client asks for:
        </label>
        <ModelCombobox id={`trigger-${flow.key}`} value={flow.model} onChange={(v) => onChange({ ...flow, model: v })} options={options} groups={suggestions.groups} tags={suggestions.tags} labels={{ [CATCH_ALL]: CATCH_ALL_LABEL }} placeholder="Pick Any Model (*) or a discovered model, or type your own alias" aria-label="Requested model" />
        {flow.model.trim() === CATCH_ALL && <p className="text-[11px] text-cyan-600 dark:text-cyan-300">Catch-all: every request without a more specific rule follows this flow. The requested name is passed through to the server.</p>}
        {onRequestTypes && types && <RequestTypesChips flow={flow} types={types} onChange={(capabilities, on) => onRequestTypes(flow, capabilities, on)} onRemoveStale={() => onRemoveStale?.(flow)} />}
        {cardCount > 1 && (
          <p className="text-[11px] leading-snug text-muted-foreground" data-testid="trigger-cards">
            {cardCount} cards: each request type goes through the card that handles it.
          </p>
        )}
        <div className="flex items-center justify-between gap-2">
          <WorkspaceSelect flow={flow} workspaces={workspaces} onChange={onChange} />
          <PortLabel className="border-cyan-500/50 text-cyan-600 dark:text-cyan-500" title="Output port: drag it onto a Route to Server, Race, Load Balancer or Group block; a second block becomes a second card, for other request types">Route to ➔</PortLabel>
        </div>
      </Frame>
      <Handle id="out" type="source" position={Position.Right} style={{ ...handleStyle("#22d3ee"), top: "auto", bottom: 20 }} />
    </div>
  );
}

/** "Model on Server" suggestions: the server's names when it serves what its card handles (`handled`, from
 * cardRequestTypes: a card for every other type does not get what the other cards handle), grouped and tagged by
 * request type. */
function serverPickerProps(backend: Backend | undefined, handled: Capability[] | null) {
  const s = serverSuggestions(backend, handled);
  return { options: s.options, groups: s.groups, tags: s.tags };
}

function ServerNodeComponent({ id, data }: NodeProps<ServerNode>) {
  const { flow, step, slot, backends, active, sim, onChange, onTune, sharedWith, handles, onMoveType, onConvert, handled } = data;
  const backend = step.backend_id !== null ? backends.find((b) => b.id === step.backend_id) : undefined;
  const patch = (p: Partial<FlowStep>) => onChange(updateStep(flow, step.key, p));
  const slotBadge = sharedWith?.length ? (
    <Badge variant="success" title={`Also used by: ${sharedWith.join(", ")}`} data-testid="shared-badge">
      shared · {sharedWith.length + 1} rules
    </Badge>
  ) :
    flow.standalone && slot === "primary" ? <Badge variant="warning" title="Drag the Route to ➔ port of an Incoming Model Request block onto this block">no trigger yet</Badge> : slot === "primary" ? <Badge variant="success">target</Badge> : slot === "fallback" ? <Badge variant="warning">fallback</Badge> : slot === "race" ? <Badge variant="violet">race candidate</Badge> : <Badge variant="destructive">not connected</Badge>;
  const timeout = flow.timeout ?? null;
  const unavailableConnectable = slot === "primary" && flow.kind === "direct" && timeout?.placement !== "gate";
  const intoTimeout = slot === "primary" && timeout?.placement === "chain";
  // The inline timeout: a primary whose failure port leads straight to a backup (no Timeout block in between).
  const inlineTimeout = slot === "primary" && flow.kind === "direct" && Boolean(flow.fallback) && !timeout;
  const requested = flow.model.trim();
  return (
    <div className="relative">
      <InputHandle nodeId={id} />
      <Frame accent={cn("border-emerald-500/50 text-emerald-600 dark:text-emerald-300", slot === "loose" && "border-dashed")} active={active} sim={sim} conflict={Boolean(handles?.conflict)} title="Route to Server" step={2} kind="Action" icon={Server} badge={slotBadge} onRemove={() => onChange(removeStep(flow, step.key))}>
        <label className="text-xs text-foreground">Use Server:</label>
        <Select value={step.backend_id === null ? "" : String(step.backend_id)} onValueChange={(v) => patch({ backend_id: Number(v), upstream_model: "" })}>
          <SelectTrigger className="nodrag h-8 text-xs" aria-label="Server">
            <SelectValue placeholder="Pick a server" />
          </SelectTrigger>
          <SelectContent>
            {backends.map((b) => (
              <ServerItem key={b.id} backend={b} flow={flow} current={step.backend_id} />
            ))}
          </SelectContent>
        </Select>
        {backend && !handles && <CapabilityIcons capabilities={capabilitiesOf(backend)} srLabel="Serves: " className="-mt-1 text-muted-foreground" />}
        {handles && <HandlesChips flow={flow} handles={handles} onMove={onMoveType} />}
        <ScopeWarning reason={scopeFitReason(backend?.name ?? "", scopeFit(backend, flow.appliesTo))} />
        <label className="text-xs text-foreground">Model on Server:</label>
        <div className="flex items-center gap-2">
          {backend && <Avatar url={backend.avatar_url} label={`${backend.name} avatar`} fallback={<ProviderIcon provider={backend.provider_type} className="h-6 w-6 shrink-0 text-[10px]" />} className="h-6 w-6 rounded-md" />}
          <ModelCombobox className="min-w-0 flex-1" value={step.upstream_model} onChange={(v) => patch({ upstream_model: v })} {...serverPickerProps(backend, handled)} emptyOptionLabel="Same as requested" placeholder={requested && requested !== CATCH_ALL ? `Same as requested (${requested})` : "Same as requested"} aria-label="Model on this server" />
        </div>
        <label className={cn("nodrag flex items-center justify-between gap-2 rounded-md border border-border/60 px-2 py-1.5 text-xs", !backend?.wol_enabled && "opacity-60")} title={backend && !backend.wol_enabled ? `${backend.name} has no Wake-on-LAN configured (Backends → Edit)` : undefined}>
          <span className="flex items-center gap-1.5">
            <Zap className="h-3 w-3 text-amber-600 dark:text-amber-400" /> Wake server via WoL if sleeping
          </span>
          <Switch checked={step.wake} disabled={!backend?.wol_enabled} onCheckedChange={(v) => patch({ wake: Boolean(v) })} aria-label="Wake server via WoL if sleeping" className="scale-90" />
        </label>
        {inlineTimeout && (
          <label className="nodrag flex items-center justify-between gap-2 rounded-md border border-amber-500/40 bg-amber-500/5 px-2 py-1.5 text-xs" title="Fail over to the backup when this server has not started answering within this many seconds">
            <span className="flex items-center gap-1.5">
              <Timer className="h-3 w-3 text-amber-600 dark:text-amber-500" /> Timeout (seconds)
            </span>
            <input type="number" min={0.5} step={0.5} inputMode="decimal" value={step.timeoutSeconds ?? ""} placeholder="off" onChange={(e) => patch({ timeoutSeconds: e.target.value === "" ? null : Number(e.target.value) })} aria-label="Timeout (seconds)" className="h-6 w-20 rounded-md border border-input bg-background px-1.5 text-right font-mono text-xs text-foreground" />
          </label>
        )}
        <AdvancedSettingsButton settings={step.settings} label="Advanced settings" onClick={() => onTune(flow, step.key)} />
        {handles && onConvert && flow.kind === "direct" && (
          <div className="nodrag flex flex-wrap gap-1" data-testid="card-convert">
            <Button type="button" variant="ghost" size="sm" className="h-6 px-1.5 text-[10px] text-violet-600 dark:text-violet-300" title="Put a Race block in front of this server and add a second server to race it" onClick={() => onConvert(flow, "race")}>
              <Trophy className="h-3 w-3" /> Race with…
            </Button>
            <Button type="button" variant="ghost" size="sm" className="h-6 px-1.5 text-[10px] text-teal-600 dark:text-teal-300" title="Put a Load Balancer block in front of this server and add a second backend" onClick={() => onConvert(flow, "balancer")}>
              <Scale className="h-3 w-3" /> Load-balance with…
            </Button>
          </div>
        )}
        <div className="flex items-center justify-between">
          <span className="text-[10px] text-muted-foreground">{flow.standalone && slot === "primary" ? "drag a trigger's Route to ➔ here" : slot === "loose" ? "drag a wire here" : slot === "primary" && timeout?.placement === "gate" ? "the Timeout block decides when to switch" : ""}</span>
          {slot === "race" ? null : unavailableConnectable ? <PortLabel className="border-amber-500/50 text-amber-600 dark:text-amber-500" title="Drag this port to another Route to Server block (fallback) or into a Timeout Switch block">{intoTimeout || inlineTimeout ? "If Offline / Timeout ➔" : "If Offline / Fails ➔"}</PortLabel> : <PortLabel className="border-border text-muted-foreground">error if offline</PortLabel>}
        </div>
      </Frame>
      {slot !== "race" && <Handle id="unavailable" type="source" position={Position.Right} isConnectable={unavailableConnectable} style={{ ...handleStyle(unavailableConnectable ? "#fbbf24" : "hsl(var(--muted))"), top: "auto", bottom: 20 }} />}
    </div>
  );
}

function RaceNodeComponent({ id, data }: NodeProps<RaceNode>) {
  const { flow, active, sim, onChange, handles, onMoveType } = data;
  return (
    <div className="relative">
      <InputHandle nodeId={id} />
      <Frame accent="border-violet-500/50 text-violet-600 dark:text-violet-300" active={active} sim={sim} conflict={Boolean(handles?.conflict)} title="Race Multiple Servers" step={3} kind="Fastest Wins" icon={Trophy} badge={flow.standalone ? <Badge variant="warning" title="Drag the Route to ➔ port of an Incoming Model Request block onto this block">no trigger yet</Badge> : <Badge variant="violet">{flow.race.length} connected</Badge>} onRemove={() => onChange(removeRaceBlock(flow))}>
        <p className="text-xs text-muted-foreground">Connect 2 or more Route to Server blocks to the right. Every server gets the request at the same time; the winner answers, the others are cancelled.</p>
        <p className="text-[11px] leading-snug text-violet-700 dark:text-violet-300" data-testid="race-balances-media">Speech, image, video and classification requests are not raced: the race acts as a load balancer for them and one server (the least busy) answers.</p>
        {handles && <HandlesChips flow={flow} handles={handles} onMove={onMoveType} />}
        <label className="nodrag grid gap-1 text-xs text-foreground">
          <span className="font-medium">Win Condition</span>
          <select aria-label="Win condition" value={flow.raceStrategy ?? "complete"} onChange={(e) => onChange({ ...flow, raceStrategy: e.target.value as RaceStrategy })} className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground">
            {RACE_STRATEGIES.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
          <span className="text-[10px] leading-snug text-muted-foreground">{RACE_STRATEGIES.find((o) => o.value === (flow.raceStrategy ?? "complete"))?.hint}</span>
        </label>
        {flow.race.length < 2 && <Badge variant="warning">connect 2+ Route to Server blocks</Badge>}
        <div className="flex items-center justify-between">
          <PortLabel className="border-amber-500/50 text-amber-600 dark:text-amber-500" title="Bottom port: fallback when no race candidate is available">If none available ➔</PortLabel>
          <PortLabel className="border-violet-500/50 text-violet-600 dark:text-violet-500">Race ➔</PortLabel>
        </div>
      </Frame>
      <Handle id="out" type="source" position={Position.Right} style={{ ...handleStyle("#a78bfa"), top: "auto", bottom: 20 }} />
      <Handle id="unavailable" type="source" position={Position.Bottom} style={{ ...handleStyle("#fbbf24"), left: 28 }} />
    </div>
  );
}

/**
 * Group: a lightweight container of the servers that can serve one model, edited right inside the block. The gateway
 * sends each request to the member with the lowest current load and the best recent responsiveness (fastest first
 * token, shortest queue) that hosts the requested model; if it fails the next best one answers. Folds away to a
 * one-line summary.
 */
function GroupNodeComponent({ id, data }: NodeProps<GroupNode>) {
  const { flow, backends, active, sim, onChange, onTune, handles, onMoveType, handled } = data;
  const group = flow.group;
  if (!group) return null;
  const collapsed = Boolean(group.collapsed);
  const requested = flow.model.trim();
  const named = group.members.map((m) => backends.find((b) => b.id === m.backend_id)?.name).filter((n): n is string => Boolean(n));
  const wired = flow.kind === "group";
  const badge = flow.standalone ? <Badge variant="warning" title="Drag the Route to ➔ port of an Incoming Model Request block onto this block">no trigger yet</Badge> : !wired ? <Badge variant="destructive">not connected</Badge> : <Badge variant="violet">{group.members.length} server{group.members.length === 1 ? "" : "s"}</Badge>;
  return (
    <div className="relative" data-testid="group-node">
      <InputHandle nodeId={id} />
      <Frame accent="border-purple-500/60 text-purple-600 dark:text-purple-300" active={active} sim={sim} conflict={Boolean(handles?.conflict)} title="Group (Backup Servers)" step={6} kind="Least busy wins" icon={Boxes} badge={badge} onRemove={() => onChange(removeGroupBlock(flow))} removeLabel="Remove Group block">
        <button type="button" className="nodrag flex min-w-0 items-center gap-1.5 text-left text-xs font-medium text-foreground" aria-expanded={!collapsed} aria-label={collapsed ? "Expand group" : "Collapse group"} onClick={() => onChange(updateGroup(flow, { collapsed: !collapsed }))}>
          <ChevronRight className={cn("h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform", !collapsed && "rotate-90")} />
          {collapsed ? <span className="min-w-0 truncate" data-testid="group-summary">{named.length ? named.join(" · ") : "no servers yet"}</span> : <span>Servers in this group</span>}
        </button>
        {handles && <HandlesChips flow={flow} handles={handles} onMove={onMoveType} />}
        {!collapsed && (
          <>
            <p className="text-[11px] leading-snug text-muted-foreground">Each request goes to the least busy, most responsive server hosting the model (fewest requests in flight, fastest recent first token). Busy or failing servers hand over to the next one.</p>
            <ul className="grid gap-2" aria-label="Group servers">
              {group.members.map((m, i) => {
                const backend = m.backend_id !== null ? backends.find((b) => b.id === m.backend_id) : undefined;
                const missing = modelMissingOnServer(backend, m.upstream_model, requested);
                return (
                  <li key={m.key} className="grid gap-1.5 rounded-lg border border-purple-500/30 bg-purple-500/5 p-2" data-testid="group-member">
                    <div className="flex items-center gap-1.5">
                      <span className="w-4 shrink-0 text-center font-mono text-[10px] text-muted-foreground">{i + 1}</span>
                      <Select value={m.backend_id === null ? "" : String(m.backend_id)} onValueChange={(v) => onChange(updateGroupMember(flow, m.key, { backend_id: Number(v), upstream_model: "" }))}>
                        <SelectTrigger className="nodrag h-7 min-w-0 flex-1 text-xs" aria-label={`Group server ${i + 1}`}>
                          <SelectValue placeholder="Pick a server" />
                        </SelectTrigger>
                        <SelectContent>
                          {backends.map((b) => (
                            <ServerItem key={b.id} backend={b} flow={flow} current={m.backend_id} taken={group.members.some((o) => o.backend_id === b.id)} />
                          ))}
                        </SelectContent>
                      </Select>
                      <button type="button" className="nodrag rounded p-1 text-muted-foreground hover:bg-red-500/10 hover:text-red-500" aria-label={`Remove group server ${i + 1}`} onClick={() => onChange(removeGroupMember(flow, m.key))}>
                        <X className="h-3.5 w-3.5" />
                      </button>
                    </div>
                    <div className="flex items-center gap-1.5 pl-5">
                      <ModelCombobox className="min-w-0 flex-1" value={m.upstream_model} onChange={(v) => onChange(updateGroupMember(flow, m.key, { upstream_model: v }))} {...serverPickerProps(backend, handled)} emptyOptionLabel="Same as requested" placeholder={requested && requested !== CATCH_ALL ? `Same as requested (${requested})` : "Same as requested"} aria-label={`Model on group server ${i + 1}`} />
                      <span title={backend?.wol_enabled ? "Wake this server via WoL when no group server is online" : "No Wake-on-LAN on this server"} className={cn("flex items-center", !backend?.wol_enabled && "opacity-50")}>
                        <Zap className="h-3 w-3 text-amber-600 dark:text-amber-400" />
                        <Switch checked={m.wake} disabled={!backend?.wol_enabled} onCheckedChange={(v) => onChange(updateGroupMember(flow, m.key, { wake: Boolean(v) }))} aria-label={`Wake group server ${i + 1} via WoL`} className="scale-75" />
                      </span>
                    </div>
                    <AdvancedSettingsButton className="pl-5" settings={m.settings} label={`Advanced settings for group server ${i + 1}`} onClick={() => onTune(flow, m.key)} />
                    {missing && <ModelMissingHint className="ml-5 justify-self-start" server={backend?.name} model={m.upstream_model.trim() || requested} />}
                    <ScopeWarning className="ml-5" reason={scopeFitReason(backend?.name ?? "", scopeFit(backend, flow.appliesTo))} />
                  </li>
                );
              })}
            </ul>
            <Button type="button" variant="outline" size="sm" className="nodrag h-7 border-dashed text-xs" onClick={() => onChange(addGroupMember(flow))}>
              <Plus className="h-3.5 w-3.5" /> Add server
            </Button>
          </>
        )}
        <div className="flex items-center justify-between">
          <span className="text-[10px] text-muted-foreground">{flow.standalone ? "drag a trigger's Route to ➔ here" : ""}</span>
          <PortLabel className="border-amber-500/50 text-amber-600 dark:text-amber-500" title="Backup server when every group server is busy, offline or failing">If All Busy / Offline ➔</PortLabel>
        </div>
      </Frame>
      <Handle id="unavailable" type="source" position={Position.Right} isConnectable={wired} style={{ ...handleStyle(wired ? "#fbbf24" : "hsl(var(--muted))"), top: "auto", bottom: 20 }} />
    </div>
  );
}

/**
 * Load Balancer (7th block): an action block between an Incoming Model Request (input port on the left) and any
 * number of Route to Server blocks wired to its BACKENDS ➔ port. The backend with the fewest requests in flight,
 * fastest recent first token and lowest ping answers; the others take over if it fails.
 */
function BalancerNodeComponent({ id, data }: NodeProps<BalancerNode>) {
  const { flow, backends, active, sim, onChange, handles, onMoveType } = data;
  const members = flow.race.map((s) => backends.find((b) => b.id === s.backend_id));
  const named = members.map((b) => b?.name ?? "pick a server");
  const gaps = members.map((b) => scopeFitReason(b?.name ?? "", scopeFit(b, flow.appliesTo))).filter(Boolean);
  const badge = flow.standalone ? (
    <Badge variant="warning" title="Drag the Route to ➔ port of an Incoming Model Request block onto this block">no trigger yet</Badge>
  ) : (
    <Badge variant="info">
      {flow.race.length} backend{flow.race.length === 1 ? "" : "s"}
    </Badge>
  );
  return (
    <div className="relative" data-testid="balancer-node">
      <InputHandle nodeId={id} />
      <Frame accent="border-teal-500/60 text-teal-600 dark:text-teal-300" active={active} sim={sim} conflict={Boolean(handles?.conflict)} title="Load Balancer" step={7} kind="Least busy wins" icon={Scale} badge={badge} onRemove={() => onChange(removeBalancerBlock(flow))} removeLabel="Remove Load Balancer block">
        <p className="text-xs text-muted-foreground">Wire any number of Route to Server blocks into BACKENDS ➔. Each request goes to the backend with the fewest requests in flight, then the fastest recent first token, then the lowest ping; the others take over if it fails.</p>
        {named.length > 0 ? (
          <ul className="flex flex-wrap gap-1" aria-label="Load balancer backends">
            {named.map((name, i) => (
              <li key={`${flow.race[i].key}`} className="flex max-w-full items-center gap-1 truncate rounded-full border border-teal-500/50 bg-teal-500/10 px-2 py-0.5 font-mono text-[11px] text-teal-700 dark:text-teal-300" title={name}>
                <span className="truncate">{name}</span>
                {members[i] && <CapabilityIcons capabilities={capabilitiesOf(members[i]!)} />}
              </li>
            ))}
          </ul>
        ) : (
          <Badge variant="warning">wire 1+ Route to Server blocks</Badge>
        )}
        {handles && <HandlesChips flow={flow} handles={handles} onMove={onMoveType} />}
        {gaps.map((reason) => (
          <ScopeWarning key={reason} reason={reason} />
        ))}
        <div className="flex justify-end">
          <PortLabel className="border-teal-500/50 text-teal-600 dark:text-teal-400" title="Drag onto each Route to Server block that should share the load (any number)">BACKENDS ➔</PortLabel>
        </div>
      </Frame>
      <Handle id="out" type="source" position={Position.Right} style={{ ...handleStyle("#2dd4bf"), top: "auto", bottom: 20 }} />
    </div>
  );
}

/**
 * Timeout Switch: "if server 1 does not respond within X seconds, cancel it and connect to server 2".
 * Gate wiring (trigger ➔ here): Try Primary ➔ server 1, If No Response ➔ server 2. Chain wiring (server 1's
 * If Offline / Timeout ➔ here): only the If No Response ➔ port is used.
 */
function TimeoutNodeComponent({ id, data }: NodeProps<TimeoutNode>) {
  const { flow, active, sim, onChange, handles, onMoveType } = data;
  const timeout = flow.timeout;
  if (!timeout) return null;
  const gate = timeout.placement === "gate";
  const badge = flow.standalone ? <Badge variant="warning" title="Drag the Route to ➔ port of an Incoming Model Request block onto this block">no trigger yet</Badge> : timeout.placement === "loose" ? <Badge variant="destructive">not connected</Badge> : <Badge variant="warning">{gate ? "switch" : "after server 1"}</Badge>;
  return (
    <div className="relative" data-testid="timeout-node">
      <InputHandle nodeId={id} />
      <Frame accent="border-amber-500/60 text-amber-600 dark:text-amber-300" active={active} sim={sim} conflict={Boolean(handles?.conflict)} title="Timeout Switch" step={5} kind="If Slow ➔ Reroute" icon={Timer} badge={badge} onRemove={() => onChange(removeTimeoutBlock(flow))} removeLabel="Remove Timeout block">
        <p className="text-xs text-muted-foreground">Connect to server 1. If it does not respond within the time below, cancel it and connect to server 2 instead.</p>
        {handles && <HandlesChips flow={flow} handles={handles} onMove={onMoveType} />}
        <label className="nodrag flex items-center justify-between gap-2 rounded-md border border-amber-500/40 bg-amber-500/5 px-2 py-1.5 text-xs text-foreground">
          <span>No response within</span>
          <span className="flex items-center gap-1">
            <input type="number" min={0.5} step={0.5} inputMode="decimal" value={Number.isFinite(timeout.seconds) ? timeout.seconds : ""} onChange={(e) => onChange(updateTimeout(flow, { seconds: e.target.value === "" ? Number.NaN : Number(e.target.value) }))} aria-label="Timeout seconds" className="h-7 w-16 rounded-md border border-input bg-background px-1.5 text-right font-mono text-sm text-foreground" />
            <span className="text-muted-foreground">sec</span>
          </span>
        </label>
        <div className="grid justify-items-end gap-2">
          {timeout.placement !== "chain" && <PortLabel className="border-emerald-500/50 text-emerald-600 dark:text-emerald-500" title="Drag onto the Route to Server block to try first">Try Primary ➔</PortLabel>}
          <PortLabel className="border-amber-500/50 text-amber-600 dark:text-amber-500" title="Drag onto the backup Route to Server block">If No Response in {Number.isFinite(timeout.seconds) ? timeout.seconds : "X"} sec ➔</PortLabel>
        </div>
      </Frame>
      {timeout.placement !== "chain" && <Handle id="primary" type="source" position={Position.Right} isConnectable={timeout.placement === "gate"} style={{ ...handleStyle("#34d399"), top: "auto", bottom: 52 }} />}
      <Handle id="slow" type="source" position={Position.Right} isConnectable={timeout.placement !== "loose"} style={{ ...handleStyle("#fbbf24"), top: "auto", bottom: 20 }} />
    </div>
  );
}

/** The default rule, Smart Auto-Routing, as a card: deletable like any rule (restored from the page banner). */
function AutoNodeComponent({ data }: NodeProps<AutoNode>) {
  const { models, servers, onDelete } = data;
  return (
    <div className="relative" data-testid="auto-routing-node">
      <Frame accent="border-sky-500/50 text-sky-600 dark:text-sky-300" active={false} title="Smart Auto-Routing" step="★" kind="Default rule" icon={Sparkles} onRemove={onDelete} removeLabel="Delete the Smart Auto-Routing rule" width={NODE_W + 140}>
        <div className="grid gap-2 text-xs text-foreground">
          <div className="rounded-md border border-cyan-500/40 bg-cyan-500/5 px-2.5 py-1.5">
            <div className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Trigger</div>
            <div className="font-mono">* (Any Discovered Model — Smart Auto-Route)</div>
          </div>
          <div className="text-center text-sky-600 dark:text-sky-500">➔</div>
          <div className="rounded-md border border-emerald-500/40 bg-emerald-500/5 px-2.5 py-1.5">
            <div className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Action</div>
            <div>Auto-Route Pool (Lowest-Latency Online Server Hosting Model)</div>
          </div>
          <p className="text-[11px] text-muted-foreground">
            Covers {models} discovered model{models === 1 ? "" : "s"} on {servers} server{servers === 1 ? "" : "s"} that have no rule of their own. Delete it for strict explicit-only routing.
          </p>
        </div>
      </Frame>
    </div>
  );
}

const WIRE_STYLE: Record<WireKind, { stroke: string; dash?: string }> = {
  "trigger->primary": { stroke: "#22d3ee" },
  "trigger->timeout": { stroke: "#22d3ee" },
  "timeout->primary": { stroke: "#34d399" },
  "primary->timeout": { stroke: "#fbbf24", dash: "7 5" },
  "timeout->fallback": { stroke: "#f59e0b", dash: "7 5" },
  "trigger->race": { stroke: "#a78bfa" },
  "race->target": { stroke: "#a78bfa" },
  "primary->fallback": { stroke: "#fbbf24", dash: "7 5" },
  "race->fallback": { stroke: "#fbbf24", dash: "7 5" },
  "trigger->group": { stroke: "#c084fc" },
  "group->fallback": { stroke: "#fbbf24", dash: "7 5" },
  "trigger->balancer": { stroke: "#2dd4bf" },
  "balancer->backend": { stroke: "#2dd4bf" },
  test: { stroke: TEST_COLOR },
};

/**
 * A connection wire and nothing else: no label chip is drawn on the canvas (the ports on the blocks already say
 * "Route to ➔" / "If Offline / Fails ➔"; edge labels render underneath the blocks and showed up as a stray dark bar).
 * While a test request runs, the wires on its path glow and carry moving dots.
 */
function WireEdgeComponent({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data, markerEnd, selected }: EdgeProps<WireEdge>) {
  const kind = data?.kind ?? "trigger->primary";
  const style = WIRE_STYLE[kind];
  const sim = data?.sim;
  const stroke = sim ? SIM_COLOR[sim] : style.stroke;
  const moving = sim === "request" || sim === "response" || sim === "fallback";
  const glow = sim && sim !== "done";
  const [path, midX, midY] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, curvature: 0.35 });
  const onDelete = data?.onDelete;
  const handles = data?.handles;
  return (
    <>
      {handles && handles.length > 0 && (
        <EdgeLabelRenderer>
          {/* what goes down this wire to its card, near that card (the × sits on the midpoint) */}
          <span
            className={cn("wire-handles nodrag nopan inline-flex items-center gap-1 rounded-full border bg-card px-1.5 py-0.5 text-[10px] shadow-sm", data?.conflict ? "border-red-500 text-red-600 dark:text-red-400" : "border-cyan-500/60 text-foreground")}
            style={{ position: "absolute", transform: `translate(-50%, -50%) translate(${midX + (targetX - midX) * 0.55}px, ${midY + (targetY - midY) * 0.55}px)`, pointerEvents: "all" }}
            title={data?.summary ?? requestTypesLabel(handles)}
            data-testid="wire-handles"
          >
            {requestTypeParts(handles).map((part) => (
              <span key={part.label} className="inline-flex items-center gap-0.5">
                <span aria-hidden>{part.icon}</span>
                {part.short}
              </span>
            ))}
            <span className="sr-only">: {data?.summary ?? requestTypesLabel(handles)}</span>
          </span>
        </EdgeLabelRenderer>
      )}
      <BaseEdge
        id={id}
        path={path}
        markerEnd={markerEnd}
        interactionWidth={24}
        className={style.dash || moving ? "edge-dash-animated" : undefined}
        style={{ stroke, strokeWidth: glow ? 4 : sim || selected ? 3.2 : 2.4, strokeDasharray: moving ? "10 8" : style.dash, filter: glow || selected ? `drop-shadow(0 0 ${glow ? 8 : 6}px ${stroke})` : undefined, opacity: sim === "failed" ? 0.7 : 1 }}
      />
      {onDelete && (
        <EdgeLabelRenderer>
          {/* quick disconnect: one click on the wire's midpoint removes this connection */}
          <button
            type="button"
            className="wire-delete nodrag nopan"
            style={{ transform: `translate(-50%, -50%) translate(${midX}px, ${midY}px)`, borderColor: stroke, color: stroke }}
            aria-label="Delete connection"
            title="Delete this connection"
            data-testid="wire-delete"
            onClick={(e) => {
              e.stopPropagation();
              onDelete(id);
            }}
          >
            <X className="h-3 w-3" strokeWidth={3} />
          </button>
        </EdgeLabelRenderer>
      )}
      {moving &&
        [0, 1, 2].map((i) => (
          <circle key={`${id}-sim-${i}`} r={3.6} fill={stroke} style={{ filter: `drop-shadow(0 0 5px ${stroke})` }}>
            <animateMotion dur="1.1s" begin={`${i * 0.37}s`} repeatCount="indefinite" path={path} {...(sim === "response" ? { keyPoints: "1;0", keyTimes: "0;1", calcMode: "linear" } : {})} />
          </circle>
        ))}
    </>
  );
}

// ------------------------------------------------------------------ test request (live simulator)
const statusText = (code: number): string => `${code} ${code < 400 ? "OK" : code === 404 ? "Not Found" : code === 403 ? "Forbidden" : code === 429 ? "Too Many Requests" : "Error"}`;

/** Server and upstream model of a run: the final result when there is one, else the latest routing event. */
function routedTo(test: TestRun): { backend: string | null; upstream: string | null } {
  const live = [...test.events].reverse().find((e) => e.type === "STREAM_STARTED" || e.type === "ROUTE_DECISION");
  return { backend: test.result?.backend ?? (typeof live?.backend === "string" ? live.backend : null), upstream: test.result?.upstream_model ?? (typeof live?.upstream_model === "string" ? live.upstream_model : null) };
}

/**
 * Answer text without the `<think>…</think>` blocks some reasoning models write inline; those go to `reasoning`
 * (an unterminated `<think>` while the model is still thinking counts as reasoning too).
 */
export function splitThinking(text: string): { reasoning: string; answer: string } {
  const thoughts: string[] = [];
  let answer = text.replace(/<think>([\s\S]*?)<\/think>/g, (_, inner: string) => {
    thoughts.push(inner.trim());
    return "";
  });
  const open = answer.indexOf("<think>");
  if (open >= 0) {
    thoughts.push(answer.slice(open + 7).trim());
    answer = answer.slice(0, open);
  }
  return { reasoning: thoughts.filter(Boolean).join("\n\n"), answer: answer.replace(/^\s+/, "") };
}

/** Section heading inside the Test Request block. */
function SectionLabel({ children, htmlFor }: { children: React.ReactNode; htmlFor?: string }) {
  const className = "text-[11px] font-semibold uppercase tracking-wider text-muted-foreground";
  return htmlFor ? (
    <label htmlFor={htmlFor} className={className}>
      {children}
    </label>
  ) : (
    <div className={className}>{children}</div>
  );
}

const TEST_SECTIONS_KEY = "rmt-test-sections";

/** Open / closed state of a Test Request section, remembered across blocks and reloads. */
function useSectionOpen(name: string, initial: boolean): [boolean, () => void] {
  const [open, setOpen] = useState<boolean>(() => {
    try {
      const stored = (JSON.parse(window.localStorage.getItem(TEST_SECTIONS_KEY) ?? "{}") as Record<string, unknown>)[name];
      return typeof stored === "boolean" ? stored : initial;
    } catch {
      return initial;
    }
  });
  const toggle = useCallback(() => {
    setOpen((o) => {
      try {
        const all = JSON.parse(window.localStorage.getItem(TEST_SECTIONS_KEY) ?? "{}") as Record<string, unknown>;
        window.localStorage.setItem(TEST_SECTIONS_KEY, JSON.stringify({ ...all, [name]: !o }));
      } catch {
        /* ignore */
      }
      return !o;
    });
  }, [name]);
  return [open, toggle];
}

/** A section of the Test Request result that folds away to a one-line summary, keeping the block compact. */
function Collapsible({ title, summary, open, onToggle, testId, children }: { title: string; summary: React.ReactNode; open: boolean; onToggle: () => void; testId: string; children: React.ReactNode }) {
  return (
    <section className="grid gap-1.5" data-testid={testId} data-open={open}>
      <button type="button" className="nodrag flex w-full min-w-0 items-center gap-1.5 text-left" aria-expanded={open} aria-label={`${open ? "Collapse" : "Expand"} ${title}`} onClick={onToggle}>
        <ChevronRight className={cn("h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} />
        <SectionLabel>{title}</SectionLabel>
        {!open && <span className="ml-auto min-w-0 truncate font-mono text-[11px] text-muted-foreground">{summary}</span>}
      </button>
      {/* mounted only while open: a `hidden` attribute loses to Tailwind's `grid` (display: grid) and never folds */}
      {open && <div className="grid gap-1.5">{children}</div>}
    </section>
  );
}

function Metric({ label, value, testId }: { label: string; value: string; testId: string }) {
  return (
    <div className="min-w-0 rounded-lg border border-border bg-background/60 px-2.5 py-2" data-testid={testId}>
      <dt className="text-[10px] font-medium uppercase leading-tight tracking-wide text-muted-foreground">{label}</dt>
      <dd className="mt-0.5 whitespace-nowrap font-mono text-sm font-semibold tabular-nums text-foreground">{value}</dd>
    </div>
  );
}

/**
 * Result of a test request, one labelled section each: status, the server and upstream model that really
 * answered, the performance metrics and the full response text.
 */
export function TestResult({ test, routeLabel, className, mode = test.mode ?? "chat" }: { test: TestRun; routeLabel?: string | null; className?: string; mode?: TestKind }) {
  const idle = test.status === "idle";
  const { backend, upstream } = routedTo(test);
  const result = test.result;
  const failed = Boolean(test.error) || (result?.status_code ?? 200) >= 400;
  const lastEvent = test.events.at(-1)?.type;
  const remapped = Boolean(upstream && test.requested && upstream !== test.requested);
  const split = splitThinking(test.text);
  const reasoning = (test.reasoning + split.reasoning).trim();
  const answer = split.answer;
  const generated = result?.completion_tokens ?? 0;
  const [metricsOpen, toggleMetrics] = useSectionOpen("metrics", false);
  const [textOpen, toggleText] = useSectionOpen("text", true);
  const metricsSummary = result ? `TTFT ${formatMs(result.ttft_ms)} · ${formatMs(result.duration_ms)} · ${result.total_tokens != null ? formatTokens(result.total_tokens) : "—"} tokens` : "—";
  const textSummary = answer ? answer.replace(/\s+/g, " ").slice(0, 60) : test.status === "running" ? "streaming…" : "—";
  const emptyAnswer = idle
    ? "The model's answer appears here."
    : reasoning
      ? "The model was still thinking when it stopped: only reasoning came back (see above), no final answer yet."
      : generated > 0
        ? `The model generated ${formatTokens(generated)} completion token${generated === 1 ? "" : "s"} but no visible text (for example tool calls or an empty answer).`
        : "No text came back.";
  return (
    <div className={cn("grid gap-4 text-xs", className)} data-testid="test-result" aria-live="polite">
      <section className="grid gap-1.5">
        <SectionLabel>Status</SectionLabel>
        <div className="flex flex-wrap items-center gap-2">
          {idle ? (
            <Badge variant="muted" data-testid="test-status">
              not sent yet
            </Badge>
          ) : test.status === "running" ? (
            <Badge variant="info">
              <Loader2 className="h-3 w-3 animate-spin" /> {lastEvent === "STREAM_STARTED" ? "streaming" : lastEvent === "WAKING" ? "waking server" : lastEvent === "FALLBACK" ? "falling back" : "routing"}
            </Badge>
          ) : result?.status_code != null ? (
            <Badge variant={failed ? "destructive" : "success"} className="px-2.5 py-1 font-mono text-sm" data-testid="test-status">
              {statusText(result.status_code)}
            </Badge>
          ) : (
            <Badge variant="destructive" data-testid="test-status">
              not sent
            </Badge>
          )}
          {result?.fallback_used && <Badge variant="warning">fallback used</Badge>}
          {!idle && <span className="min-w-0 break-words text-[11px] text-muted-foreground">{routeLabel ?? "smart auto-routing (no custom rule)"}</span>}
        </div>
        {idle && <p className="text-[11px] text-muted-foreground">Nothing sent yet. Press Run Test: the server that answers, its upstream model, the metrics and the response appear below.</p>}
        {(test.error || result?.error) && (
          <p role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 px-2.5 py-2 text-[11px] leading-relaxed text-red-600 dark:text-red-500">
            {test.error ?? result?.error}
          </p>
        )}
      </section>

      <section className="grid gap-1.5">
        <SectionLabel>Actual Responding Server &amp; Upstream Model</SectionLabel>
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/5 px-3 py-2" data-testid="test-responder">
          {backend || upstream ? (
            <>
              <div className="break-words font-mono text-sm font-semibold text-foreground">
                {backend ?? "—"} <span className="text-emerald-600 dark:text-emerald-500">➔</span> {upstream ?? "—"}
              </div>
              {remapped && (
                <div className="mt-1 text-[11px] text-muted-foreground">
                  <ModelRemap requested={test.requested} upstream={upstream} server={backend} />
                </div>
              )}
            </>
          ) : (
            <div className="font-mono text-sm text-muted-foreground">—</div>
          )}
        </div>
      </section>

      <Collapsible title="Performance Metrics" summary={metricsSummary} open={metricsOpen} onToggle={toggleMetrics} testId="test-metrics">
        <dl className="grid grid-cols-2 gap-2">
          <Metric label="TTFT (first token)" value={formatMs(result?.ttft_ms)} testId="metric-ttft" />
          <Metric label="Latency (total)" value={formatMs(result?.duration_ms)} testId="metric-latency" />
        </dl>
        <dl className="grid grid-cols-3 gap-2">
          <Metric label="Prompt Tokens" value={result?.prompt_tokens != null ? formatTokens(result.prompt_tokens) : "—"} testId="metric-prompt-tokens" />
          <Metric label="Completion Tokens" value={result?.completion_tokens != null ? formatTokens(result.completion_tokens) : "—"} testId="metric-completion-tokens" />
          <Metric label="Total Tokens" value={result?.total_tokens != null ? formatTokens(result.total_tokens) : "—"} testId="metric-total-tokens" />
        </dl>
      </Collapsible>

      {mode !== "chat" ? (
        <section className="grid gap-1.5">
          <SectionLabel>{mode === "classify" ? "Classification" : mode === "tts" ? "Spoken Answer" : mode === "image" ? "Generated Image" : mode === "stt" ? "Transcript" : "Result"}</SectionLabel>
          <MediaResult test={test} mode={mode} />
        </section>
      ) : (
      <Collapsible title="Full Response Text" summary={textSummary} open={textOpen} onToggle={toggleText} testId="test-text">
        {reasoning && (
          <details className="nowheel nodrag rounded-lg border border-violet-500/30 bg-violet-500/5" open={!answer} data-testid="test-reasoning">
            <summary className="flex cursor-pointer items-center gap-1.5 px-3 py-1.5 text-[11px] font-semibold uppercase tracking-wide text-violet-600 dark:text-violet-300">
              <Brain className="h-3.5 w-3.5" /> Reasoning / Thought <span className="font-normal normal-case text-muted-foreground">({reasoning.length.toLocaleString()} chars)</span>
            </summary>
            <pre className="max-h-48 overflow-y-auto whitespace-pre-wrap break-words border-t border-violet-500/20 px-3 py-2 font-mono text-xs leading-relaxed text-muted-foreground scrollbar-thin" aria-label="Reasoning text">
              {reasoning}
            </pre>
          </details>
        )}
        {reasoning && <div className="text-[11px] font-semibold uppercase tracking-wide text-emerald-600 dark:text-emerald-400">Answer</div>}
        <pre className="nowheel nodrag max-h-56 min-h-[4.5rem] overflow-y-auto whitespace-pre-wrap break-words rounded-lg border border-border bg-background/70 p-3 font-mono text-xs leading-relaxed text-foreground scrollbar-thin" data-testid="test-preview" tabIndex={0} aria-label="Full response text">
          {answer}
          {test.status === "running" && <span className="animate-pulse">▍</span>}
          {!answer && test.status !== "running" && <span className="text-muted-foreground">{emptyAnswer}</span>}
        </pre>
      </Collapsible>
      )}
    </div>
  );
}

/** Why a test of this kind cannot be sent yet ("" when it can). */
/** Why "Run Test" cannot send `test` as `mode` (its chosen kind, else the one its trigger starts with); "" = it can. */
function testBlocker(test: TestRun, mode: TestKind): string {
  if (mode === "video") return "Video is experimental: it cannot be tested here.";
  if (mode === "embeddings") return "Embeddings cannot be tested here.";
  if (mode === "stt" && !test.file) return "Pick an audio file to transcribe first.";
  return "";
}

const testFieldClass = "nodrag nowheel w-full rounded-md border border-input bg-background px-3 py-2 text-sm leading-relaxed text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

/** What the Test Request block sends: the kind of request (the wired trigger's first request type until another is
 * picked) and that kind's input. */
function TestInputs({ test, mode, selection, onChange }: { test: TestRun; mode: TestKind; selection: Capability[] | null; onChange: (patch: Partial<TestRun>) => void }) {
  const kind = TEST_KINDS.find((k) => k.value === mode)!;
  // a kind the wired trigger does not take: say which one it does
  const suggested = selection && !selection.includes(testCapability(mode)) ? testKindFor(selection) : null;
  return (
    <>
      <section className="grid gap-1.5">
        <SectionLabel htmlFor="test-node-mode">Request Type</SectionLabel>
        <select id="test-node-mode" aria-label="Request type" value={mode} onChange={(e) => onChange({ mode: e.target.value as TestKind })} className="nodrag h-9 rounded-md border border-input bg-background px-2 text-sm text-foreground">
          {TEST_KINDS.map((k) => (
            <option key={k.value} value={k.value}>
              {k.label}
            </option>
          ))}
        </select>
        {suggested && suggested !== mode && (
          <p className="text-[11px] text-amber-600 dark:text-amber-400" data-testid="test-mode-hint">
            The wired trigger takes {scopeLabel(selection)}: pick “{TEST_KINDS.find((k) => k.value === suggested)?.label}” to try it.
          </p>
        )}
      </section>
      {mode === "video" ? (
        <p className="rounded-md border border-dashed border-border px-3 py-2 text-[11px] text-muted-foreground" data-testid="test-video-note">
          Video is experimental: jobs take minutes and are polled, so they cannot be tested here. Use a client against <code className="font-mono">/v1/videos</code>.
        </p>
      ) : mode === "embeddings" ? (
        <p className="rounded-md border border-dashed border-border px-3 py-2 text-[11px] text-muted-foreground" data-testid="test-embeddings-note">
          Embeddings cannot be tested here: the answer is a list of numbers. Use a client against <code className="font-mono">/v1/embeddings</code>.
        </p>
      ) : mode === "stt" ? (
        <section className="grid gap-1.5">
          <SectionLabel htmlFor="test-node-file">{kind.input}</SectionLabel>
          <input
            id="test-node-file"
            type="file"
            accept="audio/*,video/webm,video/mp4"
            aria-label="Audio file to transcribe"
            onChange={(e) => onChange({ file: e.target.files?.[0] ?? null })}
            className="nodrag w-full text-xs text-foreground file:mr-2 file:rounded-md file:border file:border-input file:bg-background file:px-2 file:py-1 file:text-xs file:text-foreground"
          />
          <span className="text-[10px] text-muted-foreground">{test.file ? `${test.file.name} · ${(test.file.size / 1024).toFixed(0)} KB` : "Up to the gateway's upload limit (MAX_UPLOAD_MB, 25 MB unless changed). Never stored."}</span>
          <input aria-label="Language (optional)" value={test.language ?? ""} onChange={(e) => onChange({ language: e.target.value })} placeholder="Language (optional, e.g. en)" className={cn(testFieldClass, "h-8 py-1 text-xs")} />
        </section>
      ) : (
        <section className="grid gap-1.5">
          <SectionLabel htmlFor="test-node-prompt">{kind.input}</SectionLabel>
          <textarea id="test-node-prompt" rows={3} value={test.prompt} onChange={(e) => onChange({ prompt: e.target.value })} aria-label="Test prompt" placeholder={kind.placeholder} className={cn(testFieldClass, "resize-y")} />
          {mode === "tts" && <input aria-label="Voice" value={test.voice ?? ""} onChange={(e) => onChange({ voice: e.target.value })} placeholder="Voice (optional, e.g. alloy, Kore)" className={cn(testFieldClass, "h-8 py-1 text-xs")} />}
          {mode === "image" && (
            <label className="nodrag flex items-center gap-2 text-[11px] text-muted-foreground">
              <input type="checkbox" className="accent-indigo-500" checked={test.b64 !== false} onChange={(e) => onChange({ b64: e.target.checked })} aria-label="Ask for base64 (b64_json)" />
              Ask for base64 (<code className="font-mono">response_format: b64_json</code>); untick for servers that refuse the field
            </label>
          )}
        </section>
      )}
    </>
  );
}

/** The labels of a classification answer as a small bar list: every class's probability, the winner first in bold. */
function ClassificationBars({ items }: { items: NonNullable<RouteTestResult["classification"]> }) {
  return (
    <div className="grid gap-3" data-testid="test-classification">
      {items.map((item) => {
        const probs = item.probs ?? [];
        const names = item.labels?.length === probs.length ? item.labels : probs.map((_, i) => `class ${i}`);
        const top = probs.length ? probs.indexOf(Math.max(...probs)) : -1;
        return (
          <div key={item.index} className="grid gap-1.5">
            <div className="flex items-center gap-2">
              <Badge variant="success" className="px-2.5 py-1 font-mono text-sm" data-testid="test-label">
                {item.label}
              </Badge>
              {items.length > 1 && <span className="text-[11px] text-muted-foreground">input {item.index + 1}</span>}
            </div>
            {probs.length > 0 && (
              <ul className="grid gap-1" aria-label={`Probabilities for input ${item.index + 1}`}>
                {probs.map((p, i) => (
                  <li key={i} className="grid grid-cols-[minmax(0,7rem)_1fr_3rem] items-center gap-2 text-[11px]">
                    <span className={cn("truncate font-mono", i === top ? "font-semibold text-foreground" : "text-muted-foreground")} title={names[i]}>
                      {i === top && !item.labels?.length ? item.label : names[i]}
                    </span>
                    <span className="h-2 overflow-hidden rounded-full bg-muted" aria-hidden>
                      <span className={cn("block h-full rounded-full", i === top ? "bg-emerald-500" : "bg-indigo-400/70")} style={{ width: `${Math.max(0, Math.min(1, p)) * 100}%` }} />
                    </span>
                    <span className="text-right font-mono tabular-nums text-foreground">{(p * 100).toFixed(1)}%</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        );
      })}
    </div>
  );
}

const SHOWN_IMAGE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];

/** Bytes of a base64 test result as an object URL (revoked when it changes), for <audio>. */
function useObjectUrl(b64: string | undefined, type: string | undefined): string | null {
  const url = useMemo(() => {
    if (!b64 || !type) return null;
    try {
      const raw = atob(b64);
      const bytes = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
      return URL.createObjectURL(new Blob([bytes], { type }));
    } catch {
      return null;
    }
  }, [b64, type]);
  useEffect(() => () => {
    if (url) URL.revokeObjectURL(url);
  }, [url]);
  return url;
}

/** What a media or classification test returned: labels, the audio, the image or the transcript. */
function MediaResult({ test, mode }: { test: TestRun; mode: TestKind }) {
  const result = test.result;
  const audioUrl = useObjectUrl(result?.audio?.b64, result?.audio?.content_type);
  if (test.status !== "done" || !result) {
    return <p className="text-[11px] text-muted-foreground">{test.status === "running" ? "Waiting for the answer…" : "The answer appears here."}</p>;
  }
  if (mode === "classify" && result.classification?.length) return <ClassificationBars items={result.classification} />;
  if (mode === "tts" && result.audio) {
    return (
      <div className="grid gap-1.5" data-testid="test-audio">
        {audioUrl && <audio controls src={audioUrl} className="nodrag w-full" aria-label="Spoken answer" />}
        <span className="text-[10px] text-muted-foreground">
          {result.audio.content_type} · {(result.audio.bytes / 1024).toFixed(0)} KB
        </span>
      </div>
    );
  }
  if (mode === "image" && result.image) {
    const image = result.image;
    if (image.b64 && image.content_type && SHOWN_IMAGE_TYPES.includes(image.content_type)) {
      return (
        <figure className="grid gap-1" data-testid="test-image">
          <img src={`data:${image.content_type};base64,${image.b64}`} alt="Generated image" className="max-h-72 w-full rounded-lg border border-border bg-background/60 object-contain" />
          {image.count > 1 && <figcaption className="text-[10px] text-muted-foreground">first of {image.count} images</figcaption>}
        </figure>
      );
    }
    if (image.b64) {
      return (
        <p className="rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-2 text-[11px] text-amber-700 dark:text-amber-300" data-testid="test-image-type">
          The server answered with an image type the test does not show (PNG, JPEG, GIF and WebP only).
        </p>
      );
    }
    return (
      <p className="rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-2 text-[11px] text-amber-700 dark:text-amber-300" data-testid="test-image-url">
        The server answered with an image URL, which the test never loads. Tick “Ask for base64”, or give this target an extra body of <code className="font-mono">{'{"response_format": "b64_json"}'}</code>.
      </p>
    );
  }
  if (mode === "stt" && result.transcript !== undefined) {
    return (
      <pre className="nowheel nodrag max-h-56 overflow-y-auto whitespace-pre-wrap break-words rounded-lg border border-border bg-background/70 p-3 font-mono text-xs leading-relaxed text-foreground scrollbar-thin" data-testid="test-transcript" tabIndex={0} aria-label="Transcript">
        {result.transcript || <span className="text-muted-foreground">An empty transcript came back.</span>}
      </pre>
    );
  }
  return <p className="text-[11px] text-muted-foreground">Nothing came back to show.</p>;
}

/**
 * The Test Request block: wire "Send Test ➔" into an Incoming Model Request block, press Run Test, and the result
 * of the real request shows up in the lower half of the card. The model follows the connected block; it can only
 * be picked for an Any Model (*) block or while the test is not wired to anything.
 */
function TestNodeComponent({ data }: NodeProps<TestNode>) {
  const { test, models, connected, draft, routeLabel, selection, defaultMode, onChange, onSend, onRemove } = data;
  const { model, locked } = testModelFor(connected, test.model);
  const mode = test.mode ?? defaultMode;
  const blocker = testBlocker(test, mode);
  const running = test.status === "running";
  const tone: SimTone | undefined = running ? "request" : test.status === "done" ? (test.error || (test.result?.status_code ?? 200) >= 400 ? "failed" : "done") : undefined;
  const anyModel = connected?.model.trim() === CATCH_ALL;
  return (
    <div className="relative" data-testid="test-node">
      <Frame accent="border-indigo-500/50 text-indigo-600 dark:text-indigo-300" active={false} sim={tone} title="Test Request" step={4} kind="Live Simulator" icon={FlaskConical} onRemove={onRemove} removeLabel="Remove Test Request block" width={TEST_NODE_W} bodyClassName="gap-4 p-4">
        <div className="flex items-center justify-between gap-3">
          <span className="min-w-0 break-words text-[11px] text-muted-foreground" data-testid="test-connection">
            {connected ? `wired to ${anyModel ? CATCH_ALL_LABEL : connected.model.trim() || "an unnamed block"}${draft ? " · unsaved draft" : ""}` : "not wired: follows the saved rules"}
          </span>
          <PortLabel className="shrink-0 border-indigo-400/50 text-indigo-500 dark:text-indigo-300" title="Output port: drag it to the ⬅ Test Input port of an Incoming Model Request block">Send Test ➔</PortLabel>
        </div>
        <section className="grid gap-1.5">
          <SectionLabel htmlFor="test-node-model">Requested Model</SectionLabel>
          {locked ? (
            <div id="test-node-model" className="flex min-h-9 flex-wrap items-center gap-x-2 gap-y-0.5 rounded-md border border-border bg-muted/40 px-3 py-1.5 font-mono text-sm text-foreground" title="Taken from the connected Incoming Model Request block" data-testid="test-model-locked">
              <span className="min-w-0 break-all">{model}</span>
              <span className="ml-auto shrink-0 font-sans text-[10px] text-muted-foreground">from connected block</span>
            </div>
          ) : (
            <ModelCombobox id="test-node-model" value={test.model} onChange={(v) => onChange({ model: v })} options={models} placeholder={anyModel ? "Any model is accepted: pick the one to test with" : "Model name a client would send, e.g. bonsai-2:27b"} aria-label="Model to request" />
          )}
          {!model && <p className="text-[11px] text-amber-600 dark:text-amber-400">{anyModel ? "This block accepts any model: pick the one to test with." : "Wire this block into an Incoming Model Request block, or pick the model to request."}</p>}
        </section>
        <TestInputs test={test} mode={mode} selection={selection} onChange={onChange} />
        <Button type="button" className="nodrag h-10 bg-indigo-500 text-sm text-white hover:bg-indigo-400" onClick={onSend} disabled={!model || running || Boolean(blocker)} aria-label="Run Test" title={!model ? "Pick the model to request first" : blocker || "Send one real request through the gateway"}>
          {running ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />} {running ? "Running…" : "Run Test"}
        </Button>
        <div className="border-t border-border/60 pt-4">
          <TestResult test={test} routeLabel={routeLabel} mode={mode} />
        </div>
      </Frame>
      <Handle id="out" type="source" position={Position.Right} style={{ ...handleStyle(TEST_COLOR), top: PORT_ROW_TOP + 6 }} />
    </div>
  );
}

/** All Flows: the title of a workspace band (not a block: it cannot be moved, selected or wired). */
function BandNodeComponent({ data }: NodeProps<BandNode>) {
  return (
    <div className="pointer-events-none flex items-center gap-2 whitespace-nowrap rounded-full border border-border bg-card/90 px-3 py-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground shadow-sm" data-testid="workspace-band">
      <GitBranch className="h-3.5 w-3.5" /> {data.workspace}
    </div>
  );
}

const nodeTypes: NodeTypes = { trigger: memo(TriggerNodeComponent), server: memo(ServerNodeComponent), race: memo(RaceNodeComponent), timeout: memo(TimeoutNodeComponent), groupBlock: memo(GroupNodeComponent), balancer: memo(BalancerNodeComponent), band: memo(BandNodeComponent), auto: memo(AutoNodeComponent), test: memo(TestNodeComponent) };
const edgeTypes: EdgeTypes = { wire: memo(WireEdgeComponent) };

let testCounter = 0;
const newTestId = () => `t${++testCounter}-${Date.now().toString(36)}`;

interface StoredTest {
  id?: unknown;
  x?: unknown;
  y?: unknown;
  target?: unknown;
  targetModel?: unknown;
  model?: unknown;
  prompt?: unknown;
  mode?: unknown;
  voice?: unknown;
  b64?: unknown;
  language?: unknown;
}

function testFromStore(b: StoredTest | null | undefined, model?: unknown, prompt?: unknown): TestBlock | null {
  if (!b || !Number.isFinite(b.x) || !Number.isFinite(b.y)) return null;
  const m = model ?? b.model;
  const p = prompt ?? b.prompt;
  return {
    id: typeof b.id === "string" && b.id ? b.id : newTestId(),
    x: b.x as number,
    y: b.y as number,
    target: typeof b.target === "string" ? b.target : null,
    targetModel: typeof b.targetModel === "string" ? b.targetModel : undefined,
    run: {
      ...EMPTY_TEST,
      model: typeof m === "string" ? m : "",
      prompt: typeof p === "string" && p ? p : DEFAULT_TEST_PROMPT,
      mode: TEST_KINDS.some((k) => k.value === b.mode) ? (b.mode as TestKind) : undefined,
      voice: typeof b.voice === "string" ? b.voice : undefined,
      b64: typeof b.b64 === "boolean" ? b.b64 : undefined,
      language: typeof b.language === "string" ? b.language : undefined,
    },
  };
}

/** The Test Request blocks of the canvas (inputs and wires survive reloads; results do not). */
function readTestBlocks(): TestBlock[] {
  try {
    const list: unknown = JSON.parse(window.localStorage.getItem(TEST_BLOCKS_KEY) ?? "null");
    if (Array.isArray(list)) return list.map((b) => testFromStore(b as StoredTest)).filter((b): b is TestBlock => b !== null);
    const legacy = JSON.parse(window.localStorage.getItem(LEGACY_TEST_BLOCK_KEY) ?? "null") as { block?: StoredTest | null; model?: unknown; prompt?: unknown } | null;
    const block = testFromStore(legacy?.block, legacy?.model, legacy?.prompt);
    return block ? [block] : [];
  } catch {
    return [];
  }
}

function writeTestBlocks(tests: TestBlock[]): void {
  try {
    // the audio file of a speech-to-text test is never stored
    window.localStorage.setItem(
      TEST_BLOCKS_KEY,
      JSON.stringify(tests.map((t) => ({ id: t.id, x: t.x, y: t.y, target: t.target, targetModel: t.targetModel, model: t.run.model, prompt: t.run.prompt, mode: t.run.mode, voice: t.run.voice, b64: t.run.b64, language: t.run.language }))),
    );
    window.localStorage.removeItem(LEGACY_TEST_BLOCK_KEY);
  } catch {
    /* ignore */
  }
}

function readList(key: string): string[] {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(key) ?? "[]");
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === "string") : [];
  } catch {
    return [];
  }
}

// ------------------------------------------------------------------ canvas
export interface FlowCanvasProps {
  /** Every flow (all workspaces); the canvas shows the ones of the selected workspace tab. */
  flows: Flow[];
  /** Keys of flows with unsaved changes. */
  dirtyKeys: Set<string>;
  activeKey: string | null;
  backends: Backend[];
  allModels: string[];
  savingKey: string | null;
  onChange: (flow: Flow) => void;
  onActivate: (key: string | null) => void;
  /** Save a flow; resolves with the stored rule so the canvas can keep the blocks where the user put them. */
  onSave: (flow: Flow) => void | Promise<Route | null | void>;
  /** Save every card of one trigger in one go (one rule each); resolves with the stored rules in the same order. */
  onSaveCards?: (cards: Flow[]) => Promise<Route[] | null>;
  onDiscard: (flow: Flow) => void;
  /** Delete a saved rule: "card" = this one; "trigger" = every card of its trigger (after a confirmation). */
  onDelete: (flow: Flow, scope?: "card" | "trigger") => void;
  /** Open the form-based builder; gets the workspace new rules should be filed under. */
  onOpenBuilder: (workspace: string) => void;
  /** The open workspace tab changed (null = All Flows), and which tabs exist. */
  onWorkspaceChange?: (workspace: string | null, workspaces: string[]) => void;
  /** Delete a workspace's rules (saved ones on the server, drafts locally); the canvas then drops the tab. */
  onDeleteWorkspace?: (workspace: string, flows: Flow[]) => Promise<void>;
  /** The default Smart Auto-Routing rule, shown as a card on the Default / All Flows tabs while it exists. */
  autoRouting?: { enabled: boolean; models: number; servers: number; onDelete?: () => void };
  className?: string;
}

/** Friendly explanation of what already works without any rule, shown on an empty canvas / workspace. */
function EmptyCanvasCard({ workspace, strict }: { workspace: string | null; strict?: boolean }) {
  if (strict)
    return (
      <div className="pointer-events-none absolute inset-0 flex items-center justify-center p-6 pb-28">
        <div className="max-w-lg rounded-2xl border border-amber-500/40 bg-background/90 p-5 shadow-xl backdrop-blur" data-testid="empty-canvas">
          <div className="text-sm font-semibold text-foreground">Strict routing: no rules yet</div>
          <p className="mt-2 text-sm text-muted-foreground">Smart Auto-Routing is deleted, so only models with an explicit rule are routed and every other model gets a 404. Drag a block from the palette on the left to create a rule, or restore the default rule from the strict-mode banner above (or its badge next to the heading).</p>
        </div>
      </div>
    );
  return (
    <div className="pointer-events-none absolute inset-0 flex items-center justify-center p-6 pb-28">
      <div className="max-w-lg rounded-2xl border border-cyan-500/30 bg-background/90 p-5 shadow-xl backdrop-blur" data-testid="empty-canvas">
        <div className="flex items-center gap-2.5">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-cyan-500/15 text-cyan-600 dark:text-cyan-500">
            <Sparkles className="h-4 w-4" />
          </span>
          <div>
            <div className="text-sm font-semibold text-foreground">Smart Auto-Routing is already working</div>
            <div className="text-xs text-muted-foreground">{workspace && workspace !== DEFAULT_WORKSPACE ? `The “${workspace}” workspace has no flows yet.` : "You do not need any flow to get started."}</div>
          </div>
        </div>
        <ul className="mt-4 grid gap-2.5 text-sm text-muted-foreground">
          <li className="flex gap-2.5">
            <Check className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-500" />
            <span>
              All discovered models are automatically routed via <code className="rounded bg-muted px-1 font-mono text-[0.85em] text-foreground">/v1</code>.
            </span>
          </li>
          <li className="flex gap-2.5">
            <Zap className="mt-0.5 h-4 w-4 shrink-0 text-amber-600 dark:text-amber-500" />
            <span>If multiple servers host the same model, RMT automatically routes to the lowest-latency online server and fails over if one goes down.</span>
          </li>
          <li className="flex gap-2.5">
            <MousePointerClick className="mt-0.5 h-4 w-4 shrink-0 text-cyan-600 dark:text-cyan-500" />
            <span>Drag a block from the left palette to create custom model remappings, fallbacks, Wake-on-LAN rules, or multi-server races.</span>
          </li>
        </ul>
      </div>
    </div>
  );
}

/** What the readout says when a trigger's wire made another card: what it handles, and which card it took that from. */
function addedCardNote(cards: Flow[], result: { changes: Flow[]; card: Flow }, byId: Map<number, Backend>, model: string): string {
  const after = [...cards.filter((c) => c.key !== result.card.key).map((c) => result.changes.find((f) => f.key === c.key) ?? c), result.card];
  const { handles, serves } = cardHandles(after, result.card, byId);
  const from = cards
    .filter(hasCard)
    .filter((c) => cardTypes(cards, c, byId).handles.some((t) => handles.includes(t)))
    .map((c) => `the ${cardName(c, byId)} card`);
  const what = handles.length
    ? `${requestTypesLabel(handles)}${from.length ? ` (taken over from ${from.join(" and ")}: its servers serve fewer types)` : ""}`
    : serves.length
      ? "nothing yet: the other cards handle what its servers serve (take a type with its Handles chips)"
      : "nothing yet (pick its server)";
  return `Added a card for ${model}: it handles ${what}.`;
}

function CanvasInner({ flows: allFlows, dirtyKeys, activeKey, backends, allModels, savingKey, onChange: rawOnChange, onActivate, onSave, onSaveCards, onDiscard: rawOnDiscard, onDelete, onOpenBuilder, onWorkspaceChange, onDeleteWorkspace, autoRouting, fullscreen, onToggleFullscreen }: FlowCanvasProps & { fullscreen: boolean; onToggleFullscreen: () => void }) {
  const { screenToFlowPosition, fitView } = useReactFlow();
  const theme = useAppTheme();
  const canvasRef = useRef<HTMLDivElement>(null);
  const [paletteOpen, togglePalette] = usePaletteOpen();
  // The view follows the canvas's width (window, zoom, palette, fullscreen); only the camera moves, never a block.
  useWidthChange(canvasRef, () => void fitView({ padding: 0.2, maxZoom: 1, duration: 200 }));
  const cascade = useRef(0);
  const byId = useMemo(() => new Map(backends.map((b) => [b.id, b])), [backends]);
  const rootRef = useRef<HTMLDivElement>(null);

  // ---- undo (Ctrl/Cmd+Z, or the toolbar's Undo): every canvas action is one step back to the flows, block positions
  // and test blocks it changed. Saving or deleting rules (server writes) clears it: those are not undone here.
  const undoStack = useRef<UndoStep[]>([]);
  const pendingStep = useRef<UndoStep | null>(null);
  const replaying = useRef(false);
  const [undoDepth, setUndoDepth] = useState(0);
  const allFlowsRef = useRef(allFlows);
  allFlowsRef.current = allFlows;
  /** The step the current action adds to (everything one event handler changes is one step). */
  const currentStep = useCallback((): UndoStep => {
    if (pendingStep.current) return pendingStep.current;
    const step: UndoStep = { flows: new Map(), at: Date.now() };
    pendingStep.current = step;
    queueMicrotask(() => {
      pendingStep.current = null;
      if (!step.flows.size && !step.positions && !step.tests) return;
      // typing into one block (a model name, say) is one step, not one per key
      const only = (s: UndoStep) => (!s.positions && !s.tests && s.flows.size === 1 ? [...s.flows.keys()][0] : null);
      const previous = undoStack.current[undoStack.current.length - 1];
      if (previous && only(step) && only(step) === only(previous) && step.at - previous.at < 800) {
        previous.at = step.at;
        return;
      }
      undoStack.current = [...undoStack.current.slice(-49), step];
      setUndoDepth(undoStack.current.length);
    });
    return step;
  }, []);
  const clearUndo = useCallback(() => {
    undoStack.current = [];
    setUndoDepth(0);
  }, []);
  const trackFlow = useCallback(
    (key: string) => {
      if (replaying.current) return;
      const step = currentStep();
      if (!step.flows.has(key)) step.flows.set(key, allFlowsRef.current.find((f) => f.key === key) ?? null);
    },
    [currentStep],
  );
  const onChange = useCallback(
    (flow: Flow) => {
      trackFlow(flow.key);
      rawOnChange(flow);
    },
    [trackFlow, rawOnChange],
  );
  const onDiscard = useCallback(
    (flow: Flow) => {
      trackFlow(flow.key);
      rawOnDiscard(flow);
    },
    [trackFlow, rawOnDiscard],
  );
  // Rules saved or deleted elsewhere (or reloaded): the steps before that no longer apply.
  const savedIds = allFlows.map((f) => f.routeId).filter((id) => id !== null).sort().join(",");
  useEffect(() => clearUndo(), [savedIds, clearUndo]);

  // ---- what the last connection did not do, or did besides (shown in the readout, gone after a while)
  const [notice, setNotice] = useState<{ text: string; tone: "warning" | "info" } | null>(null);
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 9000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  // ---- workspaces: named groups of flows; the canvas shows one tab at a time (or All Flows)
  const [customWorkspaces, setCustomWorkspaces] = useState<string[]>(() => readList(WORKSPACES_KEY));
  const [tab, setTab] = useState<string>(() => {
    try {
      return window.localStorage.getItem(WORKSPACE_TAB_KEY) ?? ALL_FLOWS;
    } catch {
      return ALL_FLOWS;
    }
  });
  const [naming, setNaming] = useState<string | null>(null);
  const workspaces = useMemo(() => listWorkspaces(allFlows, customWorkspaces), [allFlows, customWorkspaces]);
  const workspace = tab !== ALL_FLOWS && workspaces.includes(tab) ? tab : null;
  const flows = useMemo(() => flowsInWorkspace(allFlows, workspace), [allFlows, workspace]);
  const selectTab = useCallback((value: string) => {
    setTab(value);
    try {
      window.localStorage.setItem(WORKSPACE_TAB_KEY, value);
    } catch {
      /* ignore */
    }
  }, []);
  const saveCustom = useCallback((list: string[]) => {
    setCustomWorkspaces(list);
    try {
      window.localStorage.setItem(WORKSPACES_KEY, JSON.stringify(list));
    } catch {
      /* ignore */
    }
  }, []);
  // Every workspace that has ever held a flow is remembered, so a tab only goes away when the user removes it:
  // not when its last rule is moved, deleted or still unsaved while the rules are reloaded.
  // A tab the user deleted is not brought back while its rules are still on their way out of `flows`.
  const deletedTabs = useRef(new Set<string>());
  useEffect(() => {
    const present = listWorkspaces(allFlows);
    for (const name of deletedTabs.current) if (!present.includes(name)) deletedTabs.current.delete(name);
    const seen = present.filter((w) => w !== DEFAULT_WORKSPACE && !customWorkspaces.includes(w) && !deletedTabs.current.has(w));
    if (seen.length) saveCustom([...customWorkspaces, ...seen]);
  }, [allFlows, customWorkspaces, saveCustom]);
  const createWorkspace = () => {
    const name = (naming ?? "").trim().slice(0, 64);
    setNaming(null);
    if (!name) return;
    if (!workspaces.includes(name)) saveCustom([...customWorkspaces, name]);
    selectTab(name);
  };
  // ---- deleting a workspace tab (never Default): an empty one goes at once, one with flows after a confirmation
  const [removing, setRemoving] = useState<string | null>(null);
  const [removingBusy, setRemovingBusy] = useState(false);
  const dropTab = useCallback(
    (name: string) => {
      deletedTabs.current.add(name);
      saveCustom(customWorkspaces.filter((w) => w !== name));
      if (workspace === name) selectTab(ALL_FLOWS);
    },
    [customWorkspaces, saveCustom, selectTab, workspace],
  );
  const requestRemove = (name: string) => {
    if (flowsInWorkspace(allFlows, name).length === 0) dropTab(name);
    else setRemoving(name);
  };
  const confirmRemove = async () => {
    if (removing === null) return;
    setRemovingBusy(true);
    try {
      await onDeleteWorkspace?.(removing, flowsInWorkspace(allFlows, removing));
      dropTab(removing);
      setRemoving(null);
    } catch {
      /* the page reports what failed; the tab stays with whatever is left in it */
    } finally {
      setRemovingBusy(false);
    }
  };
  /** Workspace new blocks are filed under: the open tab, or Default on "All Flows". */
  const targetWorkspace = workspace ?? DEFAULT_WORKSPACE;
  useEffect(() => onWorkspaceChange?.(workspace, workspaces), [workspace, workspaces, onWorkspaceChange]);

  const flowsByKey = useMemo(() => new Map(flows.map((f) => [f.key, f])), [flows]);
  const [positions, setPositions] = useState<PositionMap>(() => loadPositions());
  const positionsRef = useRef(positions);
  positionsRef.current = positions;
  const storePositions = useCallback((update: (p: PositionMap) => PositionMap) => {
    if (!replaying.current) {
      const step = currentStep();
      step.positions ??= positionsRef.current;
    }
    setPositions((p) => {
      const next = update(p);
      savePositions(next);
      return next;
    });
  }, [currentStep]);
  // All Flows: one band per workspace, so blocks placed on different tabs never overlap.
  const laid = useMemo(() => layoutFlows(flows, positions, { bands: workspace === null }), [flows, positions, workspace]);
  /** Default spot of the Smart Auto-Routing card: below every rule, as it is evaluated after all of them. */
  const autoHome = useMemo(() => ({ x: 0, y: laid.nodes.length ? Math.max(...laid.nodes.map((n) => n.position.y)) + NODE_H + AUTO_GAP : 0 }), [laid]);
  /** On-screen position -> stored position (All Flows shows each workspace moved into its band). */
  const toStored = useCallback(
    (n: { id: string; position: FlowPosition }) => {
      const offset = laid.offsetByFlow[parseNodeId(n.id)?.flowKey ?? ""];
      return offset ? { id: n.id, position: { x: n.position.x - offset.x, y: n.position.y - offset.y } } : n;
    },
    [laid],
  );
  // The default rule lives on the Default / All Flows tabs, as long as the admin has not deleted it.
  const showAuto = Boolean(autoRouting?.enabled) && (workspace === null || workspace === DEFAULT_WORKSPACE);
  const countRef = useRef(flows.length);

  // ---- test request blocks (live simulator): real blocks on the canvas, as many as wanted, each wired into a
  // trigger (or not) with its own inputs, run and result
  const [tests, setTests] = useState<TestBlock[]>(readTestBlocks);
  const testsRef = useRef(tests);
  testsRef.current = tests;
  /** Test blocks added, removed, moved or wired: a step of the undo too. */
  const trackTests = useCallback(() => {
    if (replaying.current) return;
    const step = currentStep();
    step.tests ??= testsRef.current;
  }, [currentStep]);
  const aborts = useRef(new Map<string, AbortController>());
  useEffect(() => {
    const running = aborts.current;
    return () => running.forEach((c) => c.abort());
  }, []);
  useEffect(() => writeTestBlocks(tests), [tests]);
  const patchBlock = useCallback((id: string, update: (t: TestBlock) => TestBlock) => setTests((list) => list.map((t) => (t.id === id ? update(t) : t))), []);
  const patchRun = useCallback((id: string, patch: Partial<TestRun>) => patchBlock(id, (t) => ({ ...t, run: { ...t.run, ...patch } })), [patchBlock]);
  const removeTest = useCallback((id: string) => {
    trackTests();
    aborts.current.get(id)?.abort();
    aborts.current.delete(id);
    setTests((list) => list.filter((t) => t.id !== id));
  }, [trackTests]);
  const connectedOf = useCallback((t: TestBlock) => (t.target ? (allFlows.find((f) => f.key === t.target) ?? null) : null), [allFlows]);
  /** What the trigger of `flow` takes (null = every request type, and blocks without a trigger). */
  const selectionOf = useCallback((flow: Flow | null) => (flow && !flow.standalone ? triggerScope(cardsOf(allFlows, flow), byId) : null), [allFlows, byId]);
  /** The kind a test sends: the one picked in the block, else the first request type of the trigger it is wired to. */
  const testModeOf = useCallback((t: TestBlock): TestKind => t.run.mode ?? testKindFor(selectionOf(connectedOf(t))), [selectionOf, connectedOf]);
  // A draft that gets saved comes back under a new key (route-N): follow it instead of dropping the wire; and the
  // remembered model follows the wired trigger.
  useEffect(() => {
    setTests((list) => {
      let changed = false;
      const next = list.map((t) => {
        if (!t.target) return t;
        const connected = allFlows.find((f) => f.key === t.target);
        if (connected) {
          if (connected.model.trim() === (t.targetModel ?? "")) return t;
          changed = true;
          return { ...t, targetModel: connected.model.trim() };
        }
        if (!t.targetModel) return t;
        const same = allFlows.filter((f) => f.model.trim() === t.targetModel);
        changed = true;
        return { ...t, target: same.length === 1 ? same[0].key : null };
      });
      return changed ? next : list;
    });
  }, [allFlows]);
  const connectTest = useCallback(
    (id: string, flow: Flow) => {
      trackTests();
      // a kind the trigger does not take goes back to following the trigger (its first request type)
      const selection = selectionOf(flow);
      patchBlock(id, (t) => ({ ...t, target: flow.key, targetModel: flow.model.trim(), run: { ...t.run, mode: modeOnWiring(t.run.mode, selection) } }));
    },
    [patchBlock, trackTests, selectionOf],
  );
  // One simulation per test that ran, newest first. The moment a run ends (completion event, error or abort)
  // every glow and moving dot of its path stops.
  const sims = useMemo(
    () =>
      [...tests]
        .filter((t) => t.run.status !== "idle" && t.run.flowKey && t.run.events.length)
        .sort((a, b) => (b.ranAt ?? 0) - (a.ranAt ?? 0))
        .map((t) => {
          const flow = allFlows.find((f) => f.key === t.run.flowKey);
          if (!flow) return null;
          const run = simulateFlow(flow, t.run.events);
          return t.run.status === "running" ? run : settleSimulation(run);
        })
        .filter((sim): sim is NonNullable<typeof sim> => sim !== null),
    [tests, allFlows],
  );
  const routeLabelOf = useCallback(
    (t: TestBlock) => {
      const flow = t.run.status === "idle" || !t.run.flowKey ? null : allFlows.find((f) => f.key === t.run.flowKey);
      return flow ? `${flow.routeId === null || dirtyKeys.has(flow.key) ? "draft" : "rule"}: ${flow.model.trim() === CATCH_ALL ? "* (catch-all)" : flow.model} · ${workspaceOf(flow)}` : null;
    },
    [allFlows, dirtyKeys],
  );
  const sendTest = useCallback(
    async (id: string) => {
      const block = testsRef.current.find((t) => t.id === id);
      if (!block) return;
      const mode = testModeOf(block);
      const plan = planTestRun(connectedOf(block), block.run.model, allFlows, byId, mode === "video" ? null : testCapability(mode));
      aborts.current.get(id)?.abort();
      const error = plan.error ?? (testBlocker(block.run, mode) || null);
      if (error) {
        patchRun(id, { status: "done", requested: plan.model, flowKey: plan.flow?.key ?? null, events: [], text: "", reasoning: "", result: null, error });
        return;
      }
      const controller = new AbortController();
      aborts.current.set(id, controller);
      patchBlock(id, (t) => ({ ...t, ranAt: Date.now(), run: { ...t.run, status: "running", requested: plan.model, flowKey: plan.flow?.key ?? null, events: [], text: "", reasoning: "", result: null, error: null } }));
      // Bring the rule this request will follow onto the canvas so its path can light up.
      if (plan.flow && workspace !== null && workspaceOf(plan.flow) !== workspace) selectTab(workspaceOf(plan.flow));
      const update = (f: (run: TestRun) => Partial<TestRun>) => patchBlock(id, (t) => ({ ...t, run: { ...t.run, ...f(t.run) } }));
      try {
        const handlers = {
          signal: controller.signal,
          onRoute: (event: RouteTestEvent) => update((r) => ({ events: [...r.events, event] })),
          onDelta: (text: string) => update((r) => ({ text: r.text + text })),
          onReasoning: (text: string) => update((r) => ({ reasoning: r.reasoning + text })),
        };
        const route = plan.route ? { route: plan.route } : {};
        const result =
          mode === "stt" && block.run.file
            ? await api.routes.testTranscribe({ model: plan.model, file: block.run.file, filename: block.run.file.name, language: block.run.language?.trim() || undefined, ...route }, handlers)
            : await api.routes.test(
                {
                  model: plan.model,
                  prompt: block.run.prompt.trim() || DEFAULT_TEST_PROMPT,
                  ...(mode === "classify" || mode === "tts" || mode === "image" ? { mode } : {}),
                  ...(mode === "tts" && block.run.voice?.trim() ? { voice: block.run.voice.trim() } : {}),
                  ...(mode === "image" ? { b64: block.run.b64 !== false } : {}),
                  ...route,
                },
                handlers,
              );
        update(() => ({ status: "done", result }));
      } catch (err) {
        if (controller.signal.aborted) return;
        update(() => ({ status: "done", error: err instanceof ApiError ? err.message : "The test request could not be sent" }));
      } finally {
        if (aborts.current.get(id) === controller) aborts.current.delete(id);
      }
    },
    [connectedOf, testModeOf, allFlows, byId, patchRun, patchBlock, workspace, selectTab],
  );

  useEffect(() => {
    if (flows.length !== countRef.current) {
      countRef.current = flows.length;
      const timer = setTimeout(() => void fitView({ padding: 0.2, maxZoom: 1, duration: 250 }), 30);
      return () => clearTimeout(timer);
    }
  }, [flows.length, fitView]);

  useEffect(() => {
    const timer = setTimeout(() => void fitView({ padding: 0.2, maxZoom: 1, duration: 200 }), 60);
    return () => clearTimeout(timer);
  }, [workspace, fitView]);

  // A trigger goes with every card hanging off it: drafts are discarded, saved rules deleted after a confirmation.
  const removeFlow = useCallback(
    (flow: Flow) => {
      const cards = cardsOf(allFlows, flow);
      if (cards.every((c) => c.routeId === null)) cards.forEach((c) => onDiscard(c));
      else onDelete(flow, "trigger");
    },
    [allFlows, onDiscard, onDelete],
  );
  // A standalone block that was removed leaves nothing behind: its trigger-less flow goes with it.
  // A shared block keeps every rule wired into it in step: new server settings are copied to them, and when the
  // block itself goes, their wires into it go too.
  // Request types follow the servers (`follow`): a card wired, unwired or given other servers changes what it and the
  // other cards of its trigger handle (withServers), all in one undo step.
  const change = useCallback(
    (raw: Flow, follow = true) => {
      let flow = dropLooseLinks(raw);
      const before = allFlows.find((f) => f.key === flow.key);
      const cards = before ? cardsOf(allFlows, before) : [flow];
      const others = new Map<string, Flow>();
      if (follow && before && !before.standalone)
        for (const f of withServers(cards, cards.map((c) => (c.key === flow.key ? flow : c)), byId)) {
          if (f.key === flow.key) flow = f;
          else others.set(f.key, f);
        }
      const flush = () => others.forEach((f) => onChange(f));
      if (flow.trigger && !hasCard(flow)) {
        // a card unwired or removed: a draft's blocks stand on their own again; a saved rule is deleted (confirmed
        // first, so the other cards are left as they are until then)
        if (flow.routeId !== null) {
          if (!allSteps(flow).length && !flow.group && !flow.timeout) return onDelete(flow, "card");
          onChange(flow);
        } else {
          const rest = looseCard(flow);
          if (rest) onChange(rest);
          else onDiscard(flow);
        }
        return flush();
      }
      if (isEmptyStandalone(flow)) onDiscard(flow);
      else onChange(flow);
      if (!before) return flush();
      // the trigger's model and workspace belong to every card hanging off it
      if (flow.model !== before.model || workspaceOf(flow) !== workspaceOf(before))
        for (const other of cards) if (other.key !== flow.key) others.set(other.key, { ...(others.get(other.key) ?? other), model: flow.model, workspace: flow.workspace });
      for (const old of [before.primary, before.fallback, ...before.race, ...before.loose]) {
        if (!old) continue;
        const hostId = nodeId.step(flow.key, old.key);
        const now = findStep(flow, old.key)?.step;
        for (const other of allFlows) {
          if (other.key === flow.key) continue;
          const current = others.get(other.key) ?? other;
          const next = now ? syncLinked(current, hostId, now) : unlinkRemoved(current, hostId);
          if (next) others.set(other.key, next);
        }
      }
      flush();
    },
    [allFlows, onChange, onDiscard, onDelete, byId],
  );

  // ---- the trigger's Request types: switched on or off at once (one undo step), except that switching off a type a
  // saved card's own list names, leaving that card handling nothing, is confirmed first
  const [switching, setSwitching] = useState<{ model: string; label: string; plan: TypesChange } | null>(null);
  const typesChange = useCallback(
    (flow: Flow, capabilities: Capability[], on: boolean) => {
      const plan = setTypesEnabled(cardsOf(allFlows, flow), capabilities, on, byId);
      if (plan.emptied.some((e) => e.saved)) setSwitching({ model: flow.model.trim(), label: requestTypesLabel(capabilities), plan });
      else plan.changes.forEach((f) => onChange(f));
    },
    [allFlows, byId, onChange],
  );
  const confirmSwitch = () => {
    switching?.plan.changes.forEach((f) => onChange(f));
    setSwitching(null);
  };
  const moveCardType = useCallback((flow: Flow, capability: Capability) => moveType(cardsOf(allFlows, flow), flow, capability, byId).forEach((f) => onChange(f)), [allFlows, byId, onChange]);
  const removeStaleTypes = useCallback((flow: Flow) => removeStale(cardsOf(allFlows, flow), byId).forEach((f) => onChange(f)), [allFlows, byId, onChange]);

  // ---- Advanced Settings drawer of one target (a Route to Server block or a group member)
  const [tuning, setTuning] = useState<{ flowKey: string; stepKey: string } | null>(null);
  const openTuning = useCallback((flow: Flow, stepKey: string) => setTuning({ flowKey: flow.key, stepKey }), []);
  const tuned = useMemo(() => {
    if (!tuning) return null;
    const flow = allFlows.find((f) => f.key === tuning.flowKey);
    const step = flow ? findAnyStep(flow, tuning.stepKey) : null;
    if (!flow || !step) return null;
    const backend = step.backend_id !== null ? byId.get(step.backend_id) : undefined;
    const members = membersOf(flow, step.key);
    const role = flow.group?.members.some((m) => m.key === step.key)
      ? `Group server ${flow.group.members.findIndex((m) => m.key === step.key) + 1}`
      : flow.primary?.key === step.key ? "Route to Server (target)" : flow.fallback?.key === step.key ? "Fallback" : members ? (flow.kind === "balancer" ? "Load balancer backend" : "Race candidate") : "Unconnected server block";
    const rule = flow.model.trim() === CATCH_ALL ? CATCH_ALL_LABEL : flow.model.trim() || "unnamed rule";
    // what this target is sent for this rule: what its card handles (a card for every other type: not what the other
    // cards handle) that its server serves
    return { flow, step, backend, members, capabilities: targetRequestTypes(cardsOf(allFlows, flow), flow, backend), label: `${role} · ${backend?.name ?? "no server yet"} · rule ${rule}` };
  }, [tuning, allFlows, byId]);

  // Shared blocks: node id -> the steps of other rules drawn as that block.
  const sharers = useMemo(() => {
    const out = new Map<string, Array<{ flow: Flow; step: FlowStep }>>();
    const ids = new Set(laid.nodes.map((n) => n.id));
    for (const flow of flows)
      for (const step of [flow.primary, flow.fallback, ...flow.race]) {
        if (!step?.link || !ids.has(step.link) || ids.has(nodeId.step(flow.key, step.key))) continue;
        out.set(step.link, [...(out.get(step.link) ?? []), { flow, step }]);
      }
    return out;
  }, [flows, laid]);
  const simTone = useCallback(
    (spec: { id: string; flowKey: string }): SimTone | undefined => {
      for (const sim of sims) {
        // a card of a trigger lights its host's trigger block too
        const own = sim.flowKey === spec.flowKey || spec.id.endsWith(":trigger") ? sim.nodes[spec.id] : undefined;
        if (own) return own;
        // a shared block lights up for a test of any rule wired into it
        const via = sharers.get(spec.id)?.find((s) => s.flow.key === sim.flowKey);
        const shared = via ? sim.nodes[nodeId.step(via.flow.key, via.step.key)] : undefined;
        if (shared) return shared;
      }
      return undefined;
    },
    [sims, sharers],
  );

  // Cards of a trigger: what each one handles (the first block after the trigger shows it), and its conflict.
  const handlesByFlow = useMemo(() => {
    const out = new Map<string, CardHandles>();
    for (const f of flows) if (hasCard(f)) out.set(f.key, cardHandles(cardsOf(allFlows, f), f, byId));
    return out;
  }, [flows, allFlows, byId]);
  /** What goes down each trigger -> card wire, as a sentence ("Text to speech for en_US-lessac → piper"). */
  const cableByFlow = useMemo(() => {
    const out = new Map<string, string>();
    for (const f of flows) if (hasCard(f) && !out.has(f.key)) for (const line of cableSummary(cardsOf(allFlows, f), byId)) out.set(line.key, line.text);
    return out;
  }, [flows, allFlows, byId]);
  /** The block of a flow the trigger's wire lands on: the one that shows the card's "Handles". */
  const isCardBlock = (spec: (typeof laid.nodes)[number], flow: Flow) =>
    !flow.standalone &&
    ((spec.type === "server" && spec.slot === "primary" && flow.kind === "direct" && flow.timeout?.placement !== "gate") ||
      (spec.type === "race" && flow.kind === "race") ||
      (spec.type === "balancer" && flow.kind === "balancer") ||
      (spec.type === "group" && flow.kind === "group") ||
      (spec.type === "timeout" && flow.kind === "direct" && flow.timeout?.placement === "gate"));

  // "Race with…" needs the blocks on screen (React Flow's nodes, made from these): passed down as a stable callback.
  const convertRef = useRef<(flow: Flow, to: "race" | "balancer") => void>(() => {});
  const onConvert = useCallback((flow: Flow, to: "race" | "balancer") => convertRef.current(flow, to), []);
  const layoutNodes = useMemo<CanvasNode[]>(() => {
    const list: CanvasNode[] = laid.nodes.map((spec) => {
      const flow = flowsByKey.get(spec.flowKey)!;
      const cards = cardsOf(allFlows, flow);
      const active = activeKey === flow.key || Boolean(sharers.get(spec.id)?.some((s) => s.flow.key === activeKey)) || (spec.type === "trigger" && cards.some((c) => c.key === activeKey));
      const selection = flow.standalone ? null : triggerScope(cards, byId);
      const trigger = spec.type === "trigger" ? { types: triggerTypes(cards, byId), onRequestTypes: typesChange, onRemoveStale: removeStaleTypes } : {};
      const shared: Shared = { flow, backends, allModels, active, dirty: cards.some((c) => dirtyKeys.has(c.key)), workspaces, sim: simTone(spec), onChange: change, onRemoveFlow: removeFlow, onTune: openTuning, handles: isCardBlock(spec, flow) ? handlesByFlow.get(flow.key) : undefined, onMoveType: moveCardType, cardCount: cards.length, onConvert, selection, handled: cardRequestTypes(cards, flow), ...trigger };
      if (spec.type === "trigger") return { id: spec.id, type: "trigger", position: spec.position, data: shared, draggable: true, deletable: false } as TriggerNode;
      if (spec.type === "race") return { id: spec.id, type: "race", position: spec.position, data: shared, draggable: true } as RaceNode;
      if (spec.type === "timeout") return { id: spec.id, type: "timeout", position: spec.position, data: shared, draggable: true } as TimeoutNode;
      if (spec.type === "group") return { id: spec.id, type: "groupBlock", position: spec.position, data: shared, draggable: true } as GroupNode;
      if (spec.type === "balancer") return { id: spec.id, type: "balancer", position: spec.position, data: shared, draggable: true } as BalancerNode;
      const step = [flow.primary, flow.fallback, ...flow.race, ...flow.loose].find((s) => s?.key === spec.stepKey)!;
      const sharedWith = sharers.get(spec.id)?.map((s) => (s.flow.model.trim() === CATCH_ALL ? CATCH_ALL_LABEL : s.flow.model.trim() || "unnamed rule"));
      return { id: spec.id, type: "server", position: spec.position, data: { ...shared, step, slot: spec.slot ?? "loose", sharedWith }, draggable: true } as ServerNode;
    });
    if (showAuto) list.push({ id: AUTO_NODE_ID, type: "auto", position: positions[AUTO_NODE_ID] ?? autoHome, data: { models: autoRouting!.models, servers: autoRouting!.servers, onDelete: autoRouting!.onDelete }, draggable: true, deletable: false } as AutoNode);
    for (const band of laid.bands) list.push({ id: `${BAND_PREFIX}${band.workspace}`, type: "band", position: { x: band.x, y: band.y - 64 }, data: { workspace: band.workspace }, draggable: false, selectable: false, deletable: false, connectable: false } as BandNode);
    for (const t of tests) {
      const connected = connectedOf(t);
      const draft = Boolean(connected && (connected.routeId === null || dirtyKeys.has(connected.key)));
      const selection = selectionOf(connected);
      list.push({ id: testNodeId(t.id), type: "test", position: { x: t.x, y: t.y }, data: { test: t.run, models: allModels, connected, draft, selection, defaultMode: testKindFor(selection), routeLabel: routeLabelOf(t), onChange: (patch) => patchRun(t.id, patch), onSend: () => void sendTest(t.id), onRemove: () => removeTest(t.id) }, draggable: true } as TestNode);
    }
    return list;
  }, [laid, flowsByKey, allFlows, byId, backends, allModels, activeKey, dirtyKeys, workspaces, simTone, sharers, change, removeFlow, openTuning, handlesByFlow, moveCardType, onConvert, typesChange, removeStaleTypes, showAuto, autoRouting, positions, autoHome, tests, connectedOf, selectionOf, routeLabelOf, patchRun, sendTest, removeTest]);

  // React Flow owns the node objects (measured size, selection, the position while dragging). Every new layout
  // is merged into them instead of replacing them, so a health check, a WebSocket event or a reload of the rules
  // never hides or resets a block the user is building.
  const [nodes, setNodes, applyNodeChanges] = useNodesState<CanvasNode>(layoutNodes);
  useEffect(() => {
    setNodes((previous) => mergeNodes(previous, layoutNodes, (old) => old.dragging === true));
  }, [layoutNodes, setNodes]);
  const onNodesChange = useCallback((changes: NodeChange<CanvasNode>[]) => applyNodeChanges(changes.filter((c) => c.type !== "remove")), [applyNodeChanges]);
  const [selectedEdges, setSelectedEdges] = useState<ReadonlySet<string>>(new Set());
  const onEdgesChange = useCallback((changes: EdgeChange<WireEdge>[]) => {
    const selections = changes.filter((c) => c.type === "select");
    if (!selections.length) return;
    setSelectedEdges((previous) => {
      const next = new Set(previous);
      for (const c of selections) {
        if (c.type !== "select") continue;
        if (c.selected) next.add(c.id);
        else next.delete(c.id);
      }
      return next;
    });
  }, []);

  const edgeMeta = useMemo(() => new Map(laid.edges.map((e) => [e.id, e])), [laid]);
  /** Remove one connection (Delete key on a selected wire, or the × on its midpoint). */
  const deleteEdge = useCallback(
    (edgeId: string) => {
      if (edgeId.startsWith("test-wire:")) {
        trackTests();
        patchBlock(edgeId.slice("test-wire:".length), (t) => ({ ...t, target: null, targetModel: undefined }));
        return;
      }
      const meta = edgeMeta.get(edgeId);
      const flow = meta && flowsByKey.get(meta.flowKey);
      if (meta && flow) change(disconnectEdge(flow, meta.kind, meta.stepKey));
      setSelectedEdges((previous) => {
        if (!previous.has(edgeId)) return previous;
        const next = new Set(previous);
        next.delete(edgeId);
        return next;
      });
    },
    [edgeMeta, flowsByKey, change, patchBlock, trackTests],
  );

  const edges = useMemo<WireEdge[]>(() => {
    const list: WireEdge[] = laid.edges.map((e) => {
      const tone = sims.find((sim) => sim.flowKey === e.flowKey && sim.edges[e.id])?.edges[e.id];
      return {
        id: e.id,
        source: e.source,
        sourceHandle: e.sourceHandle,
        target: e.target,
        targetHandle: e.targetHandle,
        type: "wire",
        zIndex: tone ? 1 : 0,
        data: { kind: e.kind, sim: tone, onDelete: deleteEdge, ...(e.kind.startsWith("trigger->") && handlesByFlow.get(e.flowKey) ? { handles: handlesByFlow.get(e.flowKey)!.handles, summary: cableByFlow.get(e.flowKey), conflict: Boolean(handlesByFlow.get(e.flowKey)!.conflict) } : {}) },
        markerEnd: { type: MarkerType.ArrowClosed, color: tone ? SIM_COLOR[tone] : WIRE_STYLE[e.kind].stroke },
      };
    });
    // The wire the user dragged from each Test Request block into a trigger; it lights up while that flow is tested.
    for (const t of tests) {
      if (!t.target || !flowsByKey.has(t.target)) continue;
      const test = t.run;
      const tone: SimTone | undefined = test.status === "idle" || test.flowKey !== t.target ? undefined : test.status === "running" ? "request" : test.error || (test.result?.status_code ?? 200) >= 400 ? "failed" : "done";
      list.push({ id: testWireId(t.id), source: testNodeId(t.id), sourceHandle: "out", target: `${t.target}:trigger`, targetHandle: "test", type: "wire", zIndex: tone ? 1 : 0, data: { kind: "test", sim: tone, onDelete: deleteEdge }, markerEnd: { type: MarkerType.ArrowClosed, color: tone ? SIM_COLOR[tone] : TEST_COLOR } });
    }
    return list.map((edge) => (selectedEdges.has(edge.id) ? { ...edge, selected: true } : edge));
  }, [laid, sims, tests, flowsByKey, selectedEdges, deleteEdge, handlesByFlow, cableByFlow]);

  const onConnect = useCallback(
    (c: Connection) => {
      // Test Request ➔ Incoming Model Request: the test now targets that flow and takes over its model.
      if (isTestNode(c.source)) {
        const hit = c.target ? parseNodeId(c.target) : null;
        const flow = hit?.kind === "trigger" ? flowsByKey.get(hit.flowKey) : undefined;
        if (flow) connectTest(c.source!.slice("test:".length), flow);
        else setNotice({ text: "A Test Request block's Send Test ➔ goes into the ⬅ Test Input port of an Incoming Model Request block.", tone: "warning" });
        return;
      }
      // A wire is never refused silently: whatever does not connect says why, in the readout.
      const refuse = (text: string) => setNotice({ text, tone: "warning" });
      const src = c.source ? parseNodeId(c.source) : null;
      const dst = c.target ? parseNodeId(c.target) : null;
      if (!src || !dst) return refuse("That is not a block this canvas knows: drop the wire on a block.");
      if (dst.kind === "trigger") return refuse("An Incoming Model Request block is where a rule starts: wire its Route to ➔ port into a block instead (Test Request blocks go into its ⬅ Test Input).");
      const flow = flowsByKey.get(src.flowKey);
      if (!flow) return refuse("That block is not on this canvas any more.");
      const target = dst.kind === "step" ? dst.stepKey! : dst.kind;
      const handle: FlowHandle | null =
        src.kind === "trigger" ? "trigger:out"
        : src.kind === "balancer" ? "balancer:out"
        : src.kind === "race" ? (c.sourceHandle === "unavailable" ? "race:unavailable" : "race:out")
        : src.kind === "timeout" ? (c.sourceHandle === "primary" ? "timeout:primary" : "timeout:slow")
        : src.kind === "group" ? "group:unavailable"
        : c.sourceHandle === "unavailable" ? "server:unavailable" : null;
      if (!handle) return refuse("Drag from a block's output port (on its right) into another block.");
      const source = { handle, stepKey: src.stepKey };
      const cards = cardsOf(allFlows, flow);
      const done = (wired: { refused?: string; note?: string }, key: string) => {
        if (wired.note) setNotice({ text: wired.note, tone: "info" });
        onActivate(key);
      };
      if (handle === "trigger:out" && cards.some(hasCard)) {
        // The trigger already has a card: the block it is wired into becomes another card (one rule for the request
        // types that card handles). Never a race and never merged into the cards there are.
        const result = wireCard(allFlows, flow, { nodeId: c.target!, flowKey: dst.flowKey, kind: dst.kind, stepKey: dst.stepKey }, byId, (id) => nodes.find((n) => n.id === id)?.position);
        if ("refused" in result) return refuse(result.refused);
        // the other cards' lists already include what the new card took over: no second round of withServers
        for (const f of result.changes) if (f.key !== result.card.key && allFlows.some((a) => a.key === f.key)) change(f, false);
        onChange(result.card);
        setNotice({ text: addedCardNote(cards, result, byId, flow.model.trim() || "this trigger"), tone: "info" });
        onActivate(result.card.key);
        return;
      }
      if (src.flowKey !== dst.flowKey) {
        const other = flowsByKey.get(dst.flowKey);
        if (!other) return refuse("That block is not on this canvas any more.");
        if (!other.standalone) {
          // A Route to Server block of another rule: this rule is wired into the same block (no duplicate block).
          const host = dst.kind === "step" ? findStep(other, dst.stepKey!) : null;
          if (!host || host.slot === "loose") return refuse(`That block belongs to the rule for ${other.model.trim() || "another model"}: only its wired Route to Server blocks can be shared.`);
          const wired = linkBlockWhy(flow, source, host.step, c.target!);
          if (wired.refused) return refuse(wired.refused);
          change(wired.flow);
          return done(wired, flow.key);
        }
        // A wire into a standalone block (dropped without a trigger): its blocks join this flow where they stand.
        const wired = connectAcrossWhy(flow, source, other, target, (id) => nodes.find((n) => n.id === id)?.position ?? laid.nodes.find((n) => n.id === id)?.position);
        if (wired.refused) return refuse(wired.refused);
        change(wired.flow);
        onDiscard(other);
        return done(wired, flow.key);
      }
      const wired = connect(flow, source, target);
      if (wired.refused) return refuse(wired.refused);
      change(wired.flow);
      done(wired, flow.key);
    },
    [flowsByKey, allFlows, byId, laid, nodes, change, onChange, onDiscard, onActivate, connectTest],
  );

  // A wire React Flow refused itself (`wireFits`) never reaches onConnect: let go on a port, it is told why there too.
  const onConnectEnd = useCallback(
    (_event: MouseEvent | TouchEvent, state: FinalConnectionState) => {
      if (state.isValid !== false || !state.fromNode || !state.toNode) return;
      onConnect({ source: state.fromNode.id, sourceHandle: state.fromHandle?.id ?? null, target: state.toNode.id, targetHandle: state.toHandle?.id ?? null });
    },
    [onConnect],
  );

  const onEdgesDelete: OnEdgesDelete = useCallback((deleted) => deleted.forEach((edge) => deleteEdge(edge.id)), [deleteEdge]);

  const onNodesDelete: OnNodesDelete = useCallback(
    (deleted) => {
      for (const node of deleted) {
        if (isTestNode(node.id)) {
          removeTest(node.id.slice("test:".length));
          continue;
        }
        const parsed = parseNodeId(node.id);
        const flow = parsed && flowsByKey.get(parsed.flowKey);
        if (!parsed || !flow) continue;
        if (parsed.kind === "step") change(removeStep(flow, parsed.stepKey!));
        else if (parsed.kind === "race") change(removeRaceBlock(flow));
        else if (parsed.kind === "balancer") change(removeBalancerBlock(flow));
        else if (parsed.kind === "group") change(removeGroupBlock(flow));
        else if (parsed.kind === "timeout") change(removeTimeoutBlock(flow));
      }
    },
    [flowsByKey, change, removeTest],
  );

  /** Where a clicked palette block lands: the middle of what the user is looking at, cascading a little. */
  const viewportSpot = useCallback((): FlowPosition | undefined => {
    const rect = canvasRef.current?.getBoundingClientRect();
    if (!rect || !rect.width || !rect.height) return undefined;
    const step = (cascade.current++ % 6) * 36;
    const center = screenToFlowPosition({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 });
    return { x: center.x + step, y: center.y - 140 + step };
  }, [screenToFlowPosition]);

  /** Every block on screen as a box (measured by React Flow, else its usual size): where nothing new may land. */
  const takenBoxes = useCallback(
    (except?: string) =>
      nodes
        .filter((n) => !n.id.startsWith(BAND_PREFIX) && n.id !== except)
        .map((n) => ({ x: n.position.x, y: n.position.y, w: n.measured?.width ?? (isTestNode(n.id) ? TEST_NODE_W : n.type === "auto" ? NODE_W + 140 : NODE_W), h: n.measured?.height ?? NODE_H })),
    [nodes],
  );
  /** Every block keeps the spot it has on screen: a new block or a new card never makes another one move. */
  const pinEverything = useCallback(() => storePositions((p) => pinPositions(p, nodes.filter((n) => !isTestNode(n.id) && !n.id.startsWith(BAND_PREFIX)).map(toStored), [])), [nodes, storePositions, toStored]);

  const addBlock = useCallback(
    (type: BlockType, pos?: FlowPosition) => {
      // Dropped: where the user let go (the block centred under the pointer), or the nearest free spot when that is
      // on another block. Clicked: in the middle of the visible canvas, on a free spot. Nothing else moves, nothing is
      // wired and nothing is raced or balanced on its own.
      const spot = pos ?? viewportSpot();
      const taken = takenBoxes();
      pinEverything();
      if (type === "test") {
        // Any number of Test Request blocks, each with its own run. Clicked (never dropped) with a rule selected: wired
        // into that rule, which the readout says (Ctrl+Z takes it back).
        const selected = !pos && activeKey ? flowsByKey.get(activeKey) : undefined;
        const at = spot ? freeSpot({ x: spot.x - TEST_NODE_W / 2, y: spot.y - 20 }, { w: TEST_NODE_W, h: 520 }, taken) : { x: -TEST_NODE_W - 120, y: 0 };
        trackTests();
        setTests((list) => [...list, { id: newTestId(), ...at, target: selected?.key ?? null, targetModel: selected?.model.trim(), run: { ...EMPTY_TEST } }]);
        if (selected) setNotice({ text: `The Test Request block is wired into the selected rule (${selected.model.trim() || "unnamed"}): drag its wire elsewhere, or press Ctrl+Z.`, tone: "info" });
        return;
      }
      // Every block lands on its own, in the open workspace tab. Route to Server, Race Servers and Timeout come
      // without any trigger: the user wires an Incoming Model Request block's "Route to ➔" into them when ready.
      const at = spot ? freeSpot({ x: spot.x - NODE_W / 2, y: spot.y - 20 }, { w: NODE_W, h: NODE_H }, taken) : undefined;
      const flow = type === "trigger" ? newFlow({ workspace: targetWorkspace, triggerPos: at }) : standaloneBlock(type, targetWorkspace, at);
      onChange(flow);
      onActivate(flow.key);
    },
    [activeKey, flowsByKey, onChange, onActivate, targetWorkspace, viewportSpot, takenBoxes, pinEverything, trackTests],
  );

  /** "Race with…" / "Load-balance with…": a Race or Load Balancer block takes the server's place in front of it, the
   * server moves one column on, and a second (blank) server joins it. Explicit, and one step of the undo. */
  const convertCard = useCallback(
    (flow: Flow, to: "race" | "balancer") => {
      if (flow.kind !== "direct" || !flow.primary) return;
      const primaryId = nodeId.step(flow.key, flow.primary.key);
      const at = nodes.find((n) => n.id === primaryId)?.position ?? laid.nodes.find((n) => n.id === primaryId)?.position ?? { x: 0, y: 0 };
      const size = { w: NODE_W, h: NODE_H };
      const taken = [...takenBoxes(primaryId), { x: at.x, y: at.y, ...size }];
      const serverAt = freeSpot({ x: at.x + COLUMN_X[1], y: at.y }, size, taken);
      const blankAt = freeSpot({ x: serverAt.x, y: serverAt.y + RACE_STEP_H }, size, [...taken, { ...serverAt, ...size }]);
      const server = { ...flow.primary, timeoutSeconds: undefined };
      const blank = newStep();
      const next: Flow =
        to === "race"
          ? { ...flow, kind: "race", primary: null, race: [server, blank], raceStrategy: flow.raceStrategy ?? "complete" }
          : { ...flow, kind: "balancer", primary: null, fallback: null, race: [server, blank], loose: [...flow.loose, ...(flow.fallback ? [flow.fallback] : [])], balancer: {} };
      const blockId = to === "race" ? nodeId.race(flow.key) : nodeId.balancer(flow.key);
      pinEverything();
      storePositions((p) => ({ ...p, [blockId]: at, [primaryId]: serverAt, [nodeId.step(flow.key, blank.key)]: blankAt }));
      onChange(next);
      onActivate(flow.key);
      const notes = [
        to === "race" ? "Race block added: pick the second server to race." : "Load Balancer added: pick the second backend.",
        to === "balancer" && flow.fallback ? "A load balancer has no backup port: the backup server is now unconnected." : "",
        flow.timeout ? "A Timeout block works with Route to Server blocks only: remove it, or the new block." : "",
      ].filter(Boolean);
      setNotice({ text: notes.join(" "), tone: notes.length > 1 ? "warning" : "info" });
    },
    [nodes, laid, takenBoxes, pinEverything, storePositions, onChange, onActivate],
  );

  convertRef.current = convertCard;

  /** Ctrl/Cmd+Z, the toolbar's Undo: back to before the last canvas action. */
  const undo = useCallback(() => {
    const step = undoStack.current.pop();
    setUndoDepth(undoStack.current.length);
    if (!step) return;
    replaying.current = true;
    try {
      for (const [key, before] of step.flows) {
        const now = allFlowsRef.current.find((f) => f.key === key);
        if (before) rawOnChange(before);
        else if (now) rawOnDiscard(now);
      }
      if (step.positions) {
        setPositions(step.positions);
        savePositions(step.positions);
      }
      if (step.tests) setTests(step.tests);
    } finally {
      replaying.current = false;
    }
    setNotice({ text: "Undone.", tone: "info" });
  }, [rawOnChange, rawOnDiscard]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.key.toLowerCase() !== "z") return;
      const focused = document.activeElement as HTMLElement | null;
      // a text field keeps its own undo; a dialog or another part of the page is not the canvas
      if (focused && (focused.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(focused.tagName))) return;
      if (focused && focused !== document.body && !rootRef.current?.contains(focused)) return;
      if (!undoStack.current.length) return;
      e.preventDefault();
      undo();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [undo]);

  /** "Auto-Arrange": tidy every rule of this view into its own band (only when the user asks for it). */
  const arrange = useCallback(() => {
    const tidy = autoArrange(flows);
    if (showAuto) tidy[AUTO_NODE_ID] = { x: 0, y: Math.max(0, ...Object.values(tidy).map((p) => p.y)) + NODE_H + AUTO_GAP };
    storePositions((p) => ({ ...p, ...tidy }));
    setTimeout(() => void fitView({ padding: 0.2, maxZoom: 1, duration: 250 }), 30);
  }, [flows, showAuto, storePositions, fitView]);

  /** Every card of a trigger saved in one go: each keeps its blocks' spots, and the trigger block stays where it was
   * whichever rule hosts it now (the one for every other request type, else the oldest). */
  const saveCards = useCallback(
    async (cards: Flow[]) => {
      const saved = await onSaveCards?.(cards);
      if (!saved) return;
      clearUndo();
      storePositions((p) => {
        const trigger = p[nodeId.trigger(cards[0].key)] ?? cards[0].triggerPos;
        let next = p;
        cards.forEach((card, i) => {
          if (saved[i]) next = migratePositions(next, card, flowFromRoute(saved[i], timeoutStyleOf(card) ?? undefined));
        });
        const byAge = [...saved].sort((a, b) => a.id - b.id);
        const host = byAge.find((r) => !r.applies_to?.length) ?? byAge[0];
        return trigger && host ? { ...next, [nodeId.trigger(`route-${host.id}`)]: trigger } : next;
      });
    },
    [onSaveCards, storePositions, clearUndo],
  );

  /** Saving gives a draft new keys (route-N): its blocks keep the spots the user gave them. */
  const save = useCallback(
    async (flow: Flow) => {
      const saved = await onSave(flow);
      if (!saved) return;
      clearUndo();
      const stored = flowFromRoute(saved, timeoutStyleOf(flow) ?? undefined);
      storePositions((p) => migratePositions(p, flow, stored));
    },
    [onSave, storePositions, clearUndo],
  );

  const startDrag = (e: DragEvent<HTMLButtonElement>, type: BlockType) => {
    e.dataTransfer.setData(DND_TYPE, type);
    e.dataTransfer.effectAllowed = "move";
  };
  const onDrop = useCallback(
    (e: DragEvent) => {
      e.preventDefault();
      const type = e.dataTransfer.getData(DND_TYPE) as BlockType;
      if (!type) return;
      addBlock(type, screenToFlowPosition({ x: e.clientX, y: e.clientY }));
    },
    [addBlock, screenToFlowPosition],
  );

  const active = activeKey ? flowsByKey.get(activeKey) : undefined;
  // Every card of the active trigger is saved together (one rule each, in one transaction).
  const activeCards = active ? cardsOf(allFlows, active) : [];
  const several = activeCards.length > 1;
  const compiled = active ? (several ? compileCards(activeCards, byId) : compileFlow(active, byId)) : null;
  const savable = Boolean(compiled && ("inputs" in compiled ? compiled.inputs : compiled.input));
  const activeDirty = activeCards.some((c) => dirtyKeys.has(c.key));
  const activeSaving = activeCards.some((c) => c.key === savingKey);
  const sentence = active ? describeFlow(active, byId) : null;
  // what goes down each wire of the active trigger, one line per card
  const cables = active && !active.standalone ? cableSummary(activeCards, byId) : [];
  // Tabs count rules; a block that is still waiting for its trigger is not one yet.
  const countIn = (name: string | null) => flowsInWorkspace(allFlows, name).filter((f) => !f.standalone).length;
  const ruleCount = flows.filter((f) => !f.standalone).length;
  const tabClass = (on: boolean) => cn("inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors", on ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground");

  return (
    <div ref={rootRef} className={cn("grid", fullscreen ? "h-full grid-rows-[auto_1fr]" : "")}>
      {/* workspace tabs */}
      <div className="flex flex-wrap items-center gap-1 border-b border-border bg-card px-3 py-2" role="tablist" aria-label="Flow workspaces">
        <span className="mr-1 inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground" title="Workspaces & Flows">
          <GitBranch className="h-3.5 w-3.5" aria-hidden /> Workspaces
        </span>
        <button type="button" role="tab" aria-selected={workspace === null} title="Show the flows of every workspace" className={tabClass(workspace === null)} onClick={() => selectTab(ALL_FLOWS)}>
          All Flows <span className="font-mono opacity-70">{countIn(null)}</span>
        </button>
        {workspaces.map((name) => (
          <span key={name} className="inline-flex items-center">
            <button type="button" role="tab" aria-selected={workspace === name} title={`Show only the flows filed under “${name}”`} className={tabClass(workspace === name)} onClick={() => selectTab(name)}>
              {name} <span className="font-mono opacity-70">{countIn(name)}</span>
            </button>
            {name !== DEFAULT_WORKSPACE && (onDeleteWorkspace || flowsInWorkspace(allFlows, name).length === 0) && (
              <button
                type="button"
                aria-label={`Delete workspace ${name}`}
                title={flowsInWorkspace(allFlows, name).length ? `Delete “${name}” and its ${countIn(name)} rule${countIn(name) === 1 ? "" : "s"}` : "Remove this empty workspace"}
                className="-ml-0.5 mr-1 rounded p-1 text-muted-foreground hover:bg-red-500/10 hover:text-red-500"
                onClick={() => requestRemove(name)}
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </span>
        ))}
        {naming === null ? (
          <button type="button" title="Create a new workspace tab to group flows" className={cn(tabClass(false), "border border-dashed border-border")} onClick={() => setNaming("")}>
            <Plus className="h-3.5 w-3.5" /> New Workspace
          </button>
        ) : (
          <form
            className="flex items-center gap-1"
            onSubmit={(e) => {
              e.preventDefault();
              createWorkspace();
            }}
          >
            <input
              autoFocus
              aria-label="New workspace name"
              value={naming}
              maxLength={64}
              onChange={(e) => setNaming(e.target.value)}
              onKeyDown={(e) => e.key === "Escape" && setNaming(null)}
              placeholder="Workspace name, e.g. Coding"
              className="h-7 w-36 rounded-md border border-input bg-background px-2 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            />
            <Button type="submit" size="sm" className="h-7 px-2 text-xs" disabled={!naming.trim()}>
              Create
            </Button>
            <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => setNaming(null)}>
              Cancel
            </Button>
          </form>
        )}
        <span className="ml-auto text-[11px] text-muted-foreground">{workspace === null ? `showing every workspace · new blocks are filed under “${DEFAULT_WORKSPACE}”` : `new blocks and saved rules are filed under “${workspace}”`}</span>
      </div>

      {/* the palette always sits beside the canvas: expanded, or a rail of icons where room is short */}
      <div className={cn("grid grid-cols-[auto_minmax(0,1fr)]", fullscreen && "min-h-0")}>
        <aside
          id="block-palette"
          aria-label="Building blocks"
          className={cn("grid content-start border-r border-border bg-card", paletteOpen ? "w-[280px] gap-2 p-3 pr-2" : "w-12 justify-items-center gap-1.5 px-1.5 py-2", fullscreen ? "min-h-0 overflow-y-auto" : "h-[calc(100vh-16rem)] min-h-[520px] overflow-y-auto")}
          data-testid="block-palette"
          data-state={paletteOpen ? "open" : "rail"}
        >
          {paletteOpen ? (
            <>
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                <GripVertical className="h-3.5 w-3.5" /> Building blocks
                <Button variant="ghost" size="icon-sm" className="ml-auto h-7 w-7" aria-label="Collapse building blocks" aria-expanded aria-controls="block-palette" title="Fold the palette into a rail of icons" onClick={togglePalette}>
                  <PanelLeftClose className="h-4 w-4" />
                </Button>
              </div>
              {PALETTE.map((block) => (
                <button
                  key={block.type}
                  type="button"
                  draggable
                  onDragStart={(e) => startDrag(e, block.type)}
                  onClick={() => addBlock(block.type)}
                  className={cn("flex cursor-grab items-start gap-3 rounded-lg border p-3 text-left transition-colors hover:bg-accent/60 active:cursor-grabbing", block.accent)}
                  aria-label={`Add ${block.title}`}
                >
                  <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-current font-mono text-xs font-bold">{block.step}</span>
                  <span className="min-w-0">
                    <span className="flex items-center gap-1.5 text-sm font-medium text-foreground">
                      <block.icon className="h-3.5 w-3.5 shrink-0" /> {block.title}
                    </span>
                    <span className="mt-0.5 block text-[11px] text-muted-foreground">{block.hint}</span>
                  </span>
                </button>
              ))}
              <p className="mt-1 text-[11px] text-muted-foreground">
                <MousePointerClick className="mr-1 inline h-3 w-3" /> Click or drag a block onto the canvas: each one lands on its own and can be moved freely. Wire a trigger's <span className="text-cyan-600 dark:text-cyan-500">Route to ➔</span> into a server or race block, and <span className="text-amber-600 dark:text-amber-500">If Offline / Fails ➔</span> into a backup server.
              </p>
              <Button variant="secondary" size="sm" onClick={() => onOpenBuilder(targetWorkspace)}>
                <Sparkles className="h-3.5 w-3.5" /> Prefer a form? New Routing Rule
              </Button>
            </>
          ) : (
            <>
              <Button variant="ghost" size="icon-sm" aria-label="Expand building blocks" aria-expanded={false} aria-controls="block-palette" title="Show the building blocks with their names and hints" onClick={togglePalette}>
                <PanelLeftOpen className="h-4 w-4" />
              </Button>
              {/* the same buttons, names and drag as expanded; the hint moves to the tooltip */}
              {PALETTE.map((block) => (
                <button
                  key={block.type}
                  type="button"
                  draggable
                  onDragStart={(e) => startDrag(e, block.type)}
                  onClick={() => addBlock(block.type)}
                  className={cn("flex h-9 w-9 cursor-grab items-center justify-center rounded-lg border transition-colors hover:bg-accent/60 active:cursor-grabbing", block.accent)}
                  aria-label={`Add ${block.title}`}
                  title={`${block.step}. ${block.title}: ${block.hint}`}
                >
                  <block.icon className="h-4 w-4" />
                </button>
              ))}
              <Button variant="secondary" size="icon-sm" className="mt-1" aria-label="Prefer a form? New Routing Rule" title="Prefer a form? New Routing Rule" onClick={() => onOpenBuilder(targetWorkspace)}>
                <Sparkles className="h-3.5 w-3.5" />
              </Button>
            </>
          )}
        </aside>

        {/* canvas: dotted background, blocks and wires only */}
        <div ref={canvasRef} className={cn("rflow-canvas relative min-w-0", fullscreen ? "h-full min-h-0" : "h-[calc(100vh-16rem)] min-h-[520px]")} onDragOver={(e) => e.preventDefault()} onDrop={onDrop} data-testid="flow-canvas">
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            onConnect={onConnect}
            onConnectEnd={onConnectEnd}
            isValidConnection={wireFits}
            onEdgesDelete={onEdgesDelete}
            onNodesDelete={onNodesDelete}
            onNodeClick={(_, node) => {
              const parsed = node.id.startsWith(BAND_PREFIX) ? null : parseNodeId(node.id);
              if (parsed) onActivate(parsed.flowKey);
            }}
            onEdgeClick={(_, edge) => {
              const meta = edgeMeta.get(edge.id);
              if (meta) onActivate(meta.flowKey);
            }}
            onNodeDragStop={(_, node, dragged) => {
              const all = dragged.length ? dragged : [node];
              const moved = all.filter((n) => !isTestNode(n.id));
              if (all.some((n) => isTestNode(n.id))) trackTests();
              for (const t of all.filter((n) => isTestNode(n.id))) patchBlock(t.id.slice("test:".length), (b) => ({ ...b, x: t.position.x, y: t.position.y }));
              if (!moved.length) return;
              // Free 2D placement, per node id: the dragged blocks stay exactly where they were let go, and every
              // other block is pinned where it is on screen, so nothing is re-laid, pushed or snapped around them.
              storePositions((p) => pinPositions(p, nodes.filter((n) => !isTestNode(n.id) && !n.id.startsWith(BAND_PREFIX)).map(toStored), moved.map(toStored)));
              const parsed = parseNodeId(node.id);
              if (parsed) onActivate(parsed.flowKey);
            }}
            onPaneClick={() => onActivate(null)}
            fitView
            fitViewOptions={{ padding: 0.2, maxZoom: 1 }}
            minZoom={0.2}
            maxZoom={2.0}
            panOnScroll
            panOnDrag
            zoomOnPinch
            selectionOnDrag={false}
            connectionLineStyle={{ stroke: "#34d399", strokeWidth: 2.5 }}
            deleteKeyCode={["Backspace", "Delete"]}
            proOptions={{ hideAttribution: true }}
            colorMode={theme}
            nodesConnectable
            nodesDraggable
            elementsSelectable
            zoomOnDoubleClick={false}
          >
            <Background variant={BackgroundVariant.Dots} gap={24} size={1.2} color={theme === "light" ? "#cbd5e1" : undefined} />
            <Controls showInteractive={false} position="top-left" />
          </ReactFlow>
          {/* toolbar */}
          <div className="absolute right-3 top-3 flex items-center gap-1 rounded-lg border border-border bg-background/90 p-1 shadow-md backdrop-blur">
            <Button variant="ghost" size="icon-sm" aria-label="Undo" title="Undo the last canvas action (Ctrl+Z)" onClick={undo} disabled={undoDepth === 0} data-testid="canvas-undo">
              <Undo2 className="h-4 w-4" />
            </Button>
            <Button variant="ghost" size="sm" className="h-8 gap-1.5 px-2 text-xs" aria-label="Auto-Arrange" title="Tidy every rule of this view into its own row (blocks you placed by hand are moved)" onClick={arrange}>
              <LayoutDashboard className="h-4 w-4" /> Auto-Arrange
            </Button>
            <Button variant="ghost" size="icon-sm" aria-label="Fit view" title="Zoom to fit every block into view" onClick={() => void fitView({ padding: 0.2, maxZoom: 1, duration: 250 })}>
              <Scan className="h-4 w-4" />
            </Button>
            <Button variant="ghost" size="icon-sm" aria-label={fullscreen ? "Exit fullscreen" : "Fullscreen"} title={fullscreen ? "Exit fullscreen (Esc)" : "Fullscreen builder"} aria-pressed={fullscreen} onClick={onToggleFullscreen}>
              {fullscreen ? <Minimize2 className="h-4 w-4" /> : <Maximize2 className="h-4 w-4" />}
            </Button>
          </div>
          {flows.length === 0 && tests.length === 0 && !showAuto && <EmptyCanvasCard workspace={workspace} strict={autoRouting ? !autoRouting.enabled : false} />}
          <div className="absolute inset-x-3 bottom-3 grid gap-2">
            {/* live readout */}
            <div className="rounded-lg border border-border bg-background/95 p-3 shadow-lg backdrop-blur" data-testid="flow-readout">
              {notice && (
                <p role="status" data-testid="canvas-notice" className={cn("mb-2 flex items-start gap-1.5 rounded-md border px-2 py-1.5 text-xs", notice.tone === "warning" ? "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300" : "border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-300")}>
                  {notice.tone === "warning" ? <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden /> : null}
                  <span className="min-w-0 flex-1">{notice.text}</span>
                  <button type="button" aria-label="Dismiss" className="shrink-0 rounded p-0.5 hover:bg-background/60" onClick={() => setNotice(null)}>
                    <X className="h-3 w-3" />
                  </button>
                </p>
              )}
              {active && sentence ? (
                <div className="flex flex-wrap items-center gap-3">
                  <div className="min-w-0 flex-[1_1_18rem]">
                    {cables.length > 0 && (
                      <ul className="mb-1 grid gap-0.5 text-xs font-medium text-foreground" data-testid="readout-cables">
                        {cables.map((line) => (
                          <li key={line.key} className={cn(line.key === active.key ? "text-foreground" : "text-muted-foreground")}>
                            {line.text}
                          </li>
                        ))}
                      </ul>
                    )}
                    <RuleSentence sentence={sentence} />
                    {several && <p className="mt-0.5 text-[11px] text-muted-foreground" data-testid="readout-cards">One of {activeCards.length} cards of this trigger: they are saved together.</p>}
                    {compiled && compiled.problems.length > 0 && <p className="mt-1 text-xs text-amber-600 dark:text-amber-500">{compiled.problems[0]}</p>}
                    {compiled && compiled.problems.length === 0 && compiled.notes?.map((note) => (
                      <p key={note} className="mt-1 text-xs text-amber-600 dark:text-amber-500" data-testid="readout-left-out">
                        {note}
                      </p>
                    ))}
                  </div>
                  {/* wraps under the sentence (and within itself) on a narrow canvas: never clipped */}
                  <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
                    <WorkspaceSelect flow={active} workspaces={workspaces} onChange={onChange} />
                    {activeDirty ? (
                      <>
                        {dirtyKeys.has(active.key) && (
                          <Button size="sm" variant="ghost" onClick={() => onDiscard(active)} disabled={activeSaving}>
                            {active.routeId === null ? "Discard" : "Revert"}
                          </Button>
                        )}
                        <Button
                          size="sm"
                          onClick={() => void (several ? saveCards(activeCards.map((c) => (c.workspace ? c : { ...c, workspace: targetWorkspace }))) : save(active.workspace ? active : { ...active, workspace: targetWorkspace }))}
                          disabled={!savable || activeSaving}
                        >
                          {activeSaving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />} {several ? "Save cards" : active.routeId === null ? "Save rule" : "Save changes"}
                        </Button>
                      </>
                    ) : (
                      <>
                        <Badge variant="success">saved</Badge>
                        <Button size="sm" variant="ghost" className="text-red-600 dark:text-red-500 hover:text-red-500" aria-label="Delete rule" onClick={() => onDelete(active, "card")}>
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </>
                    )}
                  </div>
                </div>
              ) : (
                <p className="text-xs text-muted-foreground">Select a rule on the canvas to see it in plain English. {ruleCount === 0 ? (autoRouting && !autoRouting.enabled ? "No rules yet: Smart Auto-Routing is deleted, so no model is routed." : "No custom rules yet: smart auto-routing handles everything.") : `${ruleCount} rule${ruleCount === 1 ? "" : "s"} on the canvas.`}</p>
              )}
            </div>
          </div>
        </div>
      </div>
      <AdvancedSettingsDrawer
        open={tuned !== null}
        onOpenChange={(o) => !o && setTuning(null)}
        target={tuned?.label ?? ""}
        backend={tuned?.backend}
        settings={tuned?.step.settings}
        onApply={(settings) => tuned && change(setStepSettings(tuned.flow, tuned.step.key, settings))}
        onCopyToMembers={tuned?.members && tuned.members.length > 1 ? (settings) => change(copySettingsToMembers(setStepSettings(tuned.flow, tuned.step.key, settings), tuned.step.key)) : undefined}
        memberCount={tuned?.members?.length}
        capabilities={tuned?.capabilities}
      />
      <ConfirmDialog
        open={switching !== null}
        onOpenChange={(o) => !o && setSwitching(null)}
        title={`Switch off ${switching?.label ?? ""} for “${switching?.model || "this trigger"}”?`}
        description="Requests of that type for this name then follow the * rule or Smart Auto-Routing, like any type no card of a name handles."
        confirmLabel="Switch off"
        onConfirm={confirmSwitch}
      >
        <ul className="grid list-disc gap-1 pl-5 text-sm text-foreground" data-testid="switch-off-list">
          {switching?.plan.emptied.map((r) => (
            <li key={r.key}>
              The {r.name} card stops handling {requestTypesLabel(r.lost)}
              <span className="text-amber-600 dark:text-amber-400">: it would handle nothing, so it cannot be saved until it handles a type again (or remove it)</span>.
            </li>
          ))}
        </ul>
      </ConfirmDialog>
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && !removingBusy && setRemoving(null)}
        title={`Delete the “${removing ?? ""}” workspace?`}
        description={removing !== null ? `Its ${countIn(removing)} rule${countIn(removing) === 1 ? "" : "s"} (and any unsaved blocks in it) are deleted as well. Requests for those models fall back to smart auto-routing.` : undefined}
        confirmLabel="Delete workspace"
        destructive
        busy={removingBusy}
        onConfirm={confirmRemove}
      />
    </div>
  );
}

export function FlowCanvas(props: FlowCanvasProps) {
  const [fullscreen, setFullscreen] = useState(false);
  useEffect(() => {
    if (!fullscreen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setFullscreen(false);
    };
    window.addEventListener("keydown", onKey);
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = previous;
    };
  }, [fullscreen]);
  return (
    <div className={cn(fullscreen ? "fixed inset-0 z-50 bg-background" : "overflow-hidden rounded-xl border border-border bg-card/40", props.className)} data-fullscreen={fullscreen || undefined}>
      <ReactFlowProvider>
        <CanvasInner {...props} fullscreen={fullscreen} onToggleFullscreen={() => setFullscreen((f) => !f)} />
      </ReactFlowProvider>
    </div>
  );
}
