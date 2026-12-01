import ELK from "elkjs/lib/elk.bundled.js";
import type { Direction } from "../store/useHubStore";
import type { EdgeSpec, NodeInstance, NodePosition } from "../types/schema";

const elk = new ELK();

export const STAGE_NODE_W = 228;
export const STAGE_NODE_H = 104;

export function isLoopEdgeSpec(edge: Pick<EdgeSpec, "condition" | "source_port">): boolean {
  const c = (edge.condition ?? "").trim().toLowerCase();
  return c.startsWith("loop") || c.startsWith("on_reject") || edge.source_port === "loop" || edge.source_port === "reject";
}

export function parseLoopLimit(condition?: string | null, fallback = 2): number {
  const c = (condition ?? "").trim();
  const idx = c.indexOf(":");
  if (idx !== -1) {
    const n = Number.parseInt(c.slice(idx + 1), 10);
    if (!Number.isNaN(n) && n >= 1 && n <= 10) return n;
  }
  return fallback;
}

export function wouldEdgeCreateCycle(
  nodes: NodeInstance[],
  edges: EdgeSpec[],
  sourceId: string,
  targetId: string,
): boolean {
  if (sourceId === targetId) return true;
  const adj = new Map<string, string[]>();
  for (const n of nodes) adj.set(n.id, []);
  for (const e of edges) {
    if (isLoopEdgeSpec(e)) continue;
    adj.get(e.source_node)?.push(e.target_node);
  }
  // Check if sourceId is already reachable from targetId along forward edges
  const seen = new Set<string>();
  const stack = [targetId];
  while (stack.length > 0) {
    const cur = stack.pop()!;
    if (cur === sourceId) return true;
    if (seen.has(cur)) continue;
    seen.add(cur);
    for (const nxt of adj.get(cur) ?? []) {
      if (!seen.has(nxt)) stack.push(nxt);
    }
  }
  return false;
}

/** Deterministic immediate topological fallback layout while ELK finishes or for tiny graphs. */
export function computeFallbackPositions(
  nodes: NodeInstance[],
  edges: EdgeSpec[],
  direction: Direction,
): Record<string, NodePosition> {
  const map = new Map(nodes.map((n) => [n.id, n]));
  const indeg = new Map<string, number>(nodes.map((n) => [n.id, 0]));
  const adj = new Map<string, string[]>(nodes.map((n) => [n.id, []]));
  for (const e of edges) {
    if (isLoopEdgeSpec(e)) continue;
    if (map.has(e.source_node) && map.has(e.target_node) && e.source_node !== e.target_node) {
      adj.get(e.source_node)!.push(e.target_node);
      indeg.set(e.target_node, (indeg.get(e.target_node) ?? 0) + 1);
    }
  }
  const layer = new Map<string, number>();
  const q: string[] = [];
  for (const [id, deg] of indeg.entries()) {
    if (deg === 0) {
      q.push(id);
      layer.set(id, 0);
    }
  }
  while (q.length > 0) {
    const cur = q.shift()!;
    const l = layer.get(cur) ?? 0;
    for (const nxt of adj.get(cur) ?? []) {
      layer.set(nxt, Math.max(layer.get(nxt) ?? 0, l + 1));
      indeg.set(nxt, (indeg.get(nxt) ?? 1) - 1);
      if (indeg.get(nxt) === 0) q.push(nxt);
    }
  }
  const byLayer = new Map<number, NodeInstance[]>();
  for (const n of nodes) {
    const l = layer.get(n.id) ?? 0;
    const arr = byLayer.get(l) ?? [];
    arr.push(n);
    byLayer.set(l, arr);
  }
  const out: Record<string, NodePosition> = {};
  const gapMain = direction === "LR" ? 310 : 196;
  const gapCross = direction === "LR" ? 156 : 276;
  for (const [l, grp] of byLayer.entries()) {
    grp.forEach((n, idx) => {
      const offsetCross = (idx - (grp.length - 1) / 2) * gapCross;
      out[n.id] =
        direction === "LR"
          ? { x: Math.round(l * gapMain), y: Math.round(offsetCross + 160) }
          : { x: Math.round(offsetCross + 260), y: Math.round(l * gapMain) };
    });
  }
  return out;
}

/** Compute enterprise layered layout via Eclipse Layout Kernel (`elkjs`), supporting loops & branches. */
export async function computeElkLayout(
  nodes: NodeInstance[],
  edges: EdgeSpec[],
  direction: Direction,
): Promise<Record<string, NodePosition>> {
  if (nodes.length === 0) return {};
  const nodeIds = new Set(nodes.map((n) => n.id));
  const elkEdges = edges
    .filter((e) => !isLoopEdgeSpec(e) && nodeIds.has(e.source_node) && nodeIds.has(e.target_node))
    .map((e) => ({
      id: e.id,
      sources: [e.source_node],
      targets: [e.target_node],
    }));

  try {
    const graph = await elk.layout({
      id: "root",
      layoutOptions: {
        "elk.algorithm": "layered",
        "elk.direction": direction === "LR" ? "RIGHT" : "DOWN",
        "elk.spacing.nodeNode": direction === "LR" ? "44" : "56",
        "elk.layered.spacing.nodeNodeBetweenLayers": direction === "LR" ? "66" : "68",
        "elk.layered.spacing.edgeNodeBetweenLayers": "32",
        "elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX",
        "elk.padding": "[top=32,left=32,bottom=32,right=32]",
      },
      children: nodes.map((n) => ({
        id: n.id,
        width: STAGE_NODE_W,
        height: STAGE_NODE_H,
      })),
      edges: elkEdges,
    });
    const out: Record<string, NodePosition> = {};
    for (const ch of graph.children ?? []) {
      out[ch.id] = {
        x: Math.round(ch.x ?? 0),
        y: Math.round(ch.y ?? 0),
      };
    }
    return out;
  } catch {
    return computeFallbackPositions(nodes, edges, direction);
  }
}
