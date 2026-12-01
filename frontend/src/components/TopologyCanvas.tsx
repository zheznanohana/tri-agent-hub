import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
} from "react";
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  ConnectionMode,
  EdgeLabelRenderer,
  getBezierPath,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  useViewport,
  type Connection,
  type Edge,
  type EdgeProps,
  type FinalConnectionState,
  type Node,
  type NodeProps,
  type OnConnectEnd,
  type OnNodeDrag,
  type OnNodesChange,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  AlertCircle,
  Check,
  CheckCircle2,
  Clock,
  GitBranch,
  GitCommitHorizontal,
  LayoutGrid,
  Map as MapIcon,
  Maximize2,
  Minus,
  PauseCircle,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
  XCircle,
} from "lucide-react";
import { useHubStore, type Direction } from "../store/useHubStore";
import type {
  ArtifactCell,
  EdgeSpec,
  NodeAttempt,
  NodeInstance,
  NodeKind,
  NodePosition,
  ScopeBand,
} from "../types/schema";
import {
  computeElkLayout,
  computeFallbackPositions,
  isLoopEdgeSpec,
  parseLoopLimit,
  STAGE_NODE_H,
  STAGE_NODE_W,
  wouldEdgeCreateCycle,
} from "../utils/graphLayout";
import { openDispatch } from "./CommandPalette";

const NODE_KIND_ZH: Record<NodeKind, string> = {
  memory_read: "记忆检索",
  jev_route: "JEV 路由",
  planner: "方案规划",
  agent_exec: "协同执行",
  code_review: "交叉审查",
  human_gate: "人工门禁",
  memory_write: "记忆沉淀",
};

const ALL_KINDS: NodeKind[] = [
  "memory_read",
  "jev_route",
  "planner",
  "agent_exec",
  "code_review",
  "human_gate",
  "memory_write",
];

const ATTEMPT_STATUS_MAP: Record<string, { label: string; dataStatus: string }> = {
  pending: { label: "待调度", dataStatus: "muted" },
  ready: { label: "就绪", dataStatus: "muted" },
  running: { label: "运行中", dataStatus: "running" },
  succeeded: { label: "已完成", dataStatus: "success" },
  failed: { label: "失败", dataStatus: "error" },
  timed_out: { label: "超时", dataStatus: "error" },
  cancelling: { label: "取消中", dataStatus: "waiting" },
  cancelled: { label: "已取消", dataStatus: "muted" },
  interrupted: { label: "执行中断", dataStatus: "waiting" },
  skipped: { label: "已跳过", dataStatus: "muted" },
  blocked: { label: "被阻断", dataStatus: "error" },
  waiting_gate: { label: "待审批", dataStatus: "waiting" },
};

function agentBucket(agent: string): string {
  if (agent.startsWith("codex")) return "codex";
  if (["claude", "agy", "jev", "tokenplan", "system"].includes(agent)) return agent;
  return "system";
}

function defaultAgentForKind(kind: NodeKind): NodeInstance["model_spec"]["agent"] {
  if (kind === "jev_route") return "jev";
  if (kind === "code_review") return "codex_review";
  if (kind === "planner") return "claude";
  if (kind === "agent_exec") return "codex";
  return "system";
}

function createNewNode(kind: NodeKind, seqIdx: number): NodeInstance {
  return {
    id: `n-${Date.now().toString(36).slice(-4)}${seqIdx}`,
    kind,
    definition_version: "1.0.0",
    title: `${NODE_KIND_ZH[kind] ?? kind} #${seqIdx}`,
    model_spec: {
      agent: defaultAgentForKind(kind),
      model: null,
      effort: "high",
      fallback_chain: [],
    },
    prompt: { template: "{{task}}\n\n{{prev_output}}", system_hint: "", variables: {} },
    isolation: "readonly",
    timeout_sec: 180,
    allow_auto_retry: false,
    max_retries: 0,
    config: {},
  };
}

function StatusIcon({ dataStatus }: { dataStatus: string }) {
  if (dataStatus === "success") return <CheckCircle2 size={13} aria-hidden />;
  if (dataStatus === "error") return <XCircle size={13} aria-hidden />;
  if (dataStatus === "waiting") return <PauseCircle size={13} aria-hidden />;
  if (dataStatus === "running") return <Clock size={13} aria-hidden />;
  return <AlertCircle size={13} aria-hidden />;
}

function formatDuration(ms?: number | null, startedAt?: string | null, nowMs?: number): string {
  if (typeof ms === "number" && ms >= 0) {
    return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
  }
  if (startedAt && nowMs) {
    const elapsed = Math.max(0, nowMs - Date.parse(startedAt));
    return `${(elapsed / 1000).toFixed(1)}s`;
  }
  return "—";
}

interface StageNodeData extends Record<string, unknown> {
  node: NodeInstance;
  direction: Direction;
  attempt?: NodeAttempt;
  isSelected: boolean;
  isEditing: boolean;
  nowMs: number;
  hasArtifacts: boolean;
  onQuickAdd: (sourceNodeId: string, anchorScreen: { x: number; y: number }) => void;
  onDelete: (nodeId: string) => void;
}

interface ArtifactNodeData extends Record<string, unknown> {
  artifact: ArtifactCell;
  direction: Direction;
  isSelected: boolean;
  canExtend: boolean;
  onSelect: (artifactId: string) => void;
  onExtend: (artifact: ArtifactCell) => void;
  onRollback: (artifact: ArtifactCell) => void;
}

interface ScopeFrameData extends Record<string, unknown> {
  scope: ScopeBand;
  width: number;
  height: number;
  result?: { status: string; checks: Array<{ passed: boolean }> };
  isSelected: boolean;
  onSelect: (scopeId: string) => void;
}

interface LoopEdgeData extends Record<string, unknown> {
  edgeSpec: EdgeSpec;
  direction: Direction;
  isLoop: boolean;
  isEditing: boolean;
  isSelected: boolean;
  onCycleLimit: (edgeId: string) => void;
  onDeleteEdge: (edgeId: string) => void;
}

interface QuickPickerState {
  mode: "downstream" | "canvas" | "loop_target";
  sourceNodeId: string;
  screenX: number;
  screenY: number;
  flowPos?: NodePosition;
}

interface ExtendDialogState {
  artifact: ArtifactCell;
  title: string;
  agent: string;
  effort: string;
  isolation: "readonly" | "worktree";
  prompt: string;
}

function StageNodeView({ data }: NodeProps<Node<StageNodeData>>) {
  const { node, direction, attempt, isSelected, isEditing, nowMs, onQuickAdd, onDelete } = data;
  const effectiveAgent = attempt?.agent ?? node.model_spec.agent;
  const bucket = agentBucket(effectiveAgent);
  const meta = attempt
    ? ATTEMPT_STATUS_MAP[attempt.status] ?? { label: attempt.status, dataStatus: "muted" }
    : { label: isEditing ? "编辑中" : "待调度", dataStatus: "muted" };

  const cardStateClass =
    meta.dataStatus === "running"
      ? "is-active"
      : meta.dataStatus === "error"
        ? "is-error"
        : meta.dataStatus === "waiting"
          ? "is-waiting"
          : "";

  const durationText = attempt ? formatDuration(attempt.duration_ms, attempt.started_at, nowMs) : "—";
  const inPos = direction === "LR" ? Position.Left : Position.Top;
  const outPos = direction === "LR" ? Position.Right : Position.Bottom;

  return (
    <div
      className={`node-card ${cardStateClass} ${isSelected ? "is-selected" : ""}`}
      data-agent={bucket}
      data-testid={`stage-node-${node.id}`}
    >
      <Handle type="target" position={inPos} id="in" />

      <div className="node-card-header">
        <span className="agent-dot" aria-hidden />
        <span className="node-card-title">{node.title}</span>
        {isEditing && (
          <button
            type="button"
            className="btn-icon nodrag nopan"
            style={{ width: 22, height: 22, minWidth: 22, minHeight: 22 }}
            aria-label={`删除节点 ${node.title}`}
            title="删除节点"
            onClick={(e) => {
              e.stopPropagation();
              onDelete(node.id);
            }}
          >
            <Trash2 size={12} aria-hidden />
          </button>
        )}
        <span className="status-badge" data-status={meta.dataStatus}>
          <StatusIcon dataStatus={meta.dataStatus} />
          <span>{meta.label}</span>
        </span>
      </div>

      <div className="node-card-type" style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
        <span>{NODE_KIND_ZH[node.kind] ?? node.kind}</span>
        <span className="tabular">{node.isolation === "worktree" ? "写沙盒" : "只读"}</span>
      </div>

      <div className="node-card-meta">
        <span className="agent-label">{effectiveAgent}</span>
        <span>{attempt?.model ?? node.model_spec.model ?? "默认"}</span>
        <span>{attempt?.effort ?? node.model_spec.effort}</span>
        <span style={{ marginLeft: "auto" }} className="tabular">
          {durationText}
        </span>
      </div>

      {attempt?.fallback_used && (
        <span className="status-badge" data-status="waiting">
          已降级：{attempt.fallback_from} → {attempt.agent}
        </span>
      )}

      {isEditing && (
        <button
          type="button"
          className="mindmap-add-btn nodrag nopan"
          aria-label={`从 ${node.title} 延伸下游或循环节点`}
          title="点击新增下游节点或循环连线"
          style={
            direction === "LR"
              ? { right: -30, top: "50%", marginTop: -12 }
              : { bottom: -30, left: "50%", marginLeft: -12 }
          }
          onClick={(e: ReactMouseEvent<HTMLButtonElement>) => {
            e.stopPropagation();
            const r = e.currentTarget.getBoundingClientRect();
            onQuickAdd(node.id, { x: r.right + 8, y: r.top });
          }}
        >
          <Plus size={14} aria-hidden />
        </button>
      )}

      <Handle type="source" position={outPos} id="out" />
    </div>
  );
}

function ArtifactNodeView({ data }: NodeProps<Node<ArtifactNodeData>>) {
  const { artifact, direction, isSelected, canExtend, onSelect, onExtend, onRollback } = data;
  const inPos = direction === "LR" ? Position.Top : Position.Left;
  const outPos = direction === "LR" ? Position.Bottom : Position.Right;

  return (
    <div
      className={`artifact-cell ${artifact.is_milestone ? "is-milestone" : ""}`}
      style={{
        width: 228,
        borderColor: isSelected ? "var(--accent)" : artifact.is_milestone ? "var(--status-waiting)" : undefined,
        cursor: "pointer",
      }}
      onClick={(e) => {
        e.stopPropagation();
        onSelect(artifact.id);
      }}
    >
      <Handle type="target" position={inPos} id="in" style={{ opacity: 0.45 }} />
      <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
        <GitCommitHorizontal size={13} aria-hidden />
        <span className="name" style={{ flex: 1 }}>
          {artifact.title}
        </span>
        {artifact.is_milestone && (
          <span className="status-badge" data-status="waiting">
            里程碑
          </span>
        )}
      </div>
      <div className="meta">
        <span>变更 {artifact.changed_files.length} 个文件</span>
        {artifact.commit_sha && <span> · {artifact.commit_sha.slice(0, 7)}</span>}
      </div>
      <div style={{ display: "flex", gap: 6, marginTop: 2 }}>
        <button
          type="button"
          className="btn-tint-amber nodrag nopan"
          style={{ minHeight: 24, padding: "0 8px", fontSize: "var(--fs-caption)" }}
          onClick={(e) => {
            e.stopPropagation();
            onRollback(artifact);
          }}
        >
          <RotateCcw size={11} aria-hidden />
          <span>回退至此</span>
        </button>
        {canExtend && (
          <button
            type="button"
            className="btn-tint-blue nodrag nopan"
            style={{ minHeight: 24, padding: "0 8px", fontSize: "var(--fs-caption)" }}
            onClick={(e) => {
              e.stopPropagation();
              onExtend(artifact);
            }}
          >
            <GitBranch size={11} aria-hidden />
            <span>+ 延伸</span>
          </button>
        )}
      </div>
      <Handle type="source" position={outPos} id="out" style={{ opacity: 0 }} />
    </div>
  );
}

function ScopeFrameView({ data }: NodeProps<Node<ScopeFrameData>>) {
  const { scope, width, height, result, isSelected, onSelect } = data;
  const passedCount = result ? result.checks.filter((c) => c.passed).length : 0;
  const totalCount = result ? result.checks.length : scope.acceptance_checks.length;
  const statusTag =
    result?.status === "passed"
      ? `✓ 验收 ${passedCount}/${totalCount}`
      : result?.status === "failed"
        ? `✕ 未过 ${passedCount}/${totalCount}`
        : scope.require_human_approval
          ? "门禁审批"
          : scope.router_enabled
            ? "JEV 路由域"
            : "监管域";
  const agentKey = scope.supervisor_agent ? agentBucket(scope.supervisor_agent) : scope.router_enabled ? "jev" : "system";

  return (
    <div
      className={`scope-frame ${isSelected ? "is-selected" : ""}`}
      data-agent={agentKey}
      style={{ width, height }}
      onClick={(e) => {
        e.stopPropagation();
        onSelect(scope.id);
      }}
    >
      <div className="scope-frame-header nodrag nopan">
        <ShieldCheck size={12} aria-hidden />
        <span>{scope.title}</span>
        <span style={{ color: "var(--text-secondary)", fontWeight: 500 }}>{statusTag}</span>
      </div>
    </div>
  );
}

function LoopableEdgeView({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  markerEnd,
  data,
}: EdgeProps<Edge<LoopEdgeData>>) {
  const isLoop = Boolean(data?.isLoop);
  const direction = data?.direction ?? "LR";

  let edgePath = "";
  let labelX = (sourceX + targetX) / 2;
  let labelY = (sourceY + targetY) / 2;

  if (isLoop) {
    const isSelf = Math.abs(sourceX - targetX) < 12 && Math.abs(sourceY - targetY) < 12;
    if (isSelf) {
      const rx = 54;
      const ry = 76;
      const c1x = sourceX + rx;
      const c1y = sourceY - ry;
      const c2x = targetX - rx;
      const c2y = targetY - ry;
      edgePath = `M ${sourceX} ${sourceY} C ${c1x} ${c1y}, ${c2x} ${c2y}, ${targetX} ${targetY}`;
      labelX = 0.125 * sourceX + 0.375 * c1x + 0.375 * c2x + 0.125 * targetX;
      labelY = 0.125 * sourceY + 0.375 * c1y + 0.375 * c2y + 0.125 * targetY;
    } else if (direction === "LR") {
      const lift = Math.min(130, Math.max(74, Math.abs(sourceX - targetX) * 0.18));
      const topY = Math.min(sourceY, targetY) - lift;
      const c1x = sourceX + 36;
      const c2x = targetX - 36;
      edgePath = `M ${sourceX} ${sourceY} C ${c1x} ${topY}, ${c2x} ${topY}, ${targetX} ${targetY}`;
      labelX = 0.125 * sourceX + 0.375 * c1x + 0.375 * c2x + 0.125 * targetX;
      labelY = 0.125 * sourceY + 0.375 * topY + 0.375 * topY + 0.125 * targetY;
    } else {
      const push = Math.min(440, Math.max(340, Math.abs(sourceY - targetY) * 0.55));
      const sideX = Math.max(sourceX, targetX) + push;
      const c1y = sourceY + 42;
      const c2y = targetY - 42;
      edgePath = `M ${sourceX} ${sourceY} C ${sideX} ${c1y}, ${sideX} ${c2y}, ${targetX} ${targetY}`;
      labelX = 0.125 * sourceX + 0.375 * sideX + 0.375 * sideX + 0.125 * targetX;
      labelY = 0.125 * sourceY + 0.375 * c1y + 0.375 * c2y + 0.125 * targetY;
    }
  } else {
    const [bezier, lx, ly] = getBezierPath({
      sourceX,
      sourceY,
      sourcePosition,
      targetX,
      targetY,
      targetPosition,
    });
    edgePath = bezier;
    labelX = lx;
    labelY = ly;
  }

  const limit = data?.edgeSpec ? parseLoopLimit(data.edgeSpec.condition, 2) : 2;
  const strokeColor = isLoop
    ? "var(--agent-agy)"
    : data?.isSelected
      ? "var(--accent)"
      : "var(--border-strong)";

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={markerEnd}
        style={{
          stroke: strokeColor,
          strokeWidth: data?.isSelected ? 2.6 : isLoop ? 2.1 : 1.75,
          strokeDasharray: isLoop ? "6 4" : undefined,
        }}
      />
      {(isLoop || data?.isEditing || data?.edgeSpec.condition) && (
        <EdgeLabelRenderer>
          <div
            className="nodrag nopan"
            style={{
              position: "absolute",
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
              pointerEvents: "all",
              display: "inline-flex",
              alignItems: "center",
              gap: 4,
            }}
          >
            {isLoop && (
              <button
                type="button"
                className="btn-tint-amber loop-edge-pill"
                style={{ minHeight: 22, padding: "0 9px", fontSize: 11 }}
                title={data?.isEditing ? "点击切换最大循环次数（1/2/3/5轮）" : "受控循环回边"}
                onClick={(e) => {
                  e.stopPropagation();
                  if (data?.isEditing) data.onCycleLimit(id);
                }}
              >
                <RefreshCw size={10} aria-hidden />
                <span>循环 ×{limit}</span>
              </button>
            )}
            {data?.isEditing && (isLoop || data.isSelected) && (
              <button
                type="button"
                className="btn-danger"
                aria-label="删除连线"
                title="删除连线"
                style={{ width: 22, height: 22, minWidth: 22, minHeight: 22, padding: 0 }}
                onClick={(e) => {
                  e.stopPropagation();
                  data.onDeleteEdge(id);
                }}
              >
                <X size={11} aria-hidden />
              </button>
            )}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}

const NODE_TYPES = {
  stageNode: StageNodeView,
  artifactNode: ArtifactNodeView,
  scopeFrame: ScopeFrameView,
};

const EDGE_TYPES = {
  loopable: LoopableEdgeView,
};

function TopologyCanvasInner() {
  const direction = useHubStore((s) => s.direction);
  const selectedRunId = useHubStore((s) => s.selectedRunId);
  const runsById = useHubStore((s) => s.runsById);
  const runDetailsById = useHubStore((s) => s.runDetailsById);
  const graphs = useHubStore((s) => s.graphs);
  const views = useHubStore((s) => s.views);
  const draftSpec = useHubStore((s) => s.draftSpec);
  const draftErrors = useHubStore((s) => s.draftValidationErrors);
  const selectedNodeId = useHubStore((s) => s.selectedNodeId);
  const selectedArtifactId = useHubStore((s) => s.selectedArtifactId);
  const selectedScopeId = useHubStore((s) => s.selectedScopeId);

  const selectNode = useHubStore((s) => s.selectNode);
  const selectArtifact = useHubStore((s) => s.selectArtifact);
  const selectScope = useHubStore((s) => s.selectScope);
  const setInspectorTab = useHubStore((s) => s.setInspectorTab);
  const setCommandPaletteOpen = useHubStore((s) => s.setCommandPaletteOpen);
  const createBlankTemplate = useHubStore((s) => s.createBlankTemplate);
  const closeTemplateEditor = useHubStore((s) => s.closeTemplateEditor);
  const updateDraftSpec = useHubStore((s) => s.updateDraftSpec);
  const validateDraftWorkflow = useHubStore((s) => s.validateDraftWorkflow);
  const saveDraftWorkflow = useHubStore((s) => s.saveDraftWorkflow);
  const saveViewPositions = useHubStore((s) => s.saveViewPositions);
  const extendRun = useHubStore((s) => s.extendRun);
  const rollbackArtifact = useHubStore((s) => s.rollbackArtifact);
  const cancelRun = useHubStore((s) => s.cancelRun);

  const reactFlow = useReactFlow();
  const viewport = useViewport();

  const [nowMs, setNowMs] = useState(() => Date.now());
  const [extendModal, setExtendModal] = useState<ExtendDialogState | null>(null);
  const [submittingExtend, setSubmittingExtend] = useState(false);
  const [validatedOk, setValidatedOk] = useState(false);
  const [showMinimap, setShowMinimap] = useState(false);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [picker, setPicker] = useState<QuickPickerState | null>(null);
  const [livePositions, setLivePositions] = useState<Record<string, NodePosition>>({});

  const lastFittedGraphKey = useRef<string | null>(null);

  const isEditing = draftSpec !== null;
  const run = !isEditing && selectedRunId ? runsById[selectedRunId] : undefined;
  const detail = !isEditing && selectedRunId ? runDetailsById[selectedRunId] : undefined;
  const spec = draftSpec ?? detail?.run.spec_snapshot ?? run?.spec_snapshot ?? graphs[0];

  const isRunActive = Boolean(run && ["queued", "deciding", "running"].includes(run.status));
  useEffect(() => {
    if (!isRunActive) return;
    const id = window.setInterval(() => setNowMs(Date.now()), 500);
    return () => window.clearInterval(id);
  }, [isRunActive]);

  const savedView = spec ? views[spec.id] : undefined;
  const savedPositions = savedView && savedView.direction === direction ? savedView.positions : undefined;
  const fallbackPositions = useMemo(() => {
    if (!spec) return {};
    return computeFallbackPositions(spec.nodes, spec.edges, direction);
  }, [spec, direction]);

  const latestAttemptByNode = useMemo(() => {
    const map = new Map<string, NodeAttempt>();
    for (const att of detail?.attempts ?? []) {
      const prev = map.get(att.node_id);
      if (!prev || att.attempt_no >= prev.attempt_no) map.set(att.node_id, att);
    }
    return map;
  }, [detail]);

  const artifactsByNode = useMemo(() => {
    const map = new Map<string, ArtifactCell[]>();
    for (const art of detail?.artifacts ?? []) {
      const list = map.get(art.node_id) ?? [];
      list.push(art);
      map.set(art.node_id, list);
    }
    return map;
  }, [detail]);

  // Fit graph nicely inside the unobstructed central window between floating panels
  const fitGraphToVisibleArea = useCallback(
    (positionsOverride?: Record<string, NodePosition>, duration = 220) => {
      if (!spec || spec.nodes.length === 0) return;
      const posMap = positionsOverride ?? livePositions;
      const xs: number[] = [];
      const ys: number[] = [];
      const x2s: number[] = [];
      const y2s: number[] = [];

      for (const n of spec.nodes) {
        const p = posMap[n.id] ?? fallbackPositions[n.id];
        if (!p) continue;
        xs.push(p.x - 24);
        ys.push(p.y - 46);
        x2s.push(p.x + STAGE_NODE_W + 24);
        y2s.push(p.y + STAGE_NODE_H + 30);
      }
      if (!isEditing) {
        for (const n of spec.nodes) {
          const arts = artifactsByNode.get(n.id) ?? [];
          const p = posMap[n.id] ?? fallbackPositions[n.id];
          if (!p) continue;
          arts.forEach((_, idx) => {
            if (direction === "LR") {
              y2s.push(p.y + STAGE_NODE_H + 36 + (idx + 1) * 108);
            } else {
              x2s.push(p.x + STAGE_NODE_W + 40 + (idx + 1) * 244);
            }
          });
        }
      }
      if (xs.length === 0) return;

      const minX = Math.min(...xs);
      const minY = Math.min(...ys);
      const maxX = Math.max(...x2s);
      const maxY = Math.max(...y2s);
      const graphW = Math.max(200, maxX - minX);
      const graphH = Math.max(140, maxY - minY);

      const sidebarR = document.querySelector(".sidebar")?.getBoundingClientRect().right ?? 12;
      const inspectorL = document.querySelector(".inspector")?.getBoundingClientRect().left ?? window.innerWidth - 12;
      const stripB = document.querySelector(".canvas-top-strip")?.getBoundingClientRect().bottom ?? 66;
      const pillT = document.querySelector(".canvas-viewport-pill")?.getBoundingClientRect().top ?? window.innerHeight - 60;

      const pad = 26;
      const boxLeft = sidebarR + pad;
      const boxRight = inspectorL - pad;
      const boxTop = stripB + pad;
      const boxBottom = pillT - pad;
      const availW = Math.max(240, boxRight - boxLeft);
      const availH = Math.max(180, boxBottom - boxTop);

      const zoom = Math.min(1.0, Math.max(0.22, Math.min(availW / graphW, availH / graphH)));
      const cx = (minX + maxX) / 2;
      const cy = (minY + maxY) / 2;
      const targetCx = (boxLeft + boxRight) / 2;
      const targetCy = (boxTop + boxBottom) / 2;

      void reactFlow.setViewport(
        { x: targetCx - cx * zoom, y: targetCy - cy * zoom, zoom },
        { duration },
      );
    },
    [spec, livePositions, fallbackPositions, isEditing, artifactsByNode, direction, reactFlow],
  );

  // Synchronize node positions cleanly from GraphView (only if same direction) or ELK auto-layout
  useEffect(() => {
    if (!spec) return;
    const merged: Record<string, NodePosition> = {};
    let missingCount = 0;
    for (const n of spec.nodes) {
      if (savedPositions?.[n.id]) merged[n.id] = savedPositions[n.id];
      else {
        merged[n.id] = fallbackPositions[n.id] ?? { x: 0, y: 0 };
        missingCount += 1;
      }
    }
    setLivePositions(merged);

    let cancelled = false;
    if (missingCount > 0 || !savedPositions || Object.keys(savedPositions).length === 0) {
      void computeElkLayout(spec.nodes, spec.edges, direction).then((computed) => {
        if (!cancelled) {
          const updated: Record<string, NodePosition> = {};
          for (const n of spec.nodes) {
            updated[n.id] = savedPositions?.[n.id] ?? computed[n.id] ?? merged[n.id];
          }
          setLivePositions(updated);
          window.setTimeout(() => fitGraphToVisibleArea(updated, 200), 40);
        }
      });
    } else {
      window.setTimeout(() => fitGraphToVisibleArea(merged, 200), 40);
    }
    return () => {
      cancelled = true;
    };
  }, [spec?.id, spec?.nodes.length, direction, savedPositions, fallbackPositions]);

  // Fit viewport nicely once per loaded graph or direction change
  const graphViewKey = spec ? `${spec.id}:${direction}:${isEditing ? "edit" : run?.id ?? "view"}` : null;
  useEffect(() => {
    if (!graphViewKey) return;
    if (lastFittedGraphKey.current !== graphViewKey) {
      lastFittedGraphKey.current = graphViewKey;
      const t = window.setTimeout(() => fitGraphToVisibleArea(undefined, 220), 90);
      return () => window.clearTimeout(t);
    }
  }, [graphViewKey, fitGraphToVisibleArea]);

  const deleteDraftNode = useCallback(
    (nodeId: string) => {
      updateDraftSpec((s) => {
        s.nodes = s.nodes.filter((n) => n.id !== nodeId);
        s.edges = s.edges.filter((e) => e.source_node !== nodeId && e.target_node !== nodeId);
        s.scopes = s.scopes
          .map((sc) => ({
            ...sc,
            node_ids: sc.node_ids.filter((id) => id !== nodeId),
            from_id: sc.from_id === nodeId ? (s.nodes[0]?.id ?? "") : sc.from_id,
            to_id: sc.to_id === nodeId ? (s.nodes[s.nodes.length - 1]?.id ?? "") : sc.to_id,
          }))
          .filter((sc) => sc.from_id && sc.to_id);
        return s;
      });
      if (selectedNodeId === nodeId) selectNode(null);
      setValidatedOk(false);
    },
    [selectedNodeId, selectNode, updateDraftSpec],
  );

  const deleteDraftEdge = useCallback(
    (edgeId: string) => {
      updateDraftSpec((s) => {
        s.edges = s.edges.filter((e) => e.id !== edgeId);
        return s;
      });
      if (selectedEdgeId === edgeId) setSelectedEdgeId(null);
      setValidatedOk(false);
    },
    [selectedEdgeId, updateDraftSpec],
  );

  const cycleEdgeLoopLimit = useCallback(
    (edgeId: string) => {
      const steps = [1, 2, 3, 5];
      updateDraftSpec((s) => {
        const target = s.edges.find((e) => e.id === edgeId);
        if (target) {
          const cur = parseLoopLimit(target.condition, 2);
          const next = steps[(steps.indexOf(cur) + 1) % steps.length] ?? 2;
          target.condition = `loop_back:${next}`;
        }
        return s;
      });
      setValidatedOk(false);
    },
    [updateDraftSpec],
  );

  const addConnectedNode = useCallback(
    (kind: NodeKind, sourceNodeId: string | null, explicitPos?: NodePosition) => {
      if (!draftSpec) return;
      const newNode = createNewNode(kind, draftSpec.nodes.length + 1);
      const srcPos = sourceNodeId ? livePositions[sourceNodeId] : undefined;
      const nextPos: NodePosition = explicitPos
        ? { x: Math.round(explicitPos.x), y: Math.round(explicitPos.y) }
        : srcPos
          ? direction === "LR"
            ? { x: srcPos.x + 300, y: srcPos.y }
            : { x: srcPos.x, y: srcPos.y + 185 }
          : { x: 160 + draftSpec.nodes.length * 40, y: 160 };

      setLivePositions((prev) => ({ ...prev, [newNode.id]: nextPos }));
      updateDraftSpec((s) => {
        s.nodes.push(newNode);
        if (sourceNodeId) {
          s.edges.push({
            id: `e-${Date.now().toString(36)}`,
            source_node: sourceNodeId,
            source_port: "out",
            target_node: newNode.id,
            target_port: "in",
          });
        }
        return s;
      });
      selectNode(newNode.id);
      setInspectorTab("prompt");
      setValidatedOk(false);
      setPicker(null);
    },
    [direction, draftSpec, livePositions, selectNode, setInspectorTab, updateDraftSpec],
  );

  const connectLoopEdge = useCallback(
    (sourceNodeId: string, targetNodeId: string) => {
      updateDraftSpec((s) => {
        const duplicate = s.edges.some(
          (e) => e.source_node === sourceNodeId && e.target_node === targetNodeId,
        );
        if (!duplicate) {
          const createsCycle = wouldEdgeCreateCycle(s.nodes, s.edges, sourceNodeId, targetNodeId);
          s.edges.push({
            id: `e-${Date.now().toString(36)}`,
            source_node: sourceNodeId,
            source_port: "out",
            target_node: targetNodeId,
            target_port: "in",
            condition: createsCycle ? "loop_back:2" : null,
          });
        }
        return s;
      });
      setValidatedOk(false);
      setPicker(null);
    },
    [updateDraftSpec],
  );

  const handleOpenQuickAdd = useCallback((sourceNodeId: string, anchorScreen: { x: number; y: number }) => {
    setPicker({ mode: "downstream", sourceNodeId, screenX: anchorScreen.x, screenY: anchorScreen.y });
  }, []);

  const openExtendFromArtifact = useCallback((art: ArtifactCell) => {
    setExtendModal({
      artifact: art,
      title: "补充验证与修复",
      agent: "claude",
      effort: "high",
      isolation: "worktree",
      prompt: `请基于产物「${art.title}」继续深入排查并完成后续实现。`,
    });
  }, []);

  const triggerRollback = useCallback(
    (art: ArtifactCell) => {
      void rollbackArtifact(art.id);
    },
    [rollbackArtifact],
  );

  // Build React Flow nodes & edges
  const { flowNodes, flowEdges } = useMemo(() => {
    if (!spec) return { flowNodes: [] as Node[], flowEdges: [] as Edge[] };

    const stageNodes: Array<Node<StageNodeData>> = spec.nodes.map((n, idx) => {
      const pos = livePositions[n.id] ?? fallbackPositions[n.id] ?? { x: idx * 300, y: 120 };
      const att = latestAttemptByNode.get(n.id);
      const arts = artifactsByNode.get(n.id) ?? [];
      return {
        id: n.id,
        type: "stageNode",
        position: pos,
        draggable: true,
        selectable: true,
        selected: selectedNodeId === n.id,
        zIndex: 10,
        data: {
          node: n,
          direction,
          attempt: att,
          isSelected: selectedNodeId === n.id,
          isEditing,
          nowMs,
          hasArtifacts: arts.length > 0,
          onQuickAdd: handleOpenQuickAdd,
          onDelete: deleteDraftNode,
        },
      };
    });

    // Dynamic ScopeBand bounding boxes computed directly from constituent node positions
    const scopeNodes: Array<Node<ScopeFrameData>> = [];
    for (const sc of spec.scopes) {
      const memberIds = sc.node_ids.length ? sc.node_ids : [sc.from_id, sc.to_id];
      const rects = memberIds
        .map((mid) => {
          const p = livePositions[mid] ?? fallbackPositions[mid];
          return p ? { x: p.x, y: p.y } : null;
        })
        .filter((x): x is NodePosition => x !== null);
      if (rects.length === 0) continue;
      const minX = Math.min(...rects.map((r) => r.x)) - 20;
      const minY = Math.min(...rects.map((r) => r.y)) - 42;
      const maxX = Math.max(...rects.map((r) => r.x + STAGE_NODE_W)) + 20;
      const maxY = Math.max(...rects.map((r) => r.y + STAGE_NODE_H)) + 22;
      scopeNodes.push({
        id: `scope-${sc.id}`,
        type: "scopeFrame",
        position: { x: minX, y: minY },
        draggable: false,
        selectable: false,
        connectable: false,
        zIndex: 0,
        data: {
          scope: sc,
          width: Math.max(260, maxX - minX),
          height: Math.max(156, maxY - minY),
          result: detail?.scope_results?.[sc.id],
          isSelected: selectedScopeId === sc.id,
          onSelect: (sid) => {
            selectScope(sid);
            setInspectorTab("decision");
          },
        },
      });
    }

    // Artifact cells attached cleanly beside/below source stage node during Run inspection
    const artifactNodes: Array<Node<ArtifactNodeData>> = [];
    const artifactEdges: Array<Edge<LoopEdgeData>> = [];
    if (!isEditing) {
      for (const n of spec.nodes) {
        const arts = artifactsByNode.get(n.id) ?? [];
        const basePos = livePositions[n.id] ?? fallbackPositions[n.id] ?? { x: 0, y: 0 };
        arts.forEach((art, aIdx) => {
          const artNodeId = `art-${art.id}`;
          const pos =
            direction === "LR"
              ? { x: basePos.x, y: basePos.y + STAGE_NODE_H + 36 + aIdx * 108 }
              : { x: basePos.x + STAGE_NODE_W + 40 + aIdx * 244, y: basePos.y };
          artifactNodes.push({
            id: artNodeId,
            type: "artifactNode",
            position: pos,
            draggable: false,
            selectable: true,
            zIndex: 8,
            data: {
              artifact: art,
              direction,
              isSelected: selectedArtifactId === art.id,
              canExtend: Boolean(run && ["succeeded", "applied", "waiting_gate"].includes(run.status)),
              onSelect: (id) => selectArtifact(id),
              onExtend: openExtendFromArtifact,
              onRollback: triggerRollback,
            },
          });
          artifactEdges.push({
            id: `edge-${artNodeId}`,
            source: n.id,
            sourceHandle: "out",
            target: artNodeId,
            targetHandle: "in",
            type: "smoothstep",
            animated: false,
            style: { stroke: "var(--border-strong)", strokeDasharray: "4 4", strokeWidth: 1.2 },
          });
        });
      }
    }

    const stageEdges: Array<Edge<LoopEdgeData>> = spec.edges.map((e) => {
      const sPos = livePositions[e.source_node] ?? fallbackPositions[e.source_node];
      const tPos = livePositions[e.target_node] ?? fallbackPositions[e.target_node];
      const backwardByCoord =
        sPos && tPos
          ? direction === "LR"
            ? tPos.x <= sPos.x
            : tPos.y <= sPos.y
          : false;
      const isLoop = isLoopEdgeSpec(e) || backwardByCoord;

      return {
        id: e.id,
        source: e.source_node,
        sourceHandle: "out",
        target: e.target_node,
        targetHandle: "in",
        type: "loopable",
        animated: isLoop,
        selected: selectedEdgeId === e.id,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: isLoop ? "#8e44ad" : "#8e9299",
          width: 16,
          height: 16,
        },
        data: {
          edgeSpec: e,
          direction,
          isLoop,
          isEditing,
          isSelected: selectedEdgeId === e.id,
          onCycleLimit: cycleEdgeLoopLimit,
          onDeleteEdge: deleteDraftEdge,
        },
      };
    });

    return {
      flowNodes: [...scopeNodes, ...stageNodes, ...artifactNodes],
      flowEdges: [...stageEdges, ...artifactEdges],
    };
  }, [
    spec,
    livePositions,
    fallbackPositions,
    latestAttemptByNode,
    artifactsByNode,
    selectedNodeId,
    direction,
    isEditing,
    nowMs,
    handleOpenQuickAdd,
    deleteDraftNode,
    detail?.scope_results,
    selectedScopeId,
    selectScope,
    setInspectorTab,
    selectedArtifactId,
    run,
    selectArtifact,
    openExtendFromArtifact,
    triggerRollback,
    selectedEdgeId,
    cycleEdgeLoopLimit,
    deleteDraftEdge,
  ]);

  const handleNodesChange: OnNodesChange = useCallback((changes) => {
    const updates: Record<string, NodePosition> = {};
    let hasMove = false;
    for (const ch of changes) {
      if (ch.type === "position" && ch.position && !ch.id.startsWith("scope-") && !ch.id.startsWith("art-")) {
        updates[ch.id] = { x: Math.round(ch.position.x), y: Math.round(ch.position.y) };
        hasMove = true;
      }
    }
    if (hasMove) {
      setLivePositions((prev) => ({ ...prev, ...updates }));
    }
  }, []);

  const handleNodeDragStop: OnNodeDrag = useCallback(
    (_event, node) => {
      if (!spec || node.id.startsWith("scope-") || node.id.startsWith("art-")) return;
      const pos = { x: Math.round(node.position.x), y: Math.round(node.position.y) };
      const next = { ...livePositions, [node.id]: pos };
      setLivePositions(next);
      void saveViewPositions(spec.id, next, direction);
    },
    [spec, livePositions, saveViewPositions, direction],
  );

  const handleConnect = useCallback(
    (conn: Connection) => {
      if (!isEditing || !conn.source || !conn.target) return;
      connectLoopEdge(conn.source, conn.target);
    },
    [isEditing, connectLoopEdge],
  );

  const handleConnectEnd: OnConnectEnd = useCallback(
    (event, connState: FinalConnectionState) => {
      if (!isEditing || connState.isValid || !connState.fromNode) return;
      const ev = "changedTouches" in event ? event.changedTouches[0] : event;
      const flowPos = reactFlow.screenToFlowPosition({ x: ev.clientX, y: ev.clientY });
      setPicker({
        mode: "canvas",
        sourceNodeId: connState.fromNode.id,
        screenX: ev.clientX,
        screenY: ev.clientY,
        flowPos,
      });
    },
    [isEditing, reactFlow],
  );

  const handleAutoLayout = useCallback(async () => {
    if (!spec) return;
    const computed = await computeElkLayout(spec.nodes, spec.edges, direction);
    setLivePositions(computed);
    await saveViewPositions(spec.id, computed, direction);
    window.setTimeout(() => fitGraphToVisibleArea(computed, 240), 35);
  }, [spec, direction, saveViewPositions, fitGraphToVisibleArea]);

  // Keyboard ergonomics: Delete selected node/edge in edit mode; ⌘0 fit, ⌘= zoom in, ⌘- zoom out
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;

      if ((e.metaKey || e.ctrlKey) && e.key === "0") {
        e.preventDefault();
        fitGraphToVisibleArea(undefined, 220);
      } else if ((e.metaKey || e.ctrlKey) && (e.key === "=" || e.key === "+")) {
        e.preventDefault();
        void reactFlow.zoomIn({ duration: 150 });
      } else if ((e.metaKey || e.ctrlKey) && e.key === "-") {
        e.preventDefault();
        void reactFlow.zoomOut({ duration: 150 });
      } else if ((e.key === "Delete" || e.key === "Backspace") && isEditing) {
        if (selectedEdgeId) {
          e.preventDefault();
          deleteDraftEdge(selectedEdgeId);
        } else if (selectedNodeId && draftSpec && draftSpec.nodes.length > 1) {
          e.preventDefault();
          deleteDraftNode(selectedNodeId);
        }
      } else if (e.key === "Escape") {
        setPicker(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [reactFlow, isEditing, selectedEdgeId, selectedNodeId, draftSpec, deleteDraftEdge, deleteDraftNode]);

  if (!spec) {
    return (
      <div className="canvas">
        <div className="empty-state" style={{ height: "100%" }}>
          <Sparkles size={24} aria-hidden />
          <div className="empty-state-title">开始一次协同或制作模板</div>
          <p style={{ margin: 0, maxWidth: 380 }}>
            按 <kbd>⌘K</kbd> 打开快速派发，或点击「制作模板」可视化编排节点、循环连线与验收区间。
          </p>
          <div style={{ display: "flex", gap: "var(--sp-2)", marginTop: "var(--sp-2)" }}>
            <button type="button" className="btn-primary" onClick={() => setCommandPaletteOpen(true)}>
              ⌘K 快速派发
            </button>
            <button type="button" className="btn-tint-blue" onClick={() => createBlankTemplate()}>
              + 制作模板
            </button>
          </div>
        </div>
      </div>
    );
  }

  const lastArtifact = detail?.artifacts.length ? detail.artifacts[detail.artifacts.length - 1] : null;
  const zoomPct = Math.round(viewport.zoom * 100);

  function addScopeToDraft() {
    if (!draftSpec || draftSpec.nodes.length === 0) return;
    const first = draftSpec.nodes[0].id;
    const last = draftSpec.nodes[draftSpec.nodes.length - 1].id;
    const sid = `scope-${Date.now().toString(36)}`;
    updateDraftSpec((s) => {
      s.scopes.push({
        id: sid,
        title: `治理区间 #${s.scopes.length + 1}`,
        kind: "supervised_delivery",
        from_id: first,
        to_id: last,
        node_ids: s.nodes.map((n) => n.id),
        router_enabled: true,
        router_engine: "jev",
        delegate_threshold: 0.45,
        max_isolation: "worktree",
        supervisor_agent: "codex_review",
        supervisor_trigger: "on_exit",
        max_rejections: 2,
        acceptance_checks: [],
        require_human_approval: false,
      });
      return s;
    });
    selectScope(sid);
    setInspectorTab("decision");
    setValidatedOk(false);
  }

  async function saveAndRunDraft() {
    const ok = await validateDraftWorkflow();
    setValidatedOk(ok);
    if (!ok) return;
    const saved = await saveDraftWorkflow();
    if (saved) {
      openDispatch({ mode: "template", graphId: saved.id });
    }
  }

  async function submitExtend() {
    if (!extendModal || !selectedRunId) return;
    setSubmittingExtend(true);
    await extendRun(selectedRunId, {
      from_artifact_id: extendModal.artifact.id,
      title: extendModal.title.trim() || "延伸阶段",
      agent: extendModal.agent,
      effort: extendModal.effort,
      isolation: extendModal.isolation,
      prompt: extendModal.prompt.trim() || "请基于上一阶段产物继续推进并输出验证结论。",
    });
    setSubmittingExtend(false);
    setExtendModal(null);
  }

  return (
    <div className="canvas" aria-label="协同拓扑画布">
      {/* Slim Top-Center Floating Strip (never crushes canvas) */}
      {isEditing && draftSpec ? (
        <div className="canvas-top-strip" role="region" aria-label="模板编辑工具条">
          <span className="status-badge" data-status="running">
            模板编辑
          </span>
          <input
            aria-label="模板名称"
            value={draftSpec.name}
            style={{ width: 170, fontWeight: 600 }}
            onChange={(e) => {
              const val = e.target.value;
              updateDraftSpec((s) => ({ ...s, name: val }));
              setValidatedOk(false);
            }}
          />
          <button
            type="button"
            className="btn-tint-blue"
            onClick={(e) => {
              const r = e.currentTarget.getBoundingClientRect();
              const tail = draftSpec.nodes[draftSpec.nodes.length - 1]?.id ?? null;
              if (tail) {
                setPicker({ mode: "downstream", sourceNodeId: tail, screenX: r.left, screenY: r.bottom + 8 });
              }
            }}
          >
            <Plus size={13} aria-hidden />
            <span>添加节点</span>
          </button>
          <button type="button" onClick={addScopeToDraft}>
            <ShieldCheck size={13} aria-hidden />
            <span>+ 区间</span>
          </button>
          <div style={{ flex: 1 }} />
          {draftErrors.length > 0 && (
            <span className="status-badge" data-status="error" title={draftErrors.join("；")}>
              {draftErrors.length} 项错误
            </span>
          )}
          <button
            type="button"
            className={validatedOk && draftErrors.length === 0 ? "btn-tint-green" : undefined}
            onClick={async () => setValidatedOk(await validateDraftWorkflow())}
          >
            <Check size={13} aria-hidden />
            <span>{validatedOk && draftErrors.length === 0 ? "校验通过" : "校验"}</span>
          </button>
          <button type="button" className="btn-primary" onClick={() => void saveAndRunDraft()}>
            <Play size={13} aria-hidden />
            <span>保存并运行</span>
          </button>
          <button
            type="button"
            className="btn-icon"
            aria-label="退出编辑"
            title="退出模板编辑"
            onClick={() => closeTemplateEditor()}
          >
            <X size={14} aria-hidden />
          </button>
        </div>
      ) : (
        <div className="canvas-top-strip" role="region" aria-label="当前工作流摘要">
          <strong style={{ fontSize: "var(--fs-body)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            {run ? run.title : spec.name}
          </strong>
          {run && (
            <span className="status-badge has-dot" data-status={run.status === "succeeded" ? "success" : run.status === "failed" ? "error" : run.status === "waiting_gate" ? "waiting" : "running"}>
              {run.status === "succeeded" ? "已完成" : run.status === "failed" ? "失败" : run.status === "waiting_gate" ? "待审批" : run.status}
            </span>
          )}
          <span className="caption tabular" style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            {spec.nodes.length} 个节点 · {spec.edges.length} 条连线 · 滚轮缩放 · 拖拽节点重排
          </span>
          {run && isRunActive && (
            <button type="button" className="btn-danger" onClick={() => void cancelRun(run.id)}>
              取消运行
            </button>
          )}
          {lastArtifact && run && ["succeeded", "applied", "waiting_gate"].includes(run.status) && (
            <button type="button" className="btn-primary" onClick={() => openExtendFromArtifact(lastArtifact)}>
              <GitBranch size={13} aria-hidden />
              <span>+ 从产物延伸</span>
            </button>
          )}
        </div>
      )}

      {/* Interactive Infinite React Flow Canvas */}
      <ReactFlow
        nodes={flowNodes}
        edges={flowEdges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        connectionMode={ConnectionMode.Loose}
        snapToGrid
        snapGrid={[8, 8]}
        minZoom={0.25}
        maxZoom={2}
        nodesDraggable
        nodesConnectable={isEditing}
        elementsSelectable
        panOnDrag
        zoomOnScroll
        zoomOnPinch
        onNodesChange={handleNodesChange}
        onNodeDragStop={handleNodeDragStop}
        onConnect={handleConnect}
        onConnectEnd={handleConnectEnd}
        onNodeClick={(_e, node) => {
          setPicker(null);
          setSelectedEdgeId(null);
          if (node.id.startsWith("scope-")) {
            selectScope(node.id.slice(6));
            setInspectorTab("decision");
          } else if (node.id.startsWith("art-")) {
            selectArtifact(node.id.slice(4));
          } else {
            selectNode(node.id);
          }
        }}
        onEdgeClick={(_e, edge) => {
          setPicker(null);
          setSelectedEdgeId(edge.id);
        }}
        onPaneClick={() => {
          setPicker(null);
          setSelectedEdgeId(null);
        }}
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={22} size={1.4} color="var(--border-strong)" />
        {showMinimap && (
          <div className="canvas-minimap-wrap">
            <MiniMap
              style={{ position: "relative", margin: 0, width: 176, height: 112 }}
              pannable
              zoomable
              nodeColor="var(--accent)"
              maskColor="rgba(120, 128, 140, 0.14)"
            />
          </div>
        )}
      </ReactFlow>

      {/* Bottom-center Floating Liquid Glass Viewport Bar */}
      <div className="canvas-viewport-pill" role="toolbar" aria-label="画布视图控制">
        <button
          type="button"
          className="btn-icon"
          aria-label="缩小画布"
          title="缩小 (⌘-)"
          onClick={() => void reactFlow.zoomOut({ duration: 150 })}
        >
          <Minus size={14} aria-hidden />
        </button>
        <button
          type="button"
          className="btn-plain tabular"
          style={{ minHeight: 26, padding: "0 8px", fontSize: "var(--fs-footnote)" }}
          title="重置 100%"
          onClick={() => void reactFlow.zoomTo(1, { duration: 160 })}
        >
          {zoomPct}%
        </button>
        <button
          type="button"
          className="btn-icon"
          aria-label="放大画布"
          title="放大 (⌘+)"
          onClick={() => void reactFlow.zoomIn({ duration: 150 })}
        >
          <Plus size={14} aria-hidden />
        </button>
        <button
          type="button"
          className="btn-plain"
          style={{ minHeight: 26, padding: "0 10px", fontSize: "var(--fs-footnote)" }}
          title="适应全图 (⌘0)"
          onClick={() => fitGraphToVisibleArea(undefined, 220)}
        >
          <Maximize2 size={13} aria-hidden />
          <span>适应画布</span>
        </button>
        <button
          type="button"
          className="btn-tint-blue"
          style={{ minHeight: 26, padding: "0 10px", fontSize: "var(--fs-footnote)" }}
          title="使用 ELK 引擎自动重新排版（支持分支与循环）"
          onClick={() => void handleAutoLayout()}
        >
          <LayoutGrid size={13} aria-hidden />
          <span>自动排版</span>
        </button>
        <button
          type="button"
          className={showMinimap ? "btn-tint-blue" : "btn-icon"}
          aria-label="切换小地图"
          aria-pressed={showMinimap}
          title="切换小地图"
          onClick={() => setShowMinimap((v) => !v)}
        >
          <MapIcon size={14} aria-hidden />
        </button>
      </div>

      {/* MindMap Quick-Add & Loop Connection Popover */}
      {picker && isEditing && (
        <div
          className="mindmap-picker"
          style={{
            position: "fixed",
            left: Math.min(window.innerWidth - 220, Math.max(16, picker.screenX)),
            top: Math.min(window.innerHeight - 340, Math.max(72, picker.screenY)),
            zIndex: 80,
          }}
        >
          {picker.mode === "loop_target" ? (
            <>
              <div className="caption" style={{ padding: "4px 8px", fontWeight: 600 }}>
                选择连线/循环目标节点：
              </div>
              {spec.nodes.map((candidate) => (
                <button
                  key={candidate.id}
                  type="button"
                  onClick={() => connectLoopEdge(picker.sourceNodeId, candidate.id)}
                >
                  <RefreshCw size={12} aria-hidden />
                  <span>{candidate.title}</span>
                </button>
              ))}
            </>
          ) : (
            <>
              <div className="caption" style={{ padding: "4px 8px", fontWeight: 600 }}>
                新增下游节点：
              </div>
              {ALL_KINDS.map((k) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => addConnectedNode(k, picker.sourceNodeId, picker.flowPos)}
                >
                  <Plus size={12} aria-hidden />
                  <span>{NODE_KIND_ZH[k]}</span>
                </button>
              ))}
              <div style={{ height: 1, background: "var(--border-hairline)", margin: "4px 4px" }} />
              <button
                type="button"
                style={{ color: "var(--agent-agy-text)" }}
                onClick={() => setPicker({ ...picker, mode: "loop_target" })}
              >
                <RefreshCw size={12} aria-hidden />
                <span>连接到已有节点（循环/汇聚）…</span>
              </button>
            </>
          )}
        </div>
      )}

      {/* Extend Modal */}
      {extendModal && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="延伸新协同阶段"
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(0,0,0,0.28)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            zIndex: 120,
          }}
          onClick={() => setExtendModal(null)}
        >
          <div
            className="glass-floating"
            style={{ width: "min(480px, 92vw)", padding: "var(--sp-5)", display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}
            onClick={(e) => e.stopPropagation()}
          >
            <h2 style={{ margin: 0, fontSize: "var(--fs-title3)" }}>基于「{extendModal.artifact.title}」延伸新阶段</h2>
            <label>
              <span className="inspector-label">阶段标题</span>
              <input
                value={extendModal.title}
                onChange={(e) => setExtendModal({ ...extendModal, title: e.target.value })}
              />
            </label>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: "var(--sp-2)" }}>
              <label>
                <span className="inspector-label">Agent</span>
                <select
                  value={extendModal.agent}
                  onChange={(e) => setExtendModal({ ...extendModal, agent: e.target.value })}
                >
                  <option value="claude">claude</option>
                  <option value="codex">codex</option>
                  <option value="codex_review">codex_review</option>
                  <option value="agy">agy</option>
                </select>
              </label>
              <label>
                <span className="inspector-label">思考深度</span>
                <select
                  value={extendModal.effort}
                  onChange={(e) => setExtendModal({ ...extendModal, effort: e.target.value })}
                >
                  <option value="low">low</option>
                  <option value="medium">medium</option>
                  <option value="high">high</option>
                  <option value="xhigh">xhigh</option>
                </select>
              </label>
              <label>
                <span className="inspector-label">沙盒隔离</span>
                <select
                  value={extendModal.isolation}
                  onChange={(e) =>
                    setExtendModal({ ...extendModal, isolation: e.target.value as "readonly" | "worktree" })
                  }
                >
                  <option value="readonly">只读</option>
                  <option value="worktree">worktree 写入</option>
                </select>
              </label>
            </div>
            <label>
              <span className="inspector-label">任务提示词</span>
              <textarea
                value={extendModal.prompt}
                onChange={(e) => setExtendModal({ ...extendModal, prompt: e.target.value })}
              />
            </label>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: "var(--sp-2)" }}>
              <button type="button" onClick={() => setExtendModal(null)}>
                取消
              </button>
              <button
                type="button"
                className="btn-primary"
                disabled={submittingExtend}
                onClick={() => void submitExtend()}
              >
                {submittingExtend ? "派发中…" : "追加并执行"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default function TopologyCanvas() {
  return (
    <ReactFlowProvider>
      <TopologyCanvasInner />
    </ReactFlowProvider>
  );
}
