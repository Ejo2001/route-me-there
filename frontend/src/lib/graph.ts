import type { Node } from "@xyflow/react";

export const finite = (value: number | undefined, fallback: number): number => (typeof value === "number" && Number.isFinite(value) ? value : fallback);

/**
 * Fold a freshly computed set of nodes into the ones React Flow is already showing. React Flow hides a node
 * until it has been measured, and a brand-new node object has no measurement: replacing every node on each
 * re-render (a health check, a WebSocket event, a poll) made blocks blink out or vanish. Merging keeps the
 * measured size and selection of existing nodes, keeps the on-screen position where `keepPosition` says so
 * (a node being dragged, or one the user moved) and never lets a non-finite coordinate through.
 */
export function mergeNodes<T extends Node>(previous: T[], next: T[], keepPosition: (old: T) => boolean = () => false): T[] {
  const byId = new Map(previous.map((n) => [n.id, n]));
  return next.map((node, index) => {
    const old = byId.get(node.id);
    const wanted = old && (old.dragging || keepPosition(old)) ? old.position : node.position;
    const position = { x: finite(wanted?.x, finite(old?.position.x, index * 320)), y: finite(wanted?.y, finite(old?.position.y, 0)) };
    return old ? { ...old, ...node, position, measured: old.measured } : { ...node, position };
  });
}
