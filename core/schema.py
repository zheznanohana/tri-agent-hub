"""Standardized layered contracts for NodeDefinition, GraphSpec, GraphView, ScopeBand, ArtifactCell, and Run."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

PortType = Literal["value", "artifact_ref", "event_stream"]
NodeKind = Literal[
    "memory_read",
    "jev_route",
    "planner",
    "agent_exec",
    "code_review",
    "human_gate",
    "memory_write",
]
AgentName = Literal["claude", "codex", "codex_review", "agy", "tokenplan", "jev", "system"]
EffortLevel = Literal["low", "medium", "high", "xhigh", "max"]
IsolationMode = Literal["readonly", "worktree"]

AttemptStatus = Literal[
    "pending",
    "ready",
    "running",
    "succeeded",
    "failed",
    "timed_out",
    "cancelling",
    "cancelled",
    "interrupted",
    "skipped",
    "blocked",
    "waiting_gate",
]

RunStatus = Literal[
    "queued",
    "deciding",
    "running",
    "waiting_gate",
    "succeeded",
    "applied",
    "rolled_back",
    "failed",
    "cancelled",
    "interrupted",
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PortSpec(BaseModel):
    name: str
    direction: Literal["in", "out"]
    port_type: PortType = "value"
    required: bool = True
    label_zh: str = ""


class NodeDefinition(BaseModel):
    kind: NodeKind
    definition_version: str = "1.0.0"
    title_zh: str
    description_zh: str
    executor_id: str
    supports_write: bool = False
    inputs: list[PortSpec] = Field(default_factory=list)
    outputs: list[PortSpec] = Field(default_factory=list)
    default_timeout_sec: int = 180
    default_effort: EffortLevel = "high"


NODE_DEFINITIONS: dict[NodeKind, NodeDefinition] = {
    "memory_read": NodeDefinition(
        kind="memory_read",
        title_zh="共享记忆检索",
        description_zh="从 basic-memory 与本地仓库检索相关背景、约束和历史决策。",
        executor_id="builtin.memory_read",
        supports_write=False,
        inputs=[PortSpec(name="query", direction="in", port_type="value", required=False, label_zh="检索词")],
        outputs=[PortSpec(name="context", direction="out", port_type="value", label_zh="记忆上下文")],
        default_timeout_sec=30,
        default_effort="medium",
    ),
    "jev_route": NodeDefinition(
        kind="jev_route",
        title_zh="JEV 智能路由",
        description_zh="调用 TypeSafe JEV System-One（额度不足自动降级 TokenPlan/本地规则）评估分派目标与隔离模式。",
        executor_id="builtin.jev_route",
        supports_write=False,
        inputs=[PortSpec(name="in", direction="in", port_type="value", required=False, label_zh="任务输入")],
        outputs=[PortSpec(name="decision", direction="out", port_type="value", label_zh="路由结论")],
        default_timeout_sec=20,
        default_effort="medium",
    ),
    "planner": NodeDefinition(
        kind="planner",
        title_zh="方案规划与编排",
        description_zh="结合上下文拆解执行计划、约束条件和子阶段目标。",
        executor_id="cli.agent_readonly",
        supports_write=False,
        inputs=[PortSpec(name="in", direction="in", port_type="value", required=False, label_zh="前置结论")],
        outputs=[PortSpec(name="artifact", direction="out", port_type="artifact_ref", label_zh="规划产物")],
        default_timeout_sec=180,
        default_effort="high",
    ),
    "agent_exec": NodeDefinition(
        kind="agent_exec",
        title_zh="Agent 协同执行",
        description_zh="由 Codex (6.2sol) / Claude (Opus 5.5) / AGY / TokenPlan 在只读或隔离 worktree 中执行任务。",
        executor_id="cli.agent_exec",
        supports_write=True,
        inputs=[
            PortSpec(name="in", direction="in", port_type="value", required=False, label_zh="指令输入"),
            PortSpec(name="artifact_in", direction="in", port_type="artifact_ref", required=False, label_zh="上游产物"),
        ],
        outputs=[
            PortSpec(name="artifact", direction="out", port_type="artifact_ref", label_zh="阶段产物"),
            PortSpec(name="stream", direction="out", port_type="event_stream", required=False, label_zh="日志流"),
        ],
        default_timeout_sec=240,
        default_effort="high",
    ),
    "code_review": NodeDefinition(
        kind="code_review",
        title_zh="交叉审查与验证",
        description_zh="使用 codex_review 或指定模型对上游产物与工作区变更进行只读审计。",
        executor_id="cli.code_review",
        supports_write=False,
        inputs=[PortSpec(name="artifact_in", direction="in", port_type="artifact_ref", required=False, label_zh="待审产物")],
        outputs=[PortSpec(name="report", direction="out", port_type="artifact_ref", label_zh="审阅报告")],
        default_timeout_sec=180,
        default_effort="xhigh",
    ),
    "human_gate": NodeDefinition(
        kind="human_gate",
        title_zh="人工审批门禁",
        description_zh="暂停流程等待人工审查 Diff、验收清单并选择批准合入或批注打回。",
        executor_id="builtin.human_gate",
        supports_write=False,
        inputs=[PortSpec(name="artifact_in", direction="in", port_type="artifact_ref", required=False, label_zh="待批产物")],
        outputs=[PortSpec(name="approved", direction="out", port_type="artifact_ref", label_zh="已批准产物")],
        default_timeout_sec=86400,
        default_effort="medium",
    ),
    "memory_write": NodeDefinition(
        kind="memory_write",
        title_zh="记忆沉淀归档",
        description_zh="将已确认的架构结论、修复经验与复盘写入 basic-memory。",
        executor_id="builtin.memory_write",
        supports_write=False,
        inputs=[PortSpec(name="in", direction="in", port_type="artifact_ref", required=False, label_zh="沉淀来源")],
        outputs=[PortSpec(name="note", direction="out", port_type="value", label_zh="记忆记录")],
        default_timeout_sec=30,
        default_effort="medium",
    ),
}


class PromptConfig(BaseModel):
    template: str = ""
    system_hint: str = ""
    variables: dict[str, Any] = Field(default_factory=dict)


class ModelSpec(BaseModel):
    agent: AgentName = "claude"
    model: str | None = None
    effort: EffortLevel = "high"
    fallback_chain: list[str] = Field(default_factory=list)


class NodeInstance(BaseModel):
    id: str
    kind: NodeKind
    definition_version: str = "1.0.0"
    title: str
    model_spec: ModelSpec = Field(default_factory=ModelSpec)
    prompt: PromptConfig = Field(default_factory=PromptConfig)
    isolation: IsolationMode = "readonly"
    timeout_sec: int = 180
    allow_auto_retry: bool = False
    max_retries: int = 0
    config: dict[str, Any] = Field(default_factory=dict)


class EdgeSpec(BaseModel):
    id: str
    source_node: str
    source_port: str = "out"
    target_node: str
    target_port: str = "in"
    condition: str | None = None


class AcceptanceCheck(BaseModel):
    id: str
    type: Literal["command", "path_guard", "non_empty_diff", "schema_check", "agent_review"]
    label: str
    cmd: str | None = None
    allow_paths: list[str] = Field(default_factory=list)
    reviewer: str | None = None
    required: bool = True


class ScopeBand(BaseModel):
    id: str
    title: str
    kind: Literal["router_scope", "supervised_delivery", "review_gate", "custom"] = "supervised_delivery"
    from_id: str
    to_id: str
    node_ids: list[str] = Field(default_factory=list)
    router_enabled: bool = True
    router_engine: Literal["jev", "fixed", "tokenplan"] = "jev"
    delegate_threshold: float = 0.45
    max_isolation: IsolationMode = "worktree"
    supervisor_agent: str | None = None
    supervisor_trigger: Literal["on_step", "on_exit", "on_fault"] = "on_exit"
    max_rejections: int = 2
    acceptance_checks: list[AcceptanceCheck] = Field(default_factory=list)
    require_human_approval: bool = False


class GraphSpec(BaseModel):
    id: str
    name: str
    description: str = ""
    version: str = "1.0.0"
    schema_version: str = "2.0.0"
    is_preset: bool = False
    nodes: list[NodeInstance]
    edges: list[EdgeSpec]
    scopes: list[ScopeBand] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    def spec_hash(self) -> str:
        """Compute canonical hash purely from execution semantics (excludes GraphView layout)."""
        payload = {
            "schema_version": self.schema_version,
            "version": self.version,
            "nodes": [n.model_dump(mode="json") for n in self.nodes],
            "edges": [e.model_dump(mode="json") for e in self.edges],
            "scopes": [s.model_dump(mode="json") for s in self.scopes],
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class NodePosition(BaseModel):
    x: float
    y: float


class GraphView(BaseModel):
    graph_id: str
    direction: Literal["LR", "TB"] = "LR"
    theme: Literal["light", "dark"] = "light"
    collapsed_scopes: list[str] = Field(default_factory=list)
    positions: dict[str, NodePosition] = Field(default_factory=dict)


class ContextSourceItem(BaseModel):
    source: Literal["basic-memory", "repo", "artifact", "tokenplan-search", "manual"]
    ref_id: str
    title: str
    snippet: str = ""
    byte_size: int = 0
    score: float | None = None


class NodeAttempt(BaseModel):
    id: str
    run_id: str
    node_id: str
    attempt_no: int = 1
    status: AttemptStatus = "pending"
    agent: str
    model: str = ""
    effort: str = "high"
    fallback_used: bool = False
    fallback_from: str | None = None
    prompt_template: str = ""
    resolved_prompt: str = ""
    context_provenance: list[ContextSourceItem] = Field(default_factory=list)
    context_bytes: int = 0
    output_text: str = ""
    error_message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    worktree_path: str | None = None
    artifact_id: str | None = None


class ArtifactCell(BaseModel):
    id: str
    run_id: str
    node_id: str
    attempt_id: str
    seq: int
    kind: Literal["markdown", "diff_patch", "json_report", "git_snapshot"] = "markdown"
    title: str
    summary: str = ""
    content_preview: str = ""
    content_path: str | None = None
    truncated: bool = False
    git_repo_root: str | None = None
    git_snapshot_ref: str | None = None
    commit_sha: str | None = None
    base_sha: str | None = None
    changed_files: list[dict[str, Any]] = Field(default_factory=list)
    is_milestone: bool = False
    milestone_ref: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class Run(BaseModel):
    id: str
    graph_id: str
    graph_version: str = "1.0.0"
    spec_hash: str
    entry_mode: Literal["mcp_adhoc", "workflow_graph", "web_dispatch", "extended"] = "workflow_graph"
    title: str
    task_text: str
    cwd: str
    status: RunStatus = "queued"
    active_node_id: str | None = None
    spec_snapshot: GraphSpec
    jev_decision: dict[str, Any] | None = None
    pre_apply_ref: str | None = None
    pre_apply_sha: str | None = None
    applied_commit_sha: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


def _port_type_compatible(out_type: PortType, in_type: PortType) -> bool:
    if out_type == "event_stream":
        return in_type == "event_stream"
    if out_type == in_type:
        return True
    # Allow explicit artifact_ref -> value summary consumption, disallow stream -> value.
    return out_type == "artifact_ref" and in_type == "value"


def _resolve_port_type(node: NodeInstance, direction: Literal["in", "out"], port_name: str) -> PortType | None:
    defn = NODE_DEFINITIONS.get(node.kind)
    if defn is None:
        return None
    ports = defn.inputs if direction == "in" else defn.outputs
    if port_name in ("in", "out") and ports:
        return ports[0].port_type
    for port in ports:
        if port.name == port_name:
            return port.port_type
    return ports[0].port_type if ports else None


def is_loop_edge(edge: EdgeSpec) -> bool:
    """Return True if edge represents a bounded loop-back / rejection cycle edge."""
    cond = (edge.condition or "").strip().lower()
    return cond.startswith(("loop", "on_reject")) or edge.source_port in ("loop", "reject")


def parse_loop_limit(edge: EdgeSpec, default: int = 2) -> int:
    """Extract iteration limit from condition syntax like `loop_back:3`."""
    cond = (edge.condition or "").strip()
    if ":" in cond:
        _, _, raw = cond.partition(":")
        try:
            return max(1, min(10, int(raw)))
        except ValueError:
            return default
    return default


def validate_graph_spec(spec: GraphSpec) -> list[str]:
    """Validate node contracts, port compatibility, DAG acyclicity (excluding bounded loop edges), and ScopeBand invariants."""
    errors: list[str] = []
    if not spec.nodes:
        return ["工作流至少需要包含 1 个节点。"]

    node_map: dict[str, NodeInstance] = {}
    for node in spec.nodes:
        if node.id in node_map:
            errors.append(f"存在重复的节点 ID：{node.id}")
        node_map[node.id] = node
        if node.kind not in NODE_DEFINITIONS:
            errors.append(f"节点 {node.id} 使用了未注册的类型：{node.kind}")
        else:
            defn = NODE_DEFINITIONS[node.kind]
            if node.isolation == "worktree" and not defn.supports_write:
                errors.append(f"只读类型节点 {node.title} ({node.kind}) 不允许请求 worktree 写权限。")
            if node.allow_auto_retry and node.isolation == "worktree":
                errors.append(f"写操作节点 {node.title} 默认禁止开启自动重试，请改为手动重试或审阅后重跑。")

    adj: dict[str, list[str]] = defaultdict(list)
    indegree: dict[str, int] = {nid: 0 for nid in node_map}

    for edge in spec.edges:
        if edge.source_node not in node_map:
            errors.append(f"连线 {edge.id} 的源节点不存在：{edge.source_node}")
            continue
        if edge.target_node not in node_map:
            errors.append(f"连线 {edge.id} 的目标节点不存在：{edge.target_node}")
            continue
        if edge.source_node == edge.target_node and not is_loop_edge(edge):
            errors.append(f"连线 {edge.id} 不能形成自环：{edge.source_node}")
            continue

        out_type = _resolve_port_type(node_map[edge.source_node], "out", edge.source_port)
        in_type = _resolve_port_type(node_map[edge.target_node], "in", edge.target_port)
        if out_type and in_type and not _port_type_compatible(out_type, in_type):
            errors.append(
                f"端口类型不兼容：{edge.source_node}.{edge.source_port} ({out_type}) 不能连接到 "
                f"{edge.target_node}.{edge.target_port} ({in_type})。"
            )

        if not is_loop_edge(edge):
            adj[edge.source_node].append(edge.target_node)
            indegree[edge.target_node] += 1

    queue = deque([nid for nid, deg in indegree.items() if deg == 0])
    visited = 0
    while queue:
        cur = queue.popleft()
        visited += 1
        for nxt in adj[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)

    if visited != len(node_map):
        errors.append("工作流存在环路（当前版本仅支持有向无环图 DAG）。")

    for scope in spec.scopes:
        if scope.from_id not in node_map:
            errors.append(f"治理区间「{scope.title}」的起点节点不存在：{scope.from_id}")
        if scope.to_id not in node_map:
            errors.append(f"治理区间「{scope.title}」的终点节点不存在：{scope.to_id}")
        if not 0.0 <= scope.delegate_threshold <= 1.0:
            errors.append(f"治理区间「{scope.title}」的 JEV 委托阈值必须在 0~1 之间。")
        for nid in scope.node_ids:
            if nid not in node_map:
                errors.append(f"治理区间「{scope.title}」引用了不存在的节点：{nid}")
            elif scope.max_isolation == "readonly" and node_map[nid].isolation == "worktree":
                errors.append(
                    f"治理区间「{scope.title}」最高允许 readonly，但节点「{node_map[nid].title}」请求了 worktree 写权限。"
                )

    return errors
