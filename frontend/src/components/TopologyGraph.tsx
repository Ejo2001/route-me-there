import {
  BaseEdge,
  ControlButton,
  Controls,
  EdgeLabelRenderer,
  getBezierPath,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useNodesState,
  useReactFlow,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeChange,
  type NodeDimensionChange,
  type NodeProps,
  type NodeTypes,
  type EdgeTypes,
  type Rect,
} from "@xyflow/react";
import { motion } from "framer-motion";
import { ArrowDownToLine, Cpu, Hourglass, KeyRound, Maximize, MemoryStick, UserRound, Zap } from "lucide-react";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Avatar } from "@/components/Avatar";
import { ProviderIcon, providerLabel } from "@/components/ProviderIcon";
import { StatusBadge } from "@/components/StatusBadge";
import { displayState, type ApiKey } from "@/lib/api";
import { armLift, armLiftFor, capLanes, edgeKey, heldAtGateway, MAX_LANES_PER_HOP, formatElapsed, keyEdgeKey, modelLabel, requestArms, tunedSummary, type BackendLive, type ClientSeen, type EdgeKind, type EdgeState, type HardwareSample, type InFlightStream, type RequestPhase } from "@/lib/events";
import { finite, mergeNodes } from "@/lib/graph";
import { endpointIcon, endpointLabel } from "@/lib/media";
import { useAppTheme } from "@/hooks/useAppTheme";
import { cn, formatBytes, formatCompact, formatMs, formatNumber, usageTone } from "@/lib/utils";

// ------------------------------------------------------------------ data types
interface IngressData extends Record<string, unknown> {
  keys: number;
  rpm: number;
  totalRequests: number;
  active: boolean;
  streaming: number;
}
interface GatewayData extends Record<string, unknown> {
  activeStreams: number;
  rpm: number;
  totalRequests: number;
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
  mode: string | null;
  racing: boolean;
  models: number;
  /** "Show Hardware Metrics": the host's CPU / memory meters under the stats. */
  showHardware: boolean;
  hardware: HardwareSample | null;
  /** Requests held at the gateway until a server at its concurrency limit frees a slot. */
  held: number;
}
interface BackendData extends Record<string, unknown> {
  backend: BackendLive;
  models: string[];
  edge: EdgeKind;
  streams: InFlightStream[];
  /** Requests sent to this server that are still waiting for their first token. */
  pending: InFlightStream[];
  /** Requests held at the gateway for a free slot on this server (Max Concurrent Requests reached). */
  queued: number;
  now: number;
  requests: number;
  color?: string;
  /** False on a kiosk that hides model names: no "⚙ tuned" chips either. */
  showModels?: boolean;
}
interface ClientData extends Record<string, unknown> {
  kind: "key" | "user" | "anonymous";
  label: string;
  sublabel?: string;
  count: number;
  active: boolean;
  streaming: InFlightStream[];
  color: string;
  now: number;
}
export interface UserKeyChip {
  id: number;
  name: string;
  /** Requests through this key that are in flight right now. */
  inUse: number;
  count: number;
}
interface UserKeysData extends Record<string, unknown> {
  /** "user" = an account and its keys; "unowned" = keys that belong to no account. */
  kind: "user" | "unowned";
  label: string;
  /** The user's picture (`/api/avatars/…`); without one (or for the unowned-keys card) the icon badge is shown. */
  avatarUrl?: string | null;
  sublabel: string;
  count: number;
  active: boolean;
  streaming: InFlightStream[];
  inFlight: number;
  keys: UserKeyChip[];
  showKeys: boolean;
  color: string;
  now: number;
}
interface AnimatedEdgeData extends Record<string, unknown> {
  kind: EdgeKind;
  label?: string;
  color?: string;
  bidirectional?: boolean;
}

type IngressNodeType = Node<IngressData, "ingress">;
type GatewayNodeType = Node<GatewayData, "gateway">;
type BackendNodeType = Node<BackendData, "backend">;
type ClientNodeType = Node<ClientData, "client">;
type UserKeysNodeType = Node<UserKeysData, "userKeys">;
interface ArmEdgeData extends Record<string, unknown> {
  /** How far this request's arcs bow away from the baseline: request up, response down, lanes stacking outwards. */
  lift: number;
  phase: RequestPhase;
  requestLabel: string;
  responseLabel: string;
  elapsed: string;
  fallback: boolean;
  title: string;
  /** Outermost drawn lane of a hop with more requests than MAX_LANES_PER_HOP: how many are not drawn. */
  overflow?: number;
  /** Request phase only: true once a server has the request ("Waiting"), false while it sits at the gateway ("Queued"). */
  routed?: boolean;
  /** Held at the gateway for a free slot on this server (its concurrency limit is reached). */
  waitingFor?: string;
  /** "Show Cable Labels": false draws the bare wires without their cable tag. */
  showTags?: boolean;
  /** Sent with the target's Advanced Settings: what was tuned (names only), shown as "⚙ tuned" on the tag. */
  tuned?: string;
}
type AnimatedEdgeType = Edge<AnimatedEdgeData, "animated">;
type ArmEdgeType = Edge<ArmEdgeData, "arm">;

export const USER_COLORS = ["#22d3ee", "#a78bfa", "#fb923c", "#f472b6", "#34d399", "#facc15", "#60a5fa", "#f87171"];
export const colorForUser = (userId: number | null | undefined, order: number[]): string => {
  if (userId == null) return "#22d3ee";
  const index = order.indexOf(userId);
  return USER_COLORS[(index >= 0 ? index : Math.abs(userId)) % USER_COLORS.length];
};

/** Elapsed time of a request (see `formatElapsed`: hundredths below 10 s, tenths above, minutes from 60 s). */
export function elapsedLabel(startedAt: number, now: number): string {
  return formatElapsed(now - startedAt);
}

// ------------------------------------------------------------------ edge styling
const EDGE_STYLE: Record<EdgeKind, { stroke: string; width: number; dash?: string; glow?: string; particles: number; speed: number; animatedDash?: boolean }> = {
  idle: { stroke: "hsl(240 5% 40%)", width: 1.6, particles: 0, speed: 0 },
  stream: { stroke: "#22d3ee", width: 3, glow: "drop-shadow(0 0 7px rgba(34,211,238,0.9))", particles: 5, speed: 1.2, animatedDash: true, dash: "10 8" },
  race: { stroke: "#a78bfa", width: 2.6, dash: "6 6", glow: "drop-shadow(0 0 6px rgba(167,139,250,0.7))", particles: 2, speed: 1.1, animatedDash: true },
  winner: { stroke: "#34d399", width: 3.4, glow: "drop-shadow(0 0 9px rgba(52,211,153,0.95))", particles: 6, speed: 1.0, animatedDash: true, dash: "10 8" },
  cancelled: { stroke: "#f87171", width: 2, dash: "3 5", particles: 0, speed: 0 },
  fallback: { stroke: "#fb923c", width: 2.8, dash: "8 6", glow: "drop-shadow(0 0 6px rgba(251,146,60,0.7))", particles: 3, speed: 1.4, animatedDash: true },
  wol: { stroke: "#fbbf24", width: 2.2, dash: "2 8", glow: "drop-shadow(0 0 6px rgba(251,191,36,0.8))", particles: 3, speed: 2.2, animatedDash: true },
};
const BIDIRECTIONAL: ReadonlySet<EdgeKind> = new Set(["stream", "winner", "fallback"]);

function AnimatedEdgeComponent({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data, markerEnd }: EdgeProps<AnimatedEdgeType>) {
  const kind = data?.kind ?? "idle";
  const style = EDGE_STYLE[kind];
  const stroke = kind !== "idle" && data?.color ? data.color : style.stroke;
  const glow = kind !== "idle" && data?.color ? `drop-shadow(0 0 7px ${data.color})` : style.glow;
  const [path, labelX, labelY] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, curvature: 0.35 });
  const particles = Array.from({ length: style.particles });
  const back = data?.bidirectional !== false && BIDIRECTIONAL.has(kind);
  return (
    <>
      <BaseEdge
        id={id}
        path={path}
        markerEnd={markerEnd}
        className={cn(style.animatedDash && "edge-dash-animated", kind === "cancelled" && "edge-flash")}
        style={{
          stroke,
          strokeWidth: style.width,
          strokeDasharray: style.dash,
          filter: glow,
          opacity: kind === "idle" ? 0.6 : 1,
          // lighting up may ease in; going idle (stream ended) is instant
          transition: kind === "idle" ? "none" : "stroke 150ms ease, stroke-width 150ms ease, opacity 150ms ease",
        }}
      />
      {particles.map((_, i) => (
        <circle key={`${id}-p-${i}`} r={kind === "winner" ? 3.6 : 2.8} fill={stroke} style={{ filter: glow }}>
          <animateMotion dur={`${style.speed}s`} begin={`${(i * style.speed) / particles.length}s`} repeatCount="indefinite" path={path} />
        </circle>
      ))}
      {back &&
        particles.slice(0, Math.ceil(particles.length / 2)).map((_, i) => (
          // tokens flowing back towards the client: same path, reversed
          <circle key={`${id}-r-${i}`} r={2} fill="#fff" opacity={0.85} style={{ filter: glow }}>
            <animateMotion dur={`${style.speed * 0.9}s`} begin={`${(i * style.speed) / Math.max(1, particles.length / 2)}s`} repeatCount="indefinite" path={path} keyPoints="1;0" keyTimes="0;1" calcMode="linear" />
          </circle>
        ))}
      {kind === "wol" &&
        [0, 1, 2].map((i) => (
          <circle key={`${id}-ring-${i}`} r={6} fill="none" stroke="#fbbf24" strokeWidth={1.5} opacity={0.9}>
            <animateMotion dur="2.2s" begin={`${i * 0.7}s`} repeatCount="indefinite" path={path} />
            <animate attributeName="r" values="3;14" dur="2.2s" begin={`${i * 0.7}s`} repeatCount="indefinite" />
            <animate attributeName="opacity" values="0.9;0" dur="2.2s" begin={`${i * 0.7}s`} repeatCount="indefinite" />
          </circle>
        ))}
      {kind === "cancelled" && (
        <g transform={`translate(${labelX}, ${labelY})`} opacity={0.95}>
          <line x1={-5} y1={-5} x2={5} y2={5} stroke="#f87171" strokeWidth={2.5} strokeLinecap="round" />
          <line x1={5} y1={-5} x2={-5} y2={5} stroke="#f87171" strokeWidth={2.5} strokeLinecap="round" />
        </g>
      )}
      {(data?.label || kind === "race" || kind === "fallback" || kind === "wol") && (
        <EdgeLabelRenderer>
          <div
            style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY - 14}px)`, color: stroke }}
            className="pointer-events-none rounded-full border border-current/40 bg-background/85 px-1.5 py-0.5 font-mono text-sm font-semibold backdrop-blur"
          >
            {data?.label ?? (kind === "race" ? "racing" : kind === "fallback" ? "fallback" : "wake-on-lan")}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}
const AnimatedEdge = memo(AnimatedEdgeComponent);

// ------------------------------------------------------------------ request arms
/** Yellow: a request still waiting for its first token (queued at the gateway or at a busy server). */
const QUEUED_COLOR = "#facc15";
/** Slate: the request leg of a request that is already being answered (a faint trace under the response). */
const ANSWERED_COLOR = "#94a3b8";
const RESPONSE_COLOR = "#34d399";
/** Amber: a response coming from a fallback server (wire and cable tag). */
const FALLBACK_COLOR = "#f59e0b";

type Point = { x: number; y: number };

/** Point at `t` (0..1) on the cubic Bézier P0 ➔ P3 with control points P1, P2. */
export function cubicPoint(p0: Point, p1: Point, p2: Point, p3: Point, t: number): Point {
  const u = 1 - t;
  const a = u * u * u;
  const b = 3 * u * u * t;
  const c = 3 * u * t * t;
  const d = t * t * t;
  return { x: a * p0.x + b * p1.x + c * p2.x + d * p3.x, y: a * p0.y + b * p1.y + c * p2.y + d * p3.y };
}

/**
 * Share of a hop's horizontal gap the Bézier handles reach. It sets the slope at the apex: 1 / (1 − reach) times the
 * chord's (½ made it 2×, a sloped tagged hop needed up to 3× its lift and towered over the cards; ⅓ makes it 1.5×).
 * The height of the curve does not depend on it (the apex is always `offset` px off), only how steep its middle is.
 */
export const ARM_HANDLE_REACH = 1 / 3;

/**
 * Cubic Bézier between two handles that bows vertically by `offset` px at its midpoint, so several arms between
 * the same two nodes leave and arrive together but spread apart in between. `midX` / `midY` is the curve's own
 * point at t = 0.5 (evaluated from its control points, not estimated), where its cable tag is anchored. The handles
 * reach `ARM_HANDLE_REACH` of the horizontal gap, so they scale with it: on the 1000px hops even the outer lanes stay
 * shallow arcs (the lift is a fixed number of px), never towers.
 */
export function armPath(sourceX: number, sourceY: number, targetX: number, targetY: number, offset: number): { path: string; points: [Point, Point, Point, Point]; midX: number; midY: number; angle: number; endAngle: number; startAngle: number } {
  const reach = Math.max(60, Math.abs(targetX - sourceX)) * ARM_HANDLE_REACH;
  const bow = (offset * 4) / 3; // control-point offset that puts the curve's midpoint exactly `offset` px off
  const p0 = { x: sourceX, y: sourceY };
  const p1 = { x: sourceX + reach, y: sourceY + bow };
  const p2 = { x: targetX - reach, y: targetY + bow };
  const p3 = { x: targetX, y: targetY };
  const path = `M ${p0.x},${p0.y} C ${p1.x},${p1.y} ${p2.x},${p2.y} ${p3.x},${p3.y}`;
  const angle = (Math.atan2(targetY - sourceY, targetX - sourceX - reach) * 180) / Math.PI;
  // Direction of travel where the arc arrives: at the target for a request, back at the source for a response.
  const endAngle = (Math.atan2(-bow, reach) * 180) / Math.PI;
  const startAngle = (Math.atan2(-bow, -reach) * 180) / Math.PI;
  const mid = cubicPoint(p0, p1, p2, p3, 0.5);
  return { path, points: [p0, p1, p2, p3], midX: mid.x, midY: mid.y, angle, endAngle, startAngle };
}

/** Steepest hop whose lifts still grow with its slope: beyond this a near-vertical hop would bow into a tower. */
export const MAX_APEX_SLANT = 3;

/**
 * 1/cosθ of a hop's tangent at its apex (`TAG_APEX_T`): how much a vertical lift must grow so neighbouring lanes sit
 * that far apart across the wire, where their rotated cable tags meet. Every lane of a hop shares this slope at the
 * apex (it does not depend on the lift), so on a sloped gateway ➔ server hop 50px vertical lanes are only
 * 50·cosθ apart across the wire; a level hop is 1.
 */
export function apexSlant(sourceX: number, sourceY: number, targetX: number, targetY: number): number {
  const [p0, p1, p2, p3] = armPath(sourceX, sourceY, targetX, targetY, 0).points;
  const d = cubicTangent(p0, p1, p2, p3, TAG_APEX_T);
  if (d.x === 0) return d.y === 0 ? 1 : MAX_APEX_SLANT;
  return Math.min(MAX_APEX_SLANT, Math.hypot(d.x, d.y) / Math.abs(d.x));
}

/** First derivative (tangent vector) B'(t) of the cubic Bézier P0 ➔ P3 with control points P1, P2. */
export function cubicTangent(p0: Point, p1: Point, p2: Point, p3: Point, t: number): Point {
  const u = 1 - t;
  const a = 3 * u * u;
  const b = 6 * u * t;
  const c = 3 * t * t;
  return { x: a * (p1.x - p0.x) + b * (p2.x - p1.x) + c * (p3.x - p2.x), y: a * (p1.y - p0.y) + b * (p2.y - p1.y) + c * (p3.y - p2.y) };
}

/** An angle (degrees) turned by 180° when needed so text along it reads left to right: always within [-90, 90]. */
export function uprightAngle(degrees: number): number {
  if (degrees > 90) return degrees - 180;
  if (degrees < -90) return degrees + 180;
  return degrees;
}

/** Angle (degrees) of the curve's tangent at `t`, kept upright for text: parallel to the wire, never upside down. */
export function cubicTangentAngle(p0: Point, p1: Point, p2: Point, p3: Point, t: number): number {
  const d = cubicTangent(p0, p1, p2, p3, t);
  return uprightAngle((Math.atan2(d.y, d.x) * 180) / Math.PI);
}

/**
 * Where along its curve every lane's tag is strapped: the apex, where B(0.5) sits exactly `lift` px off the baseline,
 * so the tags of neighbouring lanes stack ARM_TAG_LANE_STEP apart (towards the nodes the lanes pinch together).
 */
export const TAG_APEX_T = 0.5;

export interface CableTagPlacement {
  x: number;
  y: number;
  /** Rotation (degrees) parallel to the wire at (x, y), upright. */
  angle: number;
  /** Arrow pointing the way the request / response travels along the wire, as read on the (upright) tag. */
  arrow: "➔" | "⬅";
  t: number;
}

/**
 * The cable tag of one arm: on its own lane's curve (the request arc above the baseline, the response arc below),
 * at B(t) of that very curve, rotated to its tangent B'(t).
 */
export function cableTagPlacement(sourceX: number, sourceY: number, targetX: number, targetY: number, lift: number, phase: RequestPhase): CableTagPlacement {
  const t = TAG_APEX_T;
  const responding = phase === "response";
  const [p0, p1, p2, p3] = armPath(sourceX, sourceY, targetX, targetY, responding ? lift : -lift).points;
  const at = cubicPoint(p0, p1, p2, p3, t);
  const d = cubicTangent(p0, p1, p2, p3, t);
  // a request travels source ➔ target (along B'), a response comes back (against it)
  const travel = (Math.atan2(responding ? -d.y : d.y, responding ? -d.x : d.x) * 180) / Math.PI;
  const angle = uprightAngle(travel);
  return { x: at.x, y: at.y, angle, arrow: angle === travel ? "➔" : "⬅", t };
}

/** Arc length of the cubic Bézier from t = 0 up to `t` (sampled polyline; exact to well under a pixel). */
export function cubicLength(p0: Point, p1: Point, p2: Point, p3: Point, t = 1, steps = 64): number {
  let length = 0;
  let previous = p0;
  const n = Math.max(1, Math.ceil(steps * t));
  for (let i = 1; i <= n; i++) {
    const next = cubicPoint(p0, p1, p2, p3, (t * i) / n);
    length += Math.hypot(next.x - previous.x, next.y - previous.y);
    previous = next;
  }
  return length;
}

/** Tag text is monospace 20px (0.6em per character), so the tag's length is known before it renders. */
export const TAG_CHAR_WIDTH = 12;
/** Sleeve padding + zip-tie clip + gap + plate padding, on each side of the text. */
export const TAG_INSET = 24;
const TAG_CLIP = 5;
/** Marks a leg sent with the target's Advanced Settings (the gear glyph is ~2 characters wide). */
export const TUNED_MARK = " ⚙ tuned";
/** The text of one tag, shortened with "…" so the whole tag stays within `maxWidth`. */
export function cableTagText(arrow: string, elapsed: string, label: string, overflow: number | undefined, maxWidth: number, tuned = false): { label: string; more: string; width: number } {
  const more = overflow ? ` +${overflow} more` : "";
  // the arrow glyph is ~1.5 characters wide, the hourglass emoji ~2
  const fixed = `${arrow} ${elapsed} · `.length + more.length + (arrow === "⏳" ? 2 : 1) + (tuned ? TUNED_MARK.length + 1 : 0);
  const room = Math.max(1, Math.floor((maxWidth - 2 * TAG_INSET) / TAG_CHAR_WIDTH) - fixed);
  const fitted = label.length > room ? `${label.slice(0, Math.max(0, room - 1))}…` : label;
  return { label: fitted, more, width: (fixed + fitted.length) * TAG_CHAR_WIDTH + 2 * TAG_INSET };
}

export interface CableTagGeometry {
  /** Id of the path the text runs along: the lane's own wire, or its reversed twin (`textD`) when that runs right ➔ left. */
  textPathId: string;
  /** Set when the lane's wire runs right ➔ left: the same curve drawn the other way, so the text reads upright. */
  textD?: string;
  /** The curve the tag is drawn on (the wire, in reading direction). */
  d: string;
  /** Arc length of `d` and the tag's start / centre / end along it. */
  length: number;
  start: number;
  center: number;
  end: number;
}

/**
 * Where one tag sits along its lane, in arc length: centred on B(t) of that lane's curve, `width` long, and kept
 * on the curve near its ends. The sleeve, clips and plate are dashes of this very curve, so the tag bends with it.
 */
export function cableTagGeometry(sourceX: number, sourceY: number, targetX: number, targetY: number, lift: number, phase: RequestPhase, pathId: string, width: number): CableTagGeometry {
  const t = TAG_APEX_T;
  const curve = armPath(sourceX, sourceY, targetX, targetY, phase === "response" ? lift : -lift);
  const [p0, p1, p2, p3] = curve.points;
  const d = cubicTangent(p0, p1, p2, p3, t);
  // text follows its path's direction: a wire running right ➔ left gets a reversed twin to carry the text upright
  const flipped = Math.abs((Math.atan2(d.y, d.x) * 180) / Math.PI) > 90;
  const length = cubicLength(p0, p1, p2, p3);
  const along = cubicLength(p0, p1, p2, p3, t);
  const half = Math.min(width, length - 8) / 2;
  const center = Math.min(length - 4 - half, Math.max(4 + half, flipped ? length - along : along));
  const textD = flipped ? `M ${p3.x},${p3.y} C ${p2.x},${p2.y} ${p1.x},${p1.y} ${p0.x},${p0.y}` : undefined;
  return { textPathId: flipped ? `${pathId}-tag` : pathId, textD, d: textD ?? curve.path, length, start: center - half, center, end: center + half };
}

/** `stroke-dasharray` that draws only [from, to] (arc length) of a path `length` long. */
export function segmentDash(from: number, to: number, length: number): string {
  return `0 ${Math.max(0, from)} ${Math.max(0, to - from)} ${length + 1}`;
}

/**
 * A physical clip-on cable marker strapped onto one wire, drawn in the edge's own SVG: an opaque sleeve that hides
 * the wire under it, two dark zip-tie clips at its ends and the plate between them in the wire's colour, all cut
 * from the wire's own curve (dashes of a cloned path), with the text on a `<textPath>` so the whole tag bends
 * with the arc (`➔ 6.12s · model`).
 */
export function CableTag({ geometry, arrow, color, elapsed, label, more, direction, fallback, tuned, title }: { geometry: CableTagGeometry; arrow: string; color: string; elapsed: string; label: string; more?: string; direction: RequestPhase; fallback?: boolean; tuned?: boolean; title: string }) {
  const { d, length, start, center, end } = geometry;
  const clipGap = 5;
  const clips = `0 ${start + clipGap} ${TAG_CLIP} ${end - start - 2 * (clipGap + TAG_CLIP)} ${TAG_CLIP} ${length + 1}`;
  const segment = { d, fill: "none", strokeLinecap: "butt" as const };
  return (
    <g className="arm-label cable-tag" data-testid="request-arm-label" data-direction={direction} data-fallback={fallback ? "true" : undefined} data-tuned={tuned ? "true" : undefined} style={{ pointerEvents: "visibleStroke" }}>
      <title>{title}</title>
      {geometry.textD && <path id={geometry.textPathId} d={geometry.textD} fill="none" stroke="none" />}
      <path {...segment} className="cable-tag-outline" strokeWidth={42} strokeDasharray={segmentDash(start - 1, end + 1, length)} />
      <path {...segment} className="cable-tag-sleeve" strokeWidth={40} strokeDasharray={segmentDash(start, end, length)} />
      <path {...segment} className="cable-tag-clip" strokeWidth={38} strokeDasharray={clips} />
      <path {...segment} className="cable-tag-plate" stroke={color} strokeWidth={36} strokeDasharray={segmentDash(start + 2 * clipGap + TAG_CLIP, end - 2 * clipGap - TAG_CLIP, length)} />
      <text className="cable-tag-text" dy="0.35em">
        <textPath href={`#${geometry.textPathId}`} startOffset={center} textAnchor="middle">
          <tspan aria-label={direction === "response" ? "Response" : "Queued request"}>{arrow}</tspan> {elapsed} <tspan opacity={0.6}>·</tspan> {label}
          {tuned ? <tspan className="cable-tag-tuned" opacity={0.85} data-testid="tuned-badge">{TUNED_MARK}</tspan> : null}
          {more ? <tspan className="cable-tag-more">{more}</tspan> : null}
        </textPath>
      </text>
    </g>
  );
}

const CHEVRON = "M -7,-6 L 5,0 L -7,6 L -3.5,0 Z";
/** Solid arrowhead whose tip sits on the handle the arc arrives at. */
const ARROWHEAD = "M -13,-7 L 0,0 L -13,7 L -9.5,0 Z";

function ArmEdgeComponent({ id, sourceX, sourceY, targetX, targetY, data }: EdgeProps<ArmEdgeType>) {
  // Every drawn lane wears its own cable tag, cut from that lane's curve around B(t) and bent along it: with tags
  // shown lanes are ARM_TAG_LANE_STEP apart across the wire at the apex (the lift grows with the hop's slope), so
  // the tags of parallel wires never touch. Bare wires keep their dense vertical lanes.
  const showTags = data?.showTags !== false;
  const lift = (data?.lift ?? armLift(0)) * (showTags ? apexSlant(sourceX, sourceY, targetX, targetY) : 1);
  const responding = data?.phase === "response";
  // Outgoing request: always above the baseline. Incoming response: always below it.
  const request = armPath(sourceX, sourceY, targetX, targetY, -lift);
  const response = armPath(sourceX, sourceY, targetX, targetY, lift);
  // A tag is never wider than the gap.
  const labelWidth = Math.max(160, Math.min(420, Math.abs(targetX - sourceX) - 24));
  const responseColor = data?.fallback ? FALLBACK_COLOR : RESPONSE_COLOR;
  const phase = responding ? "response" : "request";
  const placement = cableTagPlacement(sourceX, sourceY, targetX, targetY, lift, phase);
  // A request without its first token is queued (⏳, yellow): "Queued" while it sits at the gateway, then just the
  // model while it waits at its server (the tag's colour already says it is waiting).
  const arrow = responding ? placement.arrow : "⏳";
  const label = responding ? (data?.responseLabel ?? "") : `${data?.routed ? "" : "Queued · "}${data?.requestLabel ?? ""}`;
  const text = cableTagText(arrow, data?.elapsed ?? "", label, data?.overflow, labelWidth, Boolean(data?.tuned));
  const responseId = `${id}-response`;
  const geometry = cableTagGeometry(sourceX, sourceY, targetX, targetY, lift, phase, responding ? responseId : id, text.width);
  const color = responding ? responseColor : QUEUED_COLOR;
  return (
    <>
      {/* request leg: client ➔ server, dashed yellow while queued, always above the baseline, arrowhead on the receiving node */}
      <path
        id={id}
        d={request.path}
        fill="none"
        className={cn("react-flow__edge-path", !responding && "edge-dash-animated")}
        style={{ stroke: responding ? ANSWERED_COLOR : QUEUED_COLOR, strokeWidth: responding ? 1.4 : 3, strokeDasharray: responding ? "3 6" : "6 8", opacity: responding ? 0.35 : 0.9 }}
      />
      <path d={ARROWHEAD} fill={responding ? ANSWERED_COLOR : QUEUED_COLOR} opacity={responding ? 0.45 : 1} transform={`translate(${targetX}, ${targetY}) rotate(${request.endAngle})`} data-testid="request-arrowhead" />
      {!responding &&
        [0, 1, 2].map((i) => (
          <path key={`${id}-req-${i}`} d={CHEVRON} fill={QUEUED_COLOR} opacity={0.85}>
            <animateMotion dur="3s" begin={`${i * 1}s`} repeatCount="indefinite" path={request.path} rotate="auto" />
          </path>
        ))}
      {/* response leg: tokens streaming back server ➔ client, emerald, always below, arrowhead on the client side */}
      {responding && (
        <>
          <path id={responseId} d={response.path} fill="none" className="react-flow__edge-path edge-dash-reverse" style={{ stroke: responseColor, strokeWidth: 3, strokeDasharray: "10 8", filter: `drop-shadow(0 0 7px ${responseColor})` }} />
          <path d={ARROWHEAD} fill={responseColor} transform={`translate(${sourceX}, ${sourceY}) rotate(${response.startAngle})`} data-testid="response-arrowhead" />
          {[0, 1, 2, 3].map((i) => (
            <path key={`${id}-res-${i}`} d={CHEVRON} fill={responseColor} style={{ filter: `drop-shadow(0 0 4px ${responseColor})` }}>
              <animateMotion dur="1.2s" begin={`${i * 0.3}s`} repeatCount="indefinite" path={response.path} keyPoints="1;0" keyTimes="0;1" calcMode="linear" rotate="auto-reverse" />
            </path>
          ))}
        </>
      )}
      {/* drawn last: the tag sits on top of this lane's wire, its dashes and its chevrons */}
      {showTags && <CableTag
        geometry={geometry}
        arrow={arrow}
        color={color}
        elapsed={data?.elapsed ?? ""}
        label={text.label}
        more={text.more}
        direction={phase}
        fallback={responding && data?.fallback}
        tuned={Boolean(data?.tuned)}
        title={`${responding ? "Response ⬅ (streaming back)" : data?.routed ? "Waiting ➔ (sent to the server, waiting for the first token)" : data?.waitingFor ? `Queued ➔ (at the gateway, waiting for a free slot on ${data.waitingFor})` : "Queued ➔ (at the gateway, not routed yet)"} · ${data?.elapsed ?? ""}${data?.title ? ` · ${data.title}` : ""}${data?.tuned ? ` · tuned: ${data.tuned}` : ""}${data?.overflow ? ` · +${data.overflow} more requests on this wire` : ""}`}
      />}
    </>
  );
}
export const ArmEdge = memo(ArmEdgeComponent);

// ------------------------------------------------------------------ nodes
function Stat({ label, value, accent, title }: { label: string; value: string | number; accent?: string; title?: string }) {
  return (
    <div className="min-w-0 rounded-lg border border-border bg-background/60 px-3 py-2" title={title}>
      <div className="truncate text-lg uppercase leading-tight tracking-wide text-muted-foreground">{label}</div>
      <div className={cn("truncate font-mono text-4xl font-semibold tabular-nums leading-tight", accent)}>{value}</div>
    </div>
  );
}

function StreamingBadge({ streams, now, className }: { streams: InFlightStream[]; now: number; className?: string }) {
  if (!streams.length) return null;
  const oldest = streams.reduce((a, b) => (a.startedAt < b.startedAt ? a : b));
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-full border border-cyan-400/60 bg-cyan-500/15 px-2.5 py-0.5 font-mono text-xl font-bold text-cyan-600 dark:text-cyan-500 animate-pulse", className)} data-testid="streaming-badge">
      <Zap className="h-6 w-6" /> STREAMING ({elapsedLabel(oldest.startedAt, now)}…){streams.length > 1 ? ` ×${streams.length}` : ""}
    </span>
  );
}

function IngressNodeComponent({ data }: NodeProps<IngressNodeType>) {
  return (
    <div className={cn("relative w-[400px] rounded-2xl border bg-card p-6 shadow-xl transition-colors", data.active ? "border-cyan-400/70 shadow-cyan-500/20" : "border-border")}>
      <div className="flex items-center gap-3">
        <div className="flex h-16 w-16 items-center justify-center rounded-xl bg-cyan-500/15 text-cyan-600 dark:text-cyan-400">
          <ArrowDownToLine className="h-8 w-8" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="line-clamp-2 break-words text-3xl font-semibold" title="Incoming Requests">Incoming Requests</div>
          <div className="truncate text-xl text-muted-foreground" title="OpenAI SDKs · /v1">OpenAI SDKs · /v1</div>
        </div>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-2 text-lg">
        <Stat label="Total requests" value={formatCompact(data.totalRequests)} title={formatNumber(data.totalRequests)} accent="text-cyan-600 dark:text-cyan-400" />
        <Stat label="Req / min" value={data.rpm} />
        <Stat label="API keys" value={data.keys} />
        <Stat label="Streaming" value={data.streaming} accent={data.streaming ? "text-emerald-600 dark:text-emerald-400" : undefined} />
      </div>
      {data.active && <span className="absolute -right-1 -top-1 h-4 w-4 animate-ping rounded-full bg-cyan-400" />}
      <Handle type="target" position={Position.Left} />
      <Handle type="source" position={Position.Right} />
    </div>
  );
}
const IngressNode = memo(IngressNodeComponent);

/** A client card's name as shown (and as its tooltip): never cut mid-word, it wraps onto a second line instead. */
const clientTitle = (data: ClientData) => `${data.kind === "key" ? "Key: " : data.kind === "user" ? "User: " : ""}${data.label}`;
const clientSublabel = (data: ClientData) => data.sublabel ?? (data.kind === "anonymous" ? "no API key" : "");
const userKeysTitle = (data: UserKeysData) => (data.kind === "user" ? `User: ${data.label}` : data.label);

function ClientNodeComponent({ data }: NodeProps<ClientNodeType>) {
  const Icon = data.kind === "user" ? UserRound : KeyRound;
  return (
    <div
      className={cn("relative w-[400px] rounded-2xl border bg-card p-5 shadow-xl transition-all duration-100", data.active ? "shadow-lg" : "border-border")}
      style={data.active ? { borderColor: data.color, boxShadow: `0 0 18px ${data.color}55` } : undefined}
      data-testid={`client-node-${data.kind}`}
    >
      {/* Every client node can be the middle of the chain (user ➔ key ➔ gateway): an edge needs a target handle. */}
      <Handle type="target" position={Position.Left} />
      <div className="flex items-center gap-2.5">
        <div className="flex h-14 w-14 items-center justify-center rounded-lg" style={{ background: `${data.color}26`, color: data.color }}>
          <Icon className="h-7 w-7" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="line-clamp-2 break-words text-3xl font-semibold" title={clientTitle(data)} data-testid="client-title">
            {clientTitle(data)}
          </div>
          <div className="truncate text-xl text-muted-foreground" title={clientSublabel(data) || undefined}>{clientSublabel(data)}</div>
        </div>
        <span className="shrink-0 font-mono text-2xl text-muted-foreground" title="Requests seen from this client in this session">
          {data.count}
        </span>
      </div>
      {data.streaming.length > 0 && (
        <div className="mt-2 flex flex-wrap items-center gap-1">
          <StreamingBadge streams={data.streaming} now={data.now} />
          <span className="min-w-0 break-all font-mono text-xl text-muted-foreground" title={data.streaming.map((s) => modelLabel(s.model, s.upstreamModel)).join("\n")}>{data.streaming[0].model}</span>
        </div>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  );
}
const ClientNode = memo(ClientNodeComponent);

/** Key chips shown before the list collapses behind "+N more". */
export const KEYS_COLLAPSED = 3;

/** One card per user with their API keys baked in: the only client column, so no line ever crosses another. */
function UserKeysNodeComponent({ data }: NodeProps<UserKeysNodeType>) {
  const [expanded, setExpanded] = useState(false);
  // keys carrying traffic first, so the highlighted key is never hidden behind "+N more"
  const keys = [...data.keys].sort((a, b) => Number(b.inUse > 0) - Number(a.inUse > 0) || a.id - b.id);
  const shown = expanded ? keys : keys.slice(0, Math.max(KEYS_COLLAPSED, keys.filter((k) => k.inUse > 0).length));
  const Icon = data.kind === "user" ? UserRound : KeyRound;
  const badge = (
    <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-lg" style={{ background: `${data.color}26`, color: data.color }}>
      <Icon className="h-7 w-7" />
    </div>
  );
  return (
    <div
      className={cn("relative w-[400px] rounded-2xl border bg-card p-5 shadow-xl transition-all duration-100", data.active ? "shadow-lg" : "border-border")}
      style={data.active ? { borderColor: data.color, boxShadow: `0 0 18px ${data.color}55` } : undefined}
      data-testid={`user-keys-node-${data.kind === "user" ? data.label : "unowned"}`}
    >
      <Handle type="target" position={Position.Left} />
      <div className="flex items-center gap-2.5">
        {data.kind === "user" ? <Avatar url={data.avatarUrl} label={`${data.label} avatar`} fallback={badge} className="h-14 w-14" /> : badge}
        <div className="min-w-0 flex-1">
          <div className="line-clamp-2 break-words text-3xl font-semibold" title={userKeysTitle(data)} data-testid="client-title">{userKeysTitle(data)}</div>
          <div className="truncate text-xl text-muted-foreground" title={data.sublabel}>{data.sublabel}</div>
        </div>
        <span className="shrink-0 font-mono text-2xl text-muted-foreground" title="Requests seen from this user in this session">
          {data.count}
        </span>
      </div>
      {(data.streaming.length > 0 || data.inFlight > data.streaming.length) && (
        <div className="mt-2 flex flex-wrap items-center gap-1">
          <StreamingBadge streams={data.streaming} now={data.now} />
          {data.inFlight > data.streaming.length && (
            <span className="inline-flex items-center gap-1 rounded-full border border-yellow-400/60 bg-yellow-400/10 px-2.5 py-0.5 font-mono text-xl text-yellow-700 dark:text-yellow-400" data-testid="queued-badge">
              <Hourglass className="h-5 w-5" /> {data.inFlight - data.streaming.length} queued
            </span>
          )}
        </div>
      )}
      {data.showKeys && (
        <div className="mt-2" data-testid="user-keys-list">
          <div className="text-lg uppercase tracking-wide text-muted-foreground">Keys</div>
          {keys.length === 0 ? (
            <div className="mt-1 text-xl text-muted-foreground">No active API keys</div>
          ) : (
            <ul className="mt-1 flex flex-wrap gap-1">
              {shown.map((k) => (
                <li
                  key={k.id}
                  className={cn("max-w-full rounded-md px-2 py-1 font-mono text-xl [overflow-wrap:anywhere]", k.inUse > 0 ? "font-semibold ring-1 animate-pulse" : "bg-muted text-muted-foreground")}
                  style={k.inUse > 0 ? { background: `${data.color}26`, color: data.color, boxShadow: `0 0 0 1px ${data.color}` } : undefined}
                  title={`${k.name}: ${k.count} requests this session${k.inUse ? ` · ${k.inUse} in flight` : ""}`}
                  data-in-use={k.inUse > 0 || undefined}
                >
                  {k.name} ({k.inUse > 0 ? `in use${k.inUse > 1 ? ` ×${k.inUse}` : ""}` : "active"})
                </li>
              ))}
              {keys.length > shown.length || expanded ? (
                <li>
                  <button type="button" className="nodrag nopan rounded-md px-2 py-1 text-xl text-muted-foreground hover:bg-accent hover:text-foreground" onClick={() => setExpanded((e) => !e)} aria-expanded={expanded}>
                    {expanded ? "show less" : `+${keys.length - shown.length} more`}
                  </button>
                </li>
              ) : null}
            </ul>
          )}
        </div>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  );
}
const UserKeysNode = memo(UserKeysNodeComponent);

/**
 * The gateway host's CPU and memory as two more tiles under the stats, boxed and sized exactly like `Stat` (label,
 * jumbo value) plus a usage bar tinted by `usageTone` and a detail line, so they line up with the 2-column grid above.
 */
function HardwareMeters({ hardware }: { hardware: HardwareSample | null }) {
  const rows = [
    { key: "cpu", icon: Cpu, label: "CPU", percent: hardware?.cpuPercent ?? null, hint: hardware?.cpuCount ? `${hardware.cpuCount} cores` : "" },
    { key: "memory", icon: MemoryStick, label: "Memory", percent: hardware?.memoryPercent ?? null, hint: hardware ? `${formatBytes(hardware.memoryUsedBytes)} / ${formatBytes(hardware.memoryTotalBytes)}` : "" },
  ];
  return (
    <div className="mt-2 grid grid-cols-2 gap-2" data-testid="gateway-hardware" aria-label="Gateway host hardware">
      {rows.map(({ key, icon: Icon, label, percent, hint }) => {
        const tone = usageTone(percent);
        const value = percent === null ? "—" : `${Math.round(percent)}%`;
        return (
          <div key={key} className="min-w-0 rounded-lg border border-border bg-background/60 px-3 py-2" data-testid={`gateway-${key}`} title={`${label}: ${value}${hint ? ` · ${hint}` : ""}`}>
            <div className="flex items-center gap-1.5 text-lg uppercase leading-tight tracking-wide text-muted-foreground">
              <Icon className="h-5 w-5 shrink-0" />
              <span className="truncate">{label}</span>
            </div>
            <div className={cn("truncate font-mono text-4xl font-semibold tabular-nums leading-tight", tone.text)}>{value}</div>
            <div className="mt-1.5 h-2.5 overflow-hidden rounded-full bg-muted" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent ?? undefined}>
              <div className={cn("h-full rounded-full transition-[width] duration-500", tone.bar)} style={{ width: `${Math.min(100, Math.max(0, percent ?? 0))}%` }} />
            </div>
            {/* the detail line keeps its height before the first reading, so the card never jumps */}
            <div className="mt-1 truncate text-lg leading-tight tabular-nums text-muted-foreground">{hint || "\u00a0"}</div>
          </div>
        );
      })}
    </div>
  );
}

function GatewayNodeComponent({ data }: NodeProps<GatewayNodeType>) {
  return (
    <motion.div
      animate={data.racing ? { boxShadow: ["0 0 0 0 rgba(167,139,250,0)", "0 0 0 12px rgba(167,139,250,0.18)", "0 0 0 0 rgba(167,139,250,0)"] } : data.activeStreams ? { boxShadow: ["0 0 0 0 rgba(34,211,238,0)", "0 0 0 10px rgba(34,211,238,0.14)", "0 0 0 0 rgba(34,211,238,0)"] } : { boxShadow: "0 0 0 0 rgba(0,0,0,0)" }}
      // the pulse stops dead when the last stream ends: no 1.4s fade-out
      transition={data.racing || data.activeStreams ? { duration: 1.4, repeat: Infinity } : { duration: 0 }}
      className="relative w-[450px] rounded-2xl border border-emerald-500/40 bg-gradient-to-br from-card to-emerald-500/5 p-6 shadow-xl"
    >
      <Handle type="target" position={Position.Left} />
      <div className="flex items-center gap-3">
        {/* The PNG app icon brings its own dark tile; the SVG mark follows the OS colour scheme and clashed with the card. */}
        <img src="/rmt-icon-192.png" alt="RMT" width={64} height={64} draggable={false} className="h-16 w-16 shrink-0 select-none rounded-xl" data-testid="gateway-logo" />
        <div>
          <div className="text-3xl font-bold tracking-tight">RMT Gateway</div>
          <div className="text-xl text-muted-foreground">routes · wakes · races</div>
        </div>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-2 text-lg">
        <Stat label="Total requests" value={formatCompact(data.totalRequests)} title={formatNumber(data.totalRequests)} accent="text-emerald-600 dark:text-emerald-400" />
        <Stat label="Active streams" value={data.activeStreams} accent={data.activeStreams ? "text-cyan-600 dark:text-cyan-400" : undefined} />
        <Stat label="Req / min" value={data.rpm} />
        <Stat label="Total tokens" value={formatCompact(data.totalTokens)} title={formatNumber(data.totalTokens)} accent="text-violet-600 dark:text-violet-400" />
        <Stat label="Prompt tokens" value={formatCompact(data.promptTokens)} title={formatNumber(data.promptTokens)} />
        <Stat label="Completion tokens" value={formatCompact(data.completionTokens)} title={formatNumber(data.completionTokens)} />
      </div>
      {data.showHardware && <HardwareMeters hardware={data.hardware} />}
      <div className="mt-3 flex items-center justify-between text-lg uppercase tracking-wide text-muted-foreground">
        {data.held > 0 ? (
          <span className="flex items-center gap-1.5 text-yellow-700 dark:text-yellow-400" data-testid="gateway-held" title="Requests held at the gateway until a server at its Max Concurrent Requests frees a slot">
            <Hourglass className="h-6 w-6" /> {data.held} waiting for a slot
          </span>
        ) : (
          <span className="flex items-center gap-1.5">
            <Zap className={cn("h-6 w-6", data.racing ? "text-violet-600 dark:text-violet-400" : "text-emerald-600 dark:text-emerald-400")} />
            {data.racing ? "Race in progress" : data.activeStreams ? "Streaming" : data.mode === "RACE_FASTEST" ? "Last: race · fastest wins" : data.mode === "PRIMARY_FALLBACK" ? "Last: direct model" : data.mode === "AUTO" ? "Last: auto-routed" : "Idle"}
          </span>
        )}
        <span>{data.models} models</span>
      </div>
      <Handle type="source" position={Position.Right} />
    </motion.div>
  );
}
const GatewayNode = memo(GatewayNodeComponent);

/** Requests listed inside a backend card (one line each); the rest are "+N more", so the card height is bounded. */
export const BACKEND_REQUESTS_SHOWN = 3;
/** Model chips inside a backend card (single line each); the rest are one static "+N more" chip. */
export const BACKEND_MODELS_SHOWN = 4;

function BackendNodeComponent({ data }: NodeProps<BackendNodeType>) {
  const { backend, edge, models, streams, pending, queued, now, requests, showModels } = data;
  // The models really answering here right now go first and are highlighted (the upstream name, not the alias).
  const answering = [...new Set(streams.map((s) => s.upstreamModel))];
  const asked = [...new Set(pending.map((s) => s.upstreamModel))].filter((m) => !answering.includes(m));
  const pills = [...answering, ...asked, ...models.filter((m) => !answering.includes(m) && !asked.includes(m))];
  // a hard cap, even while more models are busy: a server with a huge model list keeps a bounded card
  const shown = BACKEND_MODELS_SHOWN;
  const state = displayState(backend.status, backend.wol_enabled);
  const streaming = streams.length > 0;
  const border = streaming
    ? "border-cyan-400 shadow-cyan-500/40 shadow-2xl"
    : edge === "winner"
      ? "border-emerald-400 shadow-emerald-500/30"
      : edge === "race"
        ? "border-violet-400 shadow-violet-500/30"
        : edge === "fallback"
          ? "border-orange-400 shadow-orange-500/30"
          : edge === "cancelled"
            ? "border-red-400/70"
            : state === "sleeping"
              ? "border-indigo-500/40"
              : state === "waking"
                ? "border-amber-400/60"
                : state === "offline"
                  ? "border-red-500/30"
                  : "border-border";
  const requestList = [...streams, ...pending];
  return (
    <div className={cn("relative w-[500px] rounded-2xl border bg-card p-6 shadow-xl transition-colors duration-100", border)} style={streaming && data.color ? { borderColor: data.color, boxShadow: `0 0 24px ${data.color}66` } : undefined} data-testid={`backend-node-${backend.id}`}>
      <Handle type="target" position={Position.Left} />
      {streaming && <span className="pointer-events-none absolute -inset-1 rounded-2xl border-2 border-cyan-400/50 animate-pulse" />}
      {state === "waking" && (
        <>
          <span className="pointer-events-none absolute -inset-1 rounded-2xl border-2 border-amber-400/70 animate-pulse-ring" />
          <span className="pointer-events-none absolute -inset-1 rounded-2xl border-2 border-amber-400/50 animate-pulse-ring" style={{ animationDelay: "0.6s" }} />
        </>
      )}
      <div className="flex items-start gap-3">
        <Avatar url={backend.avatar_url} label={`${backend.name} avatar`} fallback={<ProviderIcon provider={backend.provider_type} className="h-14 w-14 text-2xl" />} className="h-14 w-14 rounded-xl" />
        <div className="min-w-0 flex-1">
          <div className="truncate text-3xl font-semibold" title={backend.name}>{backend.name}</div>
          <div className="truncate text-xl text-muted-foreground">{providerLabel(backend.provider_type)}</div>
        </div>
        <span className="shrink-0 whitespace-nowrap rounded-md border border-border bg-background/60 px-2 py-1 font-mono text-xl text-muted-foreground" title="Requests routed to this server">
          {formatCompact(requests)} req
        </span>
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-1.5">
        <StatusBadge status={backend.status} wolEnabled={backend.wol_enabled} />
        {(state === "online" || state === "degraded") && <span className="font-mono text-xl text-muted-foreground">{formatMs(backend.latency_ms)}</span>}
        <StreamingBadge streams={streams} now={now} />
        {queued > 0 && (
          <span className="inline-flex items-center gap-1 rounded-full border border-yellow-400/60 bg-yellow-400/10 px-2.5 py-0.5 font-mono text-xl text-yellow-700 dark:text-yellow-400" data-testid={`backend-queued-${backend.id}`} title="Requests held at the gateway until this server frees a slot (Max Concurrent Requests)">
            <Hourglass className="h-5 w-5" /> {queued} queued
          </span>
        )}
      </div>
      {requestList.length > 0 && (
        <ul className="mt-2 grid gap-0.5" data-testid={`backend-requests-${backend.id}`}>
          {requestList.slice(0, BACKEND_REQUESTS_SHOWN).map((s) => {
            const line = `${s.phase === "response" ? "⬅ " : "⏳ "}${modelLabel(s.model, s.upstreamModel, backend.name)}${s.apiKeyName ? ` · key ${s.apiKeyName}` : ""}${s.username ? ` · ${s.username}` : ""}`;
            const leg = showModels !== false ? s.tuned?.[backend.id] : undefined;
            const icon = showModels !== false ? endpointIcon(s.endpoint) : null;
            return (
              <li key={s.requestId} className={cn("min-w-0 truncate font-mono text-xl leading-snug", s.phase === "response" ? "text-emerald-600 dark:text-emerald-500" : "text-yellow-700 dark:text-yellow-400")} title={`${line} · ${s.phase === "response" ? "Response: this server is streaming tokens back" : "Waiting: sent to this server, queued until its first token"}${leg ? ` · tuned: ${tunedSummary(leg)}` : ""}`}>
                {leg && (
                  <span className="mr-1.5 rounded border border-sky-500/50 px-1 text-lg text-sky-600 dark:text-sky-400" data-testid={`backend-tuned-${backend.id}`}>
                    ⚙ tuned
                  </span>
                )}
                {icon && (
                  <span className="mr-1.5" data-testid={`backend-endpoint-${backend.id}`} title={endpointLabel(s.endpoint)}>
                    {icon}
                  </span>
                )}
                {s.source && (
                  <span className="mr-1.5 rounded border border-violet-500/50 px-1 text-lg text-violet-600 dark:text-violet-400" data-testid={`backend-source-${backend.id}`} title={`Came in through the ${s.source} emulation`}>
                    {s.source}
                  </span>
                )}
                {line}
                <span className="text-muted-foreground"> · {elapsedLabel(s.startedAt, now)}</span>
              </li>
            );
          })}
          {requestList.length > BACKEND_REQUESTS_SHOWN && (
            <li className="font-mono text-xl leading-snug text-muted-foreground" data-testid={`backend-requests-more-${backend.id}`}>
              +{requestList.length - BACKEND_REQUESTS_SHOWN} more
            </li>
          )}
        </ul>
      )}
      <div className="mt-3">
        <div className="text-lg uppercase tracking-wide text-muted-foreground">Models</div>
        {pills.length === 0 ? (
          <div className="mt-1 text-xl text-muted-foreground">No models routed here yet</div>
        ) : (
          <ul className="mt-1 flex flex-wrap gap-1">
            {pills.slice(0, shown).map((m) => (
              <li
                key={m}
                className={cn(
                  "max-w-full truncate rounded px-2 py-1 font-mono text-xl",
                  answering.includes(m) ? "bg-emerald-500/20 font-semibold text-emerald-600 dark:text-emerald-500 ring-1 ring-emerald-400/70 animate-pulse" : asked.includes(m) ? "bg-yellow-400/15 text-yellow-700 dark:text-yellow-400 ring-1 ring-yellow-400/60" : "bg-muted",
                )}
                title={answering.includes(m) ? `${m} · answering now` : m}
                data-active={answering.includes(m) || undefined}
              >
                {m}
              </li>
            ))}
            {pills.length > shown && (
              <li className="rounded bg-muted/60 px-2 py-1 text-xl text-muted-foreground" title={pills.slice(shown).join(", ")} data-testid={`backend-models-more-${backend.id}`}>
                +{pills.length - shown} more
              </li>
            )}
          </ul>
        )}
      </div>
    </div>
  );
}
const BackendNode = memo(BackendNodeComponent);

const nodeTypes: NodeTypes = { ingress: IngressNode, gateway: GatewayNode, backend: BackendNode, client: ClientNode, userKeys: UserKeysNode };
const edgeTypes: EdgeTypes = { animated: AnimatedEdge, arm: ArmEdge };

// ------------------------------------------------------------------ graph
export interface TopologyUser {
  id: number;
  username: string;
  /** Shown on the user's card when set (dashboard only: the kiosk never receives user avatars). */
  avatar_url?: string | null;
}

export interface TopologyGraphProps {
  backends: BackendLive[];
  modelsByBackend: Record<number, string[]>;
  totalModels: number;
  edges: Record<string, EdgeState>;
  inFlight: InFlightStream[];
  now: number;
  activeStreams: number;
  rpm: number;
  totalRequests: number;
  totalTokens: number;
  promptTokens?: number;
  completionTokens?: number;
  requestsByBackend: Record<number, number>;
  mode: string | null;
  apiKeys: ApiKey[];
  keysSeen: Record<number, ClientSeen>;
  users: TopologyUser[];
  usersSeen: Record<number, ClientSeen>;
  anonymousRequests: number;
  showKeys: boolean;
  showUsers: boolean;
  /** Only show traffic of this user (admin view). */
  userFilter: number | null;
  className?: string;
  /**
   * Wall display: the mouse wheel zooms and dragging pans, the graph may shrink much further, and it re-fits itself
   * (every backend and stream in view) whenever nobody has touched it for a while.
   */
  kiosk?: boolean;
  /**
   * Kiosk "Auto-Fit to Screen" (default on): the camera follows whatever has to be framed (nodes, arms of the
   * requests in flight) and re-fits every `KIOSK_REFIT_EVERY_MS`, so a wall display keeps everything in view. Off:
   * only the first fit and resizes.
   */
  autoFit?: boolean;
  /** "Show Cable Labels" (default on): a cable tag on every lane and wide lanes; off = bare, tightly stacked wires. */
  showTags?: boolean;
  /** "Max Connection Visuals" (`GatewaySettings.topology_max_lanes`): curves drawn per hop, the rest "+N more". */
  maxLanes?: number;
  /** "Show Hardware Metrics" (default off here): the gateway host's CPU / memory on the gateway card. */
  showHardware?: boolean;
  /** Latest reading of the gateway host (HARDWARE frames); null until one arrived. */
  hardware?: HardwareSample | null;
  /**
   * Model names may be shown (default on). The kiosk passes its "Show models" choice: off also hides the "⚙ tuned"
   * marks of legs sent with a target's Advanced Settings (the server strips them from kiosk events as well).
   */
  showModels?: boolean;
}

export const USER_CARD_WIDTH = 400;
export const GATEWAY_CARD_WIDTH = 450;
export const BACKEND_CARD_WIDTH = 500;
const CLIENTS_X = 40;
const BACKENDS_X = 2890;
/**
 * Left edge of each column with nothing in flight: one client column (User & Keys cards, 400px), the gateway (450px)
 * and the servers (500px). Under load the client and server columns slide outward, at most `MAX_HOP_STRETCH` each
 * (`balanceLayout`); the gateway never moves sideways. The gateway sits in the exact centre between the two other
 * columns, so both hops keep the same 1000px gap: the resting graph is already wide (16:9 to 32:9 walls), its arcs
 * flat and its cable tags at their full width. The rows are packed tight (`ROW_BACKEND`, `CARD_GAP`) and the arcs
 * stay flat (`ARM_LANE_STEP`). One client column, so nothing crosses.
 */
export const COL = { clients: CLIENTS_X, gateway: (CLIENTS_X + USER_CARD_WIDTH + BACKENDS_X - GATEWAY_CARD_WIDTH) / 2, backends: BACKENDS_X };
/** Rough rendered height of the gateway card (header, 3x2 jumbo stats, footer): it is centred on the column. */
const GATEWAY_CARD_HEIGHT = 470;
/** Extra height of the gateway card's CPU / memory tiles ("Show Hardware Metrics"): an 8px gap plus one 128px tile row. */
const GATEWAY_HARDWARE_HEIGHT = 136;

/** Rough rendered height of the gateway card, with or without its hardware meters. */
export function gatewayCardHeight(showHardware: boolean): number {
  return GATEWAY_CARD_HEIGHT + (showHardware ? GATEWAY_HARDWARE_HEIGHT : 0);
}
/** Rough rendered height of a backend card with its request lines and model chips: centred on its row. */
const BACKEND_CARD_HEIGHT = 520;
/** Height the column needs with only the aggregated card: the arcs run between columns, never across rows. */
const ROW_CLIENT = 120;
/**
 * Rendered height of the aggregated Incoming Requests card (header + 2x2 jumbo stats). Its title wraps onto a second
 * line in most fonts (no web font is bundled), so the header is two 36px lines and the subtitle, not the 64px icon.
 */
export const INGRESS_CARD_HEIGHT = 344;
/** A client card's name is never cut mid-word: it wraps, at most onto this many lines (then "…" and a tooltip). */
export const TITLE_MAX_LINES = 2;
/** Height of one more line of a 30px card title. */
const TITLE_LINE_HEIGHT = 36;
/** Characters of a 30px title that fit next to the icon and the count on one line of a 400px card. */
const TITLE_CHARS_PER_LINE = 14;
/** Lines a client card's title takes (a guess from its length: React Flow's measurement corrects it). */
export function titleLines(title: string): number {
  return Math.min(TITLE_MAX_LINES, Math.max(1, Math.ceil(title.length / TITLE_CHARS_PER_LINE)));
}
/** The Anonymous clients card: header with a two-line "Anonymous clients" title, plus the streaming row while busy. */
export function anonymousCardHeight(busy: boolean): number {
  return 106 + (titleLines("Anonymous clients") - 1) * TITLE_LINE_HEIGHT + (busy ? 48 : 0);
}
/** Least vertical gap between two client cards: arcs run in the gaps between columns, so this only separates the cards. */
export const CARD_GAP = 40;

/** Rough rendered height of a User & Keys card, so the column can be stacked without overlaps. */
export function userCardHeight(keys: number, showKeys: boolean, busy: boolean, lines = 1): number {
  const chipRows = showKeys ? Math.max(1, Math.ceil(Math.min(keys, KEYS_COLLAPSED + 1) / 2)) : 0;
  return 116 + (Math.min(lines, TITLE_MAX_LINES) - 1) * TITLE_LINE_HEIGHT + (busy ? 48 : 0) + (showKeys ? 36 + chipRows * 44 : 0);
}

/** Client cards whose rendered height React Flow reports: the column is re-stacked around them. */
export const isClientCard = (id: string) => id === "ingress" || id === "anonymous" || id === "keys-unowned" || id.startsWith("user-");

/**
 * The client column, top to bottom: every card at least as tall as React Flow measured it (a title that wrapped, a
 * key list that was expanded, a font wider than guessed), never shorter than its estimate, `gap` between any two.
 * Returns each card's offset from the column top, its height and the column's total height.
 */
export function stackColumn(cards: ReadonlyArray<{ id: string; height: number }>, measured: ReadonlyMap<string, number> = new Map(), gap = CARD_GAP): { tops: Map<string, number>; heights: Map<string, number>; total: number } {
  const tops = new Map<string, number>();
  const heights = new Map<string, number>();
  let y = 0;
  cards.forEach((card, i) => {
    const height = Math.max(card.height, finite(measured.get(card.id), 0));
    if (i > 0) y += gap;
    tops.set(card.id, y);
    heights.set(card.id, height);
    y += height;
  });
  return { tops, heights, total: y };
}
/** Backend rows: a jumbo card with its 3 request lines, "+N more" and model chips, plus a little air. */
const ROW_BACKEND = BACKEND_CARD_HEIGHT + 40;
export const GATEWAY_ID = "gateway";
/** Every camera move (dashboard and kiosk): 18% padding around the exact frame (the kiosk: see `fitPadding`). */
export const FIT_BOUNDS = { padding: 0.18, duration: 800 } as const;
/**
 * Kiosk safe zones (screen px): the camera keeps every card, arc and tag clear of what `KioskTopology` lays over the
 * canvas, the clock (and the toolbar while the mouse moves) at the top, the live stats bar at the bottom. Screen px,
 * not a buffer around the frame: graph units shrink with the zoom, and a tall graph slid back under the overlays.
 */
export const KIOSK_SAFE_ZONE = { top: 130, bottom: 150 } as const;
/** A safe zone never takes more than this share of the canvas height, so a short window still shows the graph. */
export const SAFE_ZONE_MAX_SHARE = 0.2;

/** Padding as React Flow's fit applies it (`getViewportForBounds`): a ratio all round, or px above and below. */
export type FitPadding = number | { x: number; top: `${number}px`; bottom: `${number}px` };

/**
 * The padding of every fit: the dashboard (nothing lies over its canvas) `FIT_BOUNDS.padding` all round; the kiosk
 * the same at the sides and its `KIOSK_SAFE_ZONE`s above and below. The frame itself stays exact (`frameBounds`).
 */
export function fitPadding(kiosk: boolean, canvasHeight: number): FitPadding {
  if (!kiosk) return FIT_BOUNDS.padding;
  const zone = (px: number) => `${Math.floor(Math.min(px, canvasHeight * SAFE_ZONE_MAX_SHARE))}px` as const;
  return { x: FIT_BOUNDS.padding, top: zone(KIOSK_SAFE_ZONE.top), bottom: zone(KIOSK_SAFE_ZONE.bottom) };
}
/** Lowest zoom of both views, so the camera can always fit every server, however many there are. */
export const MIN_ZOOM = 0.05;
/**
 * Ease-out cubic for every camera move. React Flow's default ease-in-out starts at rest, so a move retargeted before
 * it ended (a resize, new requests) crept along at < 1% per frame and never arrived; ease-out moves at once.
 */
export const CAMERA_EASE = (t: number): number => 1 - (1 - t) ** 3;
/**
 * After a zoom, pan or drag by hand, changes of what is shown leave the camera alone this long (dashboard and kiosk;
 * a resize still fits). Then the view follows everything again.
 */
export const KIOSK_REFIT_IDLE_MS = 20_000;
/** Kiosk Auto-Fit: how often the view is re-framed even when nothing came or went. */
export const KIOSK_REFIT_EVERY_MS = 10_000;

type TopologyNode = IngressNodeType | GatewayNodeType | BackendNodeType | ClientNodeType | UserKeysNodeType;

/**
 * `mergeNodes` for the topology: nodes the user dragged stay where they were put, and the gateway can never be
 * dropped, whatever the new layout contains.
 */
export function mergeTopologyNodes<T extends Node>(previous: T[], next: T[], moved: ReadonlySet<string> = new Set()): T[] {
  const merged = mergeNodes(previous, next, (old) => moved.has(old.id));
  if (!merged.some((n) => n.id === GATEWAY_ID)) {
    const gateway = previous.find((n) => n.id === GATEWAY_ID);
    if (gateway) merged.push(gateway);
  }
  return merged;
}
const ARROW = { type: MarkerType.ArrowClosed, width: 14, height: 14, color: "hsl(240 4% 45%)" } as const;

/** Room (px) above / below an arc for its cable tag (42px outline, centred on the wire) and ~30px of air. */
export const ARM_TAG_PAD = 52;
/** Room (px) beside a bare wire: its chevrons and arrowheads. */
export const ARM_WIRE_PAD = 14;

/** The part of an arm the fit needs: its two nodes and how far its arcs bow away from the baseline. */
export interface ArmSpan {
  source: string;
  target: string;
  lift: number;
  /** Tags shown: the arcs bow `lift` × `apexSlant` (as `ArmEdge` draws them). */
  showTags?: boolean;
  /**
   * "request": only the request arc above the baseline is drawn; "response": the faint request trace above and the
   * response arc (with its tag) below. Unknown: both sides wear a tag.
   */
  phase?: RequestPhase;
}

/** Card edge to card edge of each hop with nothing in flight. */
const HOP_GAP = { client: COL.gateway - COL.clients - USER_CARD_WIDTH, backend: COL.backends - COL.gateway - GATEWAY_CARD_WIDTH } as const;
/** The gateway moves in steps, so a 100 ms tick never jiggles the layout by a pixel or two. */
export const GATEWAY_SHIFT_STEP = 20;
/**
 * A hop's outer column slides this far outward (px) per request beyond the first on its side's busiest hop: every
 * request in flight there, the "+N more" beyond the drawn lanes included.
 */
export const HOP_STRETCH_PER_LANE = 120;
/**
 * The most a column ever slides outward (px per side), reached at 14 requests on a hop whatever Max Connection
 * Visuals draws: wide enough to fill an ultrawide (32:9) canvas and flatten the arcs (`armPath`'s handles scale with
 * the gap). The camera frames it (`frameBounds` follows the nodes' real x), so nothing is cropped.
 */
export const MAX_HOP_STRETCH = 1500;
/**
 * A drag shorter than this (px) is a click: it neither starts a drag (`nodeDragThreshold`) nor pins the node, so a
 * jittery click on a card never locks it out of the rebalancing for good.
 */
export const DRAG_PIN_DISTANCE = 8;

/** A node dropped at least `DRAG_PIN_DISTANCE` from its laid-out spot was really moved; anything shorter is a click. */
export function isRealDrag(dropped: { x: number; y: number }, laidOut: { x: number; y: number }): boolean {
  return Math.hypot(dropped.x - laidOut.x, dropped.y - laidOut.y) >= DRAG_PIN_DISTANCE;
}

/** One busy hop of the topology, as the layout sees it (centres of its two nodes, outermost lifts). */
export interface HopLoad {
  side: "client" | "backend";
  sourceY: number;
  targetY: number;
  /** Outermost lift above the baseline (every arm draws its request leg there) and below it (responses); 0 = none. */
  up: number;
  down: number;
  /**
   * Every request in flight on this hop, drawn or not (`RequestArm.count`, the "+N more" included): the busiest hop
   * of a side sets how far its column slides out.
   */
  requests: number;
}

export interface BalanceFrame {
  showTags: boolean;
  /** Top / bottom of the client and backend columns: the gateway never leaves this span. */
  top: number;
  bottom: number;
  gatewayTop: number;
  gatewayBottom: number;
  /** The gateway was dragged by hand: it stays put. */
  gatewayPinned?: boolean;
}

export interface LayoutBalance {
  /** The gateway moves this far down (negative: up). */
  gatewayDy: number;
  /** The client column moves this far sideways: 0 or negative (outward, to the left), never past -MAX_HOP_STRETCH. */
  clientShiftX: number;
  /** The server column moves this far sideways: 0 or positive (outward, to the right), never past MAX_HOP_STRETCH. */
  backendShiftX: number;
}

/**
 * How the layout makes room for the arms in flight. Sideways: the client and server columns slide outward,
 * `HOP_STRETCH_PER_LANE` per request beyond the first on their side's busiest hop (drawn or not) and never more than
 * `MAX_HOP_STRETCH`, so heavy traffic spreads the graph across a wide canvas and its hops get wider and flatter; the
 * gateway keeps its x, so each hop widens on its own side only. Vertically: the gateway, the shared end of every hop,
 * moves (in `GATEWAY_SHIFT_STEP`s, never out of the columns' span) to where columns plus arcs are shortest over the
 * widened hops: each apex follows it by half, so a stack of queued requests (all bowing up) pulls it down; a tagged
 * sloped hop's lanes grow with its slant, so it levels such a hop when that is shorter (rare on the 1000px+ hops, which
 * are nearly level already). Whatever height remains, the kiosk's fit zooms out for.
 */
export function balanceLayout(hops: readonly HopLoad[], frame: BalanceFrame): LayoutBalance {
  if (hops.length === 0) return { gatewayDy: 0, clientShiftX: 0, backendShiftX: 0 };
  const stretch = (side: HopLoad["side"]): number => {
    const requests = Math.max(0, ...hops.filter((hop) => hop.side === side).map((hop) => hop.requests));
    return Math.min(MAX_HOP_STRETCH, Math.max(0, requests - 1) * HOP_STRETCH_PER_LANE);
  };
  const clientStretch = stretch("client");
  const backendStretch = stretch("backend");
  const shift = { clientShiftX: -clientStretch || 0, backendShiftX: backendStretch };
  // a dragged gateway stays put; dragged cards keep their own x (mergeTopologyNodes), the rest still slide out
  if (frame.gatewayPinned) return { gatewayDy: 0, ...shift };
  const gap = { client: HOP_GAP.client + clientStretch, backend: HOP_GAP.backend + backendStretch };
  const pad = frame.showTags ? ARM_TAG_PAD : ARM_WIRE_PAD;
  /** Height of everything (columns + arcs) with the gateway moved by `dy`: the gateway ends every hop. */
  const extent = (dy: number): number => {
    let highest = frame.top;
    let lowest = frame.bottom;
    for (const hop of hops) {
      const sourceY = hop.side === "backend" ? hop.sourceY + dy : hop.sourceY;
      const targetY = hop.side === "client" ? hop.targetY + dy : hop.targetY;
      const slant = frame.showTags ? apexSlant(0, sourceY, gap[hop.side], targetY) : 1;
      const mid = (sourceY + targetY) / 2;
      if (hop.up > 0) highest = Math.min(highest, mid - hop.up * slant - pad);
      if (hop.down > 0) lowest = Math.max(lowest, mid + hop.down * slant + pad);
    }
    return lowest - highest;
  };
  // Candidates in GATEWAY_SHIFT_STEPs, the gateway card never leaving the columns' span; ties keep the smaller move.
  const from = Math.ceil(Math.min(0, frame.top - frame.gatewayTop) / GATEWAY_SHIFT_STEP);
  const to = Math.floor(Math.max(0, frame.bottom - frame.gatewayBottom) / GATEWAY_SHIFT_STEP);
  let gatewayDy = 0;
  let best = extent(0);
  for (let step = from; step <= to; step++) {
    const dy = step * GATEWAY_SHIFT_STEP;
    const height = extent(dy);
    if (height < best - 0.5 || (Math.abs(height - best) <= 0.5 && Math.abs(dy) < Math.abs(gatewayDy))) {
      best = height;
      gatewayDy = dy;
    }
  }
  return { gatewayDy: gatewayDy || 0, ...shift };
}

export function unionRect(a: Rect | null, b: Rect | null): Rect | null {
  if (!a || !b) return a ?? b;
  const x = Math.min(a.x, b.x);
  const y = Math.min(a.y, b.y);
  return { x, y, width: Math.max(a.x + a.width, b.x + b.width) - x, height: Math.max(a.y + a.height, b.y + b.height) - y };
}

/** Samples per curve when `armExtents` looks for its highest / lowest point. */
const EXTENT_SAMPLES = 16;

/** Highest (`side` -1) or lowest (+1) y the arc `armPath` draws between the two handles. */
function arcExtreme(sourceX: number, sourceY: number, targetX: number, targetY: number, offset: number, side: -1 | 1): number {
  const [p0, p1, p2, p3] = armPath(sourceX, sourceY, targetX, targetY, offset).points;
  let extreme = side < 0 ? Math.min(sourceY, targetY) : Math.max(sourceY, targetY);
  for (let i = 1; i < EXTENT_SAMPLES; i++) {
    const { y } = cubicPoint(p0, p1, p2, p3, i / EXTENT_SAMPLES);
    extreme = side < 0 ? Math.min(extreme, y) : Math.max(extreme, y);
  }
  return extreme;
}

/**
 * Everything the arms draw outside their nodes: the request arc bows `lift` px above the baseline between the two
 * handles (vertically centred on each node), the response arc as far below; the tagged side gets `ARM_TAG_PAD`, a
 * bare wire `ARM_WIRE_PAD`. The real curves are sampled, so a sloped hop is framed as tight as it is drawn. React
 * Flow's `fitView` only measures nodes, so a busy hop would spill out of the frame without these bounds.
 */
export function armExtents(arms: readonly ArmSpan[], rectOf: (nodeId: string) => Rect | undefined): Rect | null {
  let bounds: Rect | null = null;
  for (const arm of arms) {
    const source = rectOf(arm.source);
    const target = rectOf(arm.target);
    if (!source || !target) continue;
    const sourceX = source.x + source.width;
    const sourceY = source.y + source.height / 2;
    const targetY = target.y + target.height / 2;
    const tagPad = arm.showTags ? ARM_TAG_PAD : ARM_WIRE_PAD;
    const lift = Math.abs(arm.lift) * (arm.showTags ? apexSlant(sourceX, sourceY, target.x, targetY) : 1);
    // every arm draws its request leg above the baseline; only a response (or an unknown phase) draws below it
    const top = arcExtreme(sourceX, sourceY, target.x, targetY, -lift, -1) - (arm.phase === "response" ? ARM_WIRE_PAD : tagPad);
    const bottom = arm.phase === "request" ? Math.max(sourceY, targetY) : arcExtreme(sourceX, sourceY, target.x, targetY, lift, 1) + tagPad;
    const left = Math.min(source.x, target.x);
    const right = Math.max(source.x + source.width, target.x + target.width);
    bounds = unionRect(bounds, { x: left, y: top, width: right - left, height: bottom - top });
  }
  return bounds;
}

/** A rect the camera can frame: four finite numbers and a positive size (never NaN, Infinity or a 0-height card). */
export function isValidRect(rect: Rect | null | undefined): rect is Rect {
  if (!rect) return false;
  const { x, y, width, height } = rect;
  return [x, y, width, height].every(Number.isFinite) && width > 0 && height > 0;
}

/**
 * The exact rectangle the camera frames. Horizontally: the nodes where the layout put them (columns slid outward
 * under load, a node dragged anywhere), so the camera follows the stretch; a server card always reaches at least
 * `x + BACKEND_CARD_WIDTH`, so its right edge is never cropped, even before React Flow has measured it. Vertically: every node's full rect (its bottom is `y + height`, wherever the rebalance moved it) and everything the
 * arms draw outside them (`armExtents`: request arcs and their tags above, response arcs and tags below). A rect with
 * a non-finite or negative field is ignored; `null` when no valid frame remains.
 */
export function frameBounds(ids: readonly string[], rectOf: (nodeId: string) => Rect | undefined, arms: readonly ArmSpan[]): Rect | null {
  const usable = (rect: Rect | null | undefined): rect is Rect => Boolean(rect) && [rect!.x, rect!.y, rect!.width, rect!.height].every(Number.isFinite) && rect!.width >= 0 && rect!.height >= 0;
  const safeRectOf = (id: string): Rect | undefined => {
    const rect = rectOf(id);
    return usable(rect) ? rect : undefined;
  };
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  const include = (rect: Rect | null | undefined) => {
    if (!usable(rect)) return;
    minX = Math.min(minX, rect.x);
    maxX = Math.max(maxX, rect.x + rect.width);
    minY = Math.min(minY, rect.y);
    maxY = Math.max(maxY, rect.y + rect.height);
  };
  for (const id of ids) {
    const rect = safeRectOf(id);
    include(rect);
    if (rect && id.startsWith("backend-")) maxX = Math.max(maxX, rect.x + BACKEND_CARD_WIDTH);
  }
  include(armExtents(arms, safeRectOf));
  const bounds = { x: minX, y: minY, width: maxX - minX, height: maxY - minY };
  return isValidRect(bounds) ? bounds : null;
}

/**
 * The camera's frame of this render's layout: every node where the layout puts it (a pinned one where it was
 * dropped, as `mergeTopologyNodes` shows it) and the arms drawn from that same layout. Only the measured size comes
 * from the nodes React Flow holds (`shown`, at least the laid-out `sizes`): those are merged one commit later, and
 * framing their positions put a first burst's arcs around the previous layout (the gateway before its shift).
 */
export function layoutFrame(layout: readonly Node[], shown: readonly Node[], sizes: ReadonlyMap<string, { width: number; height: number }>, arms: readonly ArmSpan[], pinned: ReadonlyMap<string, { x: number; y: number }> = new Map()): Rect | null {
  const measured = new Map(shown.map((n) => [n.id, n.measured]));
  const byId = new Map(layout.map((n) => [n.id, n]));
  const rectOf = (id: string): Rect | undefined => {
    const node = byId.get(id);
    if (!node) return undefined;
    const position = pinned.get(id) ?? node.position;
    const size = sizes.get(id);
    const m = measured.get(id);
    return { x: position.x, y: position.y, width: Math.max(finite(m?.width, 0), size?.width ?? 0), height: Math.max(finite(m?.height, 0), size?.height ?? 0) };
  };
  return frameBounds([...byId.keys()], rectOf, arms);
}

export function TopologyGraph(props: TopologyGraphProps) {
  return (
    <ReactFlowProvider>
      <TopologyCanvas {...props} />
    </ReactFlowProvider>
  );
}

function TopologyCanvas(props: TopologyGraphProps) {
  const { backends, modelsByBackend, totalModels, edges, inFlight, now, activeStreams, rpm, totalRequests, totalTokens, promptTokens = 0, completionTokens = 0, requestsByBackend, mode, apiKeys, keysSeen, users, usersSeen, anonymousRequests, showKeys, showUsers, userFilter, className, kiosk = false, autoFit = true, maxLanes = MAX_LANES_PER_HOP, showTags = true, showHardware = false, hardware = null, showModels = true } = props;
  const racing = Object.values(edges).some((e) => e.kind === "race");
  const gatewayHeight = gatewayCardHeight(showHardware);

  // Where the user dropped the nodes they dragged: the layout rebalances around them (read on every re-layout).
  const draggedRef = useRef(new Map<string, { x: number; y: number }>());
  // Client cards as React Flow measured them: a wrapped title or a long key list re-stacks the column (never overlaps).
  const [measuredHeights, setMeasuredHeights] = useState<ReadonlyMap<string, number>>(() => new Map());
  const { nodes: layoutNodes, flowEdges, sizes } = useMemo(() => {
    const nodes: TopologyNode[] = [];
    const flowEdges: Array<AnimatedEdgeType | ArmEdgeType> = [];
    // Every request in flight gets its own arm; "streams" are the ones already answering (response phase).
    const visibleRequests = inFlight.filter((s) => userFilter === null || s.userId === userFilter);
    const visibleStreams = visibleRequests.filter((s) => s.phase === "response");
    const edgeVisible = (e: EdgeState | undefined) => (e && (userFilter === null || e.userId === userFilter) ? e : undefined);

    // ---- the User & Keys column: one card per user with their keys inside (+ unowned keys, + anonymous)
    const userList: TopologyUser[] = [...users];
    const addUser = (id: number | null | undefined, username: string | null | undefined) => {
      if (id != null && !userList.some((u) => u.id === id)) userList.push({ id, username: username ?? `user ${id}` });
    };
    for (const seen of Object.values(usersSeen)) addUser(seen.id, seen.name);
    for (const k of apiKeys) addUser(k.user_id, k.username);
    for (const r of visibleRequests) addUser(r.userId, r.username);
    userList.sort((a, b) => a.id - b.id);
    const userOrder = userList.map((u) => u.id);

    const keyList: Array<{ id: number; name: string; userId: number | null }> = apiKeys.map((k) => ({ id: k.id, name: k.name, userId: k.user_id }));
    for (const seen of Object.values(keysSeen)) if (!keyList.some((k) => k.id === seen.id)) keyList.push({ id: seen.id, name: seen.name, userId: seen.userId ?? null });
    keyList.sort((a, b) => a.id - b.id);
    const chip = (k: { id: number; name: string }): UserKeyChip => ({ id: k.id, name: k.name, inUse: visibleRequests.filter((r) => r.apiKeyId === k.id).length, count: keysSeen[k.id]?.count ?? 0 });
    const lit = (e: EdgeState | undefined) => Boolean(e && e.kind !== "idle");

    const column = showKeys || showUsers;
    // "Show All Users" lists every account; with only keys shown, the accounts owning a key (or sending traffic).
    const shownUsers = column
      ? userList.filter((u) => (userFilter === null || u.id === userFilter) && (showUsers || keyList.some((k) => k.userId === u.id) || visibleRequests.some((r) => r.userId === u.id)))
      : [];
    const unownedKeys = column && userFilter === null ? keyList.filter((k) => k.userId === null || !userList.some((u) => u.id === k.userId)) : [];
    const unownedIds = new Set(unownedKeys.map((k) => k.id));
    // Column: every request without a key whose user has no card. Ingress mode: only truly anonymous requests.
    const anonymousTraffic = column
      ? visibleRequests.filter((r) => r.apiKeyId === null && (r.userId === null || !shownUsers.some((u) => u.id === r.userId)))
      : visibleRequests.filter((r) => r.anonymous ?? (r.apiKeyId === null && r.userId === null));
    // A permanent fixture of the client column (also next to the aggregated ingress card): shown with 0 requests
    // and next to signed-in users alike.
    const showAnonymous = userFilter === null;

    type Card = { id: string; height: number; node: TopologyNode; edgeKind: EdgeKind; color: string; edgeId?: string };
    const cards: Card[] = [];
    if (!column) {
      // Users and keys hidden: one aggregated card for identified traffic (anonymous traffic keeps its own card).
      const edge = edgeVisible(edges["client->router"]);
      const identified = visibleRequests.filter((r) => !showAnonymous || !anonymousTraffic.includes(r));
      // the shared ingress wire also flashes for anonymous traffic: that belongs to the anonymous card
      const anonymousEdge = showAnonymous && edge?.apiKeyId == null && edge?.userId == null;
      cards.push({
        id: "ingress",
        edgeId: "client->router",
        height: INGRESS_CARD_HEIGHT,
        edgeKind: edge && !anonymousEdge ? edge.kind : identified.some((r) => r.phase === "response") ? "stream" : "idle",
        color: "#22d3ee",
        node: { id: "ingress", type: "ingress", position: { x: COL.clients, y: 0 }, data: { keys: apiKeys.length, rpm, totalRequests, active: Boolean(edge && edge.kind !== "idle" && !anonymousEdge) || identified.length > 0, streaming: visibleStreams.length }, draggable: true },
      });
    }
    for (const u of shownUsers) {
      const keys = keyList.filter((k) => k.userId === u.id).map(chip);
      const requests = visibleRequests.filter((r) => r.userId === u.id);
      const streaming = requests.filter((r) => r.phase === "response");
      const edgeLit = keys.some((k) => lit(edgeVisible(edges[keyEdgeKey(k.id)]))) || Object.entries(edges).some(([key, e]) => key.startsWith(`user:${u.id}->`) && e.kind !== "idle");
      const color = colorForUser(u.id, userOrder);
      const seen = usersSeen[u.id]?.count ?? 0;
      cards.push({
        id: `user-${u.id}`,
        height: userCardHeight(keys.length, showKeys, requests.length > 0, titleLines(`User: ${u.username}`)),
        edgeKind: edgeLit || streaming.length > 0 ? "stream" : "idle",
        color,
        node: {
          id: `user-${u.id}`,
          type: "userKeys",
          position: { x: COL.clients, y: 0 },
          data: { kind: "user", label: u.username, avatarUrl: u.avatar_url ?? null, sublabel: `${seen} request${seen === 1 ? "" : "s"} this session · ${keys.length} key${keys.length === 1 ? "" : "s"}`, count: seen, active: edgeLit || requests.length > 0, streaming, inFlight: requests.length, keys, showKeys, color, now },
          draggable: true,
        },
      });
    }
    if (unownedKeys.length) {
      const keys = unownedKeys.map(chip);
      const requests = visibleRequests.filter((r) => r.apiKeyId !== null && unownedIds.has(r.apiKeyId));
      const streaming = requests.filter((r) => r.phase === "response");
      const edgeLit = keys.some((k) => lit(edges[keyEdgeKey(k.id)]));
      cards.push({
        id: "keys-unowned",
        height: userCardHeight(keys.length, true, requests.length > 0, titleLines("Unassigned keys")),
        edgeKind: edgeLit || streaming.length > 0 ? "stream" : "idle",
        color: "#22d3ee",
        node: {
          id: "keys-unowned",
          type: "userKeys",
          position: { x: COL.clients, y: 0 },
          data: { kind: "unowned", label: "Unassigned keys", sublabel: "keys without an owning user", count: keys.reduce((n, k) => n + k.count, 0), active: edgeLit || requests.length > 0, streaming, inFlight: requests.length, keys, showKeys: true, color: "#22d3ee", now },
          draggable: true,
        },
      });
    }
    if (showAnonymous) {
      const edge = edges["client->router"];
      const streaming = anonymousTraffic.filter((r) => r.phase === "response");
      cards.push({
        id: "anonymous",
        height: anonymousCardHeight(streaming.length > 0),
        edgeKind: lit(edge) && edge?.apiKeyId == null ? (edge?.kind ?? "idle") : streaming.length ? "stream" : "idle",
        color: "#94a3b8",
        node: { id: "anonymous", type: "client", position: { x: COL.clients, y: 0 }, data: { kind: "anonymous", label: "Anonymous clients", count: anonymousRequests, active: (lit(edge) && edge?.apiKeyId == null) || anonymousTraffic.length > 0, streaming, color: "#94a3b8", now }, draggable: true },
      });
    }

    // Every card at least as tall as React Flow measured it, CARD_GAP apart: a wrapped name never overlaps the next card.
    const stack = stackColumn(cards, measuredHeights);
    for (const card of cards) card.height = stack.heights.get(card.id) ?? card.height;
    const columnHeight = stack.total;
    const backendRows = Math.max(backends.length, 1);
    const height = Math.max(columnHeight, (backendRows - 1) * ROW_BACKEND, column ? 0 : ROW_CLIENT);
    const centerY = height / 2;

    // Cards are stacked by their own height around the centre line: a long key list never overlaps the next card.
    const cardTop = new Map<string, number>(cards.map((card) => [card.id, centerY - columnHeight / 2 + (stack.tops.get(card.id) ?? 0)]));
    const backendY = (i: number) => centerY - ((backends.length - 1) * ROW_BACKEND) / 2 + i * ROW_BACKEND;

    // ---- one arm per in-flight request and hop ("Slenderman arms"): N concurrent requests = N curves.
    // Arms only need the node ids, so they are laid out first: the positions below make room for them.
    const nodeIds = new Set([...cards.map((c) => c.id), GATEWAY_ID, ...backends.map((b) => `backend-${b.id}`)]);
    const has = (nodeId: string): string | null => (nodeIds.has(nodeId) ? nodeId : null);
    const { arms, overflow } = capLanes(requestArms(visibleRequests, {
      gateway: "gateway",
      backendNode: (backendId) => has(`backend-${backendId}`),
      // Straight from the user's card (the key used lights up inside it) to the gateway: one hop, no crossings.
      clientNode: (r) => {
        if (!column) return (anonymousTraffic.includes(r) ? has("anonymous") : null) ?? has("ingress");
        return (r.userId !== null ? has(`user-${r.userId}`) : null) ?? (r.apiKeyId !== null && unownedIds.has(r.apiKeyId) ? has("keys-unowned") : null) ?? has("anonymous");
      },
    }), maxLanes);
    // the kiosk squeezes a busy hop's lanes into a fixed budget (see armLiftFor)
    const liftOf = (arm: (typeof arms)[number]) => armLiftFor(arm.index, showTags, Math.min(arm.count, maxLanes), kiosk);

    // ---- rebalance: busy hops slide their outer column outward (capped), the gateway moves away from the taller
    // overhang.
    // Nodes dragged by hand keep their place (mergeTopologyNodes) and are measured where the user put them.
    const pinned = draggedRef.current;
    const heightOf = new Map<string, number>([...cards.map((c) => [c.id, c.height] as const), [GATEWAY_ID, gatewayHeight], ...backends.map((b) => [`backend-${b.id}`, BACKEND_CARD_HEIGHT] as const)]);
    const laidOutCentre = new Map<string, number>([...cards.map((c) => [c.id, (cardTop.get(c.id) ?? 0) + c.height / 2] as const), [GATEWAY_ID, centerY], ...backends.map((b, i) => [`backend-${b.id}`, backendY(i)] as const)]);
    const centreOf = (id: string) => {
      const dragged = pinned.get(id);
      return dragged ? dragged.y + (heightOf.get(id) ?? 0) / 2 : (laidOutCentre.get(id) ?? centerY);
    };
    const hops = new Map<string, HopLoad>();
    for (const arm of arms) {
      const key = `${arm.source}->${arm.target}`;
      const lift = liftOf(arm);
      const hop = hops.get(key) ?? { side: arm.target === GATEWAY_ID ? "client" : "backend", sourceY: centreOf(arm.source), targetY: centreOf(arm.target), up: 0, down: 0, requests: 0 };
      hop.up = Math.max(hop.up, lift);
      if (arm.phase === "response") hop.down = Math.max(hop.down, lift);
      hop.requests = Math.max(hop.requests, arm.count); // all of the hop's requests, the "+N more" included
      hops.set(key, hop);
    }
    const columnIds = [...cards.map((c) => c.id), ...backends.map((b) => `backend-${b.id}`)];
    const gatewayCentre = centreOf(GATEWAY_ID);
    const balance = balanceLayout([...hops.values()], {
      showTags,
      top: Math.min(...columnIds.map((id) => centreOf(id) - (heightOf.get(id) ?? 0) / 2)),
      bottom: Math.max(...columnIds.map((id) => centreOf(id) + (heightOf.get(id) ?? 0) / 2)),
      gatewayTop: gatewayCentre - gatewayHeight / 2,
      gatewayBottom: gatewayCentre + gatewayHeight / 2,
      gatewayPinned: pinned.has(GATEWAY_ID),
    });

    for (const card of cards) {
      card.node.position = { x: COL.clients + balance.clientShiftX, y: cardTop.get(card.id) ?? 0 };
      nodes.push(card.node);
      flowEdges.push({ id: card.edgeId ?? `${card.id}->gateway`, source: card.id, target: "gateway", type: "animated", data: { kind: card.edgeKind, color: column ? card.color : undefined }, markerEnd: ARROW });
    }

    // The gateway is pushed unconditionally: nothing above or below can skip it.
    const held = heldAtGateway(visibleRequests);
    nodes.push({ id: GATEWAY_ID, type: "gateway", position: { x: COL.gateway, y: finite(centerY + balance.gatewayDy, 0) - gatewayHeight / 2 }, data: { activeStreams, rpm, totalRequests, promptTokens, completionTokens, totalTokens, mode, racing, models: totalModels, showHardware, hardware, held: held.length }, draggable: true });

    backends.forEach((b, i) => {
      const key = edgeKey(b.id);
      const edge = edgeVisible(edges[key]);
      const streams = visibleStreams.filter((s) => s.backendId === b.id);
      const pending = visibleRequests.filter((s) => s.phase === "request" && s.backendIds.includes(b.id));
      const color = streams.length ? colorForUser(streams[0].userId, userOrder) : edge?.userId != null ? colorForUser(edge.userId, userOrder) : undefined;
      nodes.push({
        id: `backend-${b.id}`,
        type: "backend",
        position: { x: COL.backends + balance.backendShiftX, y: backendY(i) - BACKEND_CARD_HEIGHT / 2 },
        data: { backend: b, models: modelsByBackend[b.id] ?? [], edge: edge?.kind ?? "idle", streams, pending, queued: held.filter((s) => s.queuedAt === b.id).length, now, requests: requestsByBackend[b.id] ?? 0, color: showKeys || showUsers ? color : undefined, showModels },
        draggable: true,
      });
      flowEdges.push({ id: key, source: "gateway", target: `backend-${b.id}`, type: "animated", data: { kind: edge?.kind ?? "idle", label: edge?.label, color: showKeys || showUsers ? color : undefined } });
    });

    // The shared base line under a bundle of arms stays dim so it never reads as "one merged request"
    // (transient signals such as a race, a cancellation or a wake-up keep their own look).
    const armed = new Set(arms.map((a) => `${a.source}->${a.target}`));
    for (const base of flowEdges) {
      const kind = (base.data as AnimatedEdgeData | undefined)?.kind;
      if (base.type === "animated" && armed.has(`${base.source}->${base.target}`) && (kind === "stream" || kind === "winner" || kind === "fallback")) base.data = { ...(base.data as AnimatedEdgeData), kind: "idle", label: undefined };
    }
    for (const arm of arms) {
      const r = arm.request;
      const server = r.backendId !== null ? backends.find((b) => b.id === r.backendId)?.name : undefined;
      const remapped = modelLabel(r.model, r.upstreamModel, server);
      // Only the gateway ➔ server leg that carried the settings; hidden wherever model names are hidden (kiosk).
      const leg = showModels && arm.serverSide && arm.backendId !== undefined ? r.tuned?.[arm.backendId] : undefined;
      // A media request (speech, a transcription, an image, a video) is marked on every leg, under the same rule.
      const icon = showModels ? endpointIcon(r.endpoint) : null;
      const mark = icon ? `${icon} ` : "";
      flowEdges.push({
        id: arm.id,
        source: arm.source,
        target: arm.target,
        type: "arm",
        zIndex: 2,
        data: {
          lift: liftOf(arm),
          showTags,
          routed: r.backendIds.length > 0 || r.backendId !== null,
          waitingFor: r.queuedAt != null ? backends.find((b) => b.id === r.queuedAt)?.name : undefined,
          overflow: overflow.get(arm.id),
          phase: arm.phase,
          // Client side speaks the requested name; the server side shows what is really running there.
          requestLabel: mark + (arm.serverSide ? remapped : r.apiKeyName ? `${r.model} · key ${r.apiKeyName}` : r.model),
          responseLabel: mark + (arm.serverSide ? r.upstreamModel : r.model),
          elapsed: elapsedLabel(r.startedAt, now),
          fallback: arm.serverSide && r.routingMode === "fallback",
          title: `${icon ? `${endpointLabel(r.endpoint)} · ` : ""}${remapped}${r.apiKeyName ? ` · key ${r.apiKeyName}` : ""}${r.username ? ` · ${r.username}` : ""}`,
          tuned: leg ? tunedSummary(leg) : undefined,
        },
      });
    }
    for (const node of nodes) node.deletable = false;
    for (const edge of flowEdges) edge.deletable = false;
    // Laid-out card sizes: the kiosk fit frames a card at least this large even before React Flow has measured it.
    const sizes = new Map<string, { width: number; height: number }>([...cards.map((c) => [c.id, { width: USER_CARD_WIDTH, height: c.height }] as const), [GATEWAY_ID, { width: GATEWAY_CARD_WIDTH, height: gatewayHeight }], ...backends.map((b) => [`backend-${b.id}`, { width: BACKEND_CARD_WIDTH, height: BACKEND_CARD_HEIGHT }] as const)]);
    return { nodes, flowEdges, sizes };
  }, [backends, modelsByBackend, totalModels, edges, inFlight, now, activeStreams, rpm, totalRequests, totalTokens, promptTokens, completionTokens, requestsByBackend, mode, apiKeys, keysSeen, users, usersSeen, anonymousRequests, showKeys, showUsers, userFilter, racing, maxLanes, showTags, kiosk, showHardware, hardware, gatewayHeight, showModels, measuredHeights]);

  // React Flow owns the node objects (measured size, dragged positions); each new layout is merged into them
  // instead of replacing them, so live events and re-renders never unmount or hide a node.
  const [nodes, setNodes, applyNodeChanges] = useNodesState<TopologyNode>(layoutNodes);
  const moved = useRef(new Set<string>());
  useEffect(() => {
    setNodes((previous) => mergeTopologyNodes(previous, layoutNodes, moved.current));
  }, [layoutNodes, setNodes]);

  // A zoom, pan or drag by hand: changes of what is shown leave the camera alone for KIOSK_REFIT_IDLE_MS.
  const lastTouched = useRef(0);
  const dragging = useRef(false);
  /** Frame and canvas size of the last fit: the same target is never fitted twice (a restarted move never arrives). */
  const lastFit = useRef("");
  const touched = useCallback(() => {
    lastTouched.current = Date.now();
    lastFit.current = ""; // the view is no longer where the camera put it
  }, []);
  const onNodeDragStart = useCallback(() => {
    dragging.current = true;
    touched();
  }, [touched]);
  // A node is pinned only when it was really moved away from its laid-out spot; dropped back there, it follows the
  // layout again. While it is being dragged, `mergeNodes` keeps it under the pointer.
  const layoutRef = useRef(layoutNodes);
  layoutRef.current = layoutNodes;
  const onNodeDragStop = useCallback((_: unknown, node: TopologyNode) => {
    dragging.current = false;
    touched();
    const laidOut = layoutRef.current.find((n) => n.id === node.id)?.position;
    if (laidOut && !isRealDrag(node.position, laidOut)) {
      moved.current.delete(node.id);
      draggedRef.current.delete(node.id);
      setNodes((previous) => mergeTopologyNodes(previous, layoutRef.current, moved.current));
      return;
    }
    moved.current.add(node.id);
    draggedRef.current.set(node.id, node.position);
  }, [setNodes, touched]);
  const onNodesChange = useCallback(
    (changes: NodeChange<TopologyNode>[]) => {
      applyNodeChanges(changes.filter((c) => c.type !== "remove"));
      // A client card's real height: only a change of more than 2px re-stacks the column, so this never loops.
      const sized = changes.filter((c): c is NodeDimensionChange => c.type === "dimensions" && isClientCard(c.id) && Boolean(c.dimensions));
      if (!sized.length) return;
      setMeasuredHeights((previous) => {
        let next: Map<string, number> | null = null;
        for (const c of sized) {
          const height = finite(c.dimensions?.height, 0);
          if (height <= 0 || Math.abs((previous.get(c.id) ?? 0) - height) <= 2) continue;
          next ??= new Map(previous);
          next.set(c.id, height);
        }
        return next ?? previous;
      });
    },
    [applyNodeChanges],
  );

  // ---- the camera: the one owner of every fit, on the dashboard and the kiosk alike
  const { fitBounds } = useReactFlow();
  const fitBoundsRef = useRef(fitBounds);
  fitBoundsRef.current = fitBounds;
  const kioskRef = useRef(kiosk);
  kioskRef.current = kiosk;
  const theme = useAppTheme();
  const container = useRef<HTMLDivElement>(null);
  const arms = useMemo<ArmSpan[]>(
    () => flowEdges.filter((e) => e.type === "arm").map((e) => ({ source: e.source, target: e.target, lift: (e.data as ArmEdgeData | undefined)?.lift ?? 0, showTags: (e.data as ArmEdgeData | undefined)?.showTags !== false, phase: (e.data as ArmEdgeData | undefined)?.phase })),
    [flowEdges],
  );
  // The exact rectangle to frame, from this render's layout and the arms drawn from it (see `layoutFrame`), each card
  // at least its laid-out size: never React Flow's own bounds, which skip a card that has not been measured yet.
  const frame = useMemo(() => layoutFrame(layoutNodes, nodes, sizes, arms, draggedRef.current), [layoutNodes, nodes, sizes, arms]);
  // In whole pixels: the 100 ms tick rebuilds identical nodes, and that must not restart the camera.
  const frameKey = frame ? [frame.x, frame.y, frame.width, frame.height].map(Math.round).join(",") : "";
  const target = useRef({ frame, frameKey });
  target.current = { frame, frameKey };
  const fitted = useRef(false);
  const camera = useRef<(duration: number, force?: boolean) => void>(() => {});
  /** Canvas size (whole px) the ResizeObserver last reported: a notification for the same size schedules nothing. */
  const canvasSize = useRef("");
  // Mounted once: every value the camera reads lives in a ref, so no re-render ever replaces the observer.
  useEffect(() => {
    let frameId = 0;
    camera.current = (duration, force = false) => {
      cancelAnimationFrame(frameId);
      // a frame later, so React Flow's own ResizeObserver has stored the canvas size fitBounds reads
      frameId = requestAnimationFrame(() => {
        const element = container.current;
        const { frame: rect, frameKey: key } = target.current;
        if (!element || !element.clientWidth || !element.clientHeight || !isValidRect(rect)) return;
        const fit = `${key}@${element.clientWidth}x${element.clientHeight}`;
        if (!force && fit === lastFit.current) return; // already there, or on its way
        lastFit.current = fit;
        // the first fit is instant: the page opens framed instead of zooming in from React Flow's default viewport
        const first = !fitted.current;
        fitted.current = true;
        // fitBounds hands `padding` to getViewportForBounds as it is, px per side included; only its options type
        // still says `number` (@xyflow/react 12.12)
        const padding = fitPadding(kioskRef.current, element.clientHeight) as number;
        void fitBoundsRef.current(rect, { padding, duration: first ? 0 : duration, ease: CAMERA_EASE }).then((done) => {
          if (done || lastFit.current !== fit) return;
          // React Flow had no pan / zoom yet: the next trigger tries again
          lastFit.current = "";
          if (first) fitted.current = false;
        });
      });
    };
    const element = container.current;
    if (!element || typeof ResizeObserver === "undefined") return () => cancelAnimationFrame(frameId);
    // the window, fullscreen or the page resized the canvas: follow it at once, no move lagging behind the edge
    const observer = new ResizeObserver((entries) => {
      const box = entries[entries.length - 1]?.contentRect;
      const size = `${Math.round(box?.width ?? element.clientWidth)}x${Math.round(box?.height ?? element.clientHeight)}`;
      if (size === canvasSize.current) return;
      canvasSize.current = size;
      camera.current(0);
    });
    observer.observe(element);
    return () => {
      cancelAnimationFrame(frameId);
      observer.disconnect();
    };
  }, []);
  // A kiosk with Auto-Fit off keeps whatever zoom it has (the first fit and resizes still frame it).
  const follow = !kiosk || autoFit;
  // What has to be framed changed (cards came, went or grew, the gateway shifted, arms were drawn): move there.
  useEffect(() => {
    if (fitted.current && (!follow || dragging.current || Date.now() - lastTouched.current < KIOSK_REFIT_IDLE_MS)) return;
    camera.current(FIT_BOUNDS.duration);
  }, [frameKey, follow]);
  useEffect(() => {
    if (!kiosk || !autoFit) return undefined;
    const timer = window.setInterval(() => {
      if (!dragging.current && Date.now() - lastTouched.current >= KIOSK_REFIT_IDLE_MS) camera.current(FIT_BOUNDS.duration, true);
    }, KIOSK_REFIT_EVERY_MS);
    return () => window.clearInterval(timer);
  }, [kiosk, autoFit]);
  /** The fit button: frame everything now, and let changes steer the camera again. */
  const fitNow = useCallback(() => {
    lastTouched.current = 0;
    camera.current(FIT_BOUNDS.duration, true);
  }, []);

  return (
    <div ref={container} className={cn("rflow-canvas relative h-[620px] w-full overflow-hidden rounded-xl border border-border bg-grid", className)}>
      <ReactFlow
        nodes={nodes}
        edges={flowEdges}
        onNodesChange={onNodesChange}
        onNodeDragStart={onNodeDragStart}
        onNodeDragStop={onNodeDragStop}
        nodeDragThreshold={DRAG_PIN_DISTANCE}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        minZoom={MIN_ZOOM}
        maxZoom={kiosk ? 2.5 : 2}
        nodesConnectable={false}
        elementsSelectable={false}
        deleteKeyCode={null}
        onlyRenderVisibleElements={false}
        // kiosk: wheel = smooth zoom, drag = pan; elsewhere the wheel scrolls the canvas
        panOnScroll={!kiosk}
        zoomOnScroll={kiosk}
        zoomOnPinch
        panOnDrag
        onMoveStart={(event) => {
          if (event) touched(); // a zoom / pan by hand, not the camera
        }}
        zoomOnDoubleClick={false}
        proOptions={{ hideAttribution: true }}
        colorMode={theme}
      >
        {/* kiosk: no zoom / pan buttons on the wall display (wheel zoom and drag pan still work) */}
        {!kiosk && (
          <Controls showInteractive={false} showFitView={false} position="bottom-right" onZoomIn={touched} onZoomOut={touched}>
            {/* React Flow's own fit button frames measured nodes only: this one frames cards, arcs and tags */}
            <ControlButton onClick={fitNow} aria-label="Fit view" title="Fit view">
              <Maximize />
            </ControlButton>
          </Controls>
        )}
      </ReactFlow>
      {backends.length === 0 && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <div className="rounded-lg border border-dashed border-border bg-background/80 px-4 py-3 text-sm text-muted-foreground">
            No backends yet — add one under <span className="font-medium text-foreground">Backends</span>.
          </div>
        </div>
      )}
    </div>
  );
}
