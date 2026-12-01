"""Migration from legacy cc-wf-studio tri-agent-collab.json and built-in Chinese workflow presets."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import LEGACY_COLLAB_JSON
from .schema import (
    AcceptanceCheck,
    EdgeSpec,
    GraphSpec,
    GraphView,
    ModelSpec,
    NodeInstance,
    NodePosition,
    PromptConfig,
    ScopeBand,
)


def _node_kind_from_legacy(raw: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    name = raw.get("name", "")
    data = raw.get("data", {})
    server_id = data.get("serverId", "")
    tool_name = data.get("toolName", "")

    if server_id == "basic-memory" and "read" in name:
        return "memory_read", {"agent": "system", "model": "builtin", "effort": "medium"}
    if server_id == "basic-memory" and "save" in name:
        return "memory_write", {"agent": "system", "model": "builtin", "effort": "medium"}
    if server_id == "tri-agent-bridge" and tool_name == "jev_decide":
        return "jev_route", {"agent": "jev", "model": "jev-latest", "effort": "medium"}
    if server_id == "tri-agent-bridge" and tool_name == "codex_review":
        return "code_review", {"agent": "codex_review", "model": "", "effort": "xhigh"}
    if server_id == "tri-agent-bridge" and tool_name == "ask_agy":
        return "agent_exec", {"agent": "agy", "model": "", "effort": "high"}
    if raw.get("type") == "prompt":
        return "planner", {"agent": "claude", "model": "", "effort": "high"}
    return "agent_exec", {"agent": "claude", "model": "", "effort": "high"}


def migrate_legacy_collab_json(path: Path = LEGACY_COLLAB_JSON) -> tuple[GraphSpec, GraphView] | None:
    """Import ~/.ai-hub/workflows/tri-agent-collab.json into GraphSpec + GraphView."""
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw_nodes: list[dict[str, Any]] = raw.get("nodes", [])
    raw_conns: list[dict[str, Any]] = raw.get("connections", [])

    # Drop purely decorative start/end markers and remap edges cleanly.
    skip_ids = {n["id"] for n in raw_nodes if n.get("type") in ("start", "end")}
    title_zh_map = {
        "load-shared-memory": "检索共享记忆",
        "jev-auto-route": "JEV 自动路由评估",
        "orchestrator-plan": "主控方案规划",
        "codex-review": "Codex 独立审查",
        "consult-antigravity": "Antigravity 深度复核",
        "save-shared-memory": "沉淀共享记忆",
    }

    nodes: list[NodeInstance] = []
    positions: dict[str, NodePosition] = {}
    for rn in raw_nodes:
        nid = rn["id"]
        if nid in skip_ids:
            continue
        kind, model_info = _node_kind_from_legacy(rn)
        data = rn.get("data", {})
        prompt_text = (
            data.get("prompt")
            or data.get("aiParameterConfig", {}).get("description")
            or data.get("aiToolSelectionConfig", {}).get("taskDescription")
            or "请根据当前任务与上下文完成本阶段分析。"
        )
        nodes.append(
            NodeInstance(
                id=nid,
                kind=kind,  # type: ignore[arg-type]
                title=title_zh_map.get(rn.get("name", ""), rn.get("name", nid)),
                model_spec=ModelSpec(
                    agent=model_info["agent"],
                    model=model_info["model"] or None,
                    effort=model_info["effort"],
                ),
                prompt=PromptConfig(template=prompt_text),
                isolation="readonly",
                timeout_sec=180,
            )
        )
        pos = rn.get("position", {"x": 100, "y": 200})
        positions[nid] = NodePosition(x=float(pos.get("x", 100)), y=float(pos.get("y", 200)))

    edges: list[EdgeSpec] = []
    for rc in raw_conns:
        src = rc.get("from", "")
        dst = rc.get("to", "")
        if src in skip_ids or dst in skip_ids:
            continue
        edges.append(
            EdgeSpec(
                id=rc["id"],
                source_node=src,
                source_port="out",
                target_node=dst,
                target_port="in",
            )
        )

    scopes = [
        ScopeBand(
            id="scope-jev-routing",
            title="JEV 决策与规划域",
            kind="router_scope",
            from_id="node-jev-auto-decide",
            to_id="node-orchestrator-plan",
            node_ids=["node-jev-auto-decide", "node-orchestrator-plan"],
            router_enabled=True,
            router_engine="jev",
            delegate_threshold=0.45,
            max_isolation="readonly",
            supervisor_agent="claude",
            supervisor_trigger="on_exit",
        ),
        ScopeBand(
            id="scope-dual-verify",
            title="双端交叉审计门禁",
            kind="review_gate",
            from_id="node-delegate-codex-review",
            to_id="node-memory-save",
            node_ids=["node-delegate-codex-review", "node-delegate-agy", "node-memory-save"],
            router_enabled=False,
            router_engine="fixed",
            max_isolation="readonly",
            supervisor_agent="codex_review",
            supervisor_trigger="on_exit",
            acceptance_checks=[
                AcceptanceCheck(
                    id="chk-review-complete",
                    type="agent_review",
                    label="双端审查意见一致或无阻断项",
                    reviewer="codex_review",
                    required=True,
                )
            ],
            require_human_approval=False,
        ),
    ]

    spec = GraphSpec(
        id="tri-agent-collab",
        name="三端智能路由协同（迁移版）",
        description="从原始 tri-agent-collab.json 无损迁移：检索 basic-memory → JEV 路由评估 → 主控规划 → Codex Review 与 AGY 并行审查 → 沉淀记忆。",
        version="2.0.0",
        is_preset=True,
        nodes=nodes,
        edges=edges,
        scopes=scopes,
    )
    view = GraphView(graph_id=spec.id, direction="LR", theme="light", positions=positions)
    return spec, view


def build_preset_workflows() -> list[tuple[GraphSpec, GraphView]]:
    """Return built-in standardized Chinese workflow presets."""
    presets: list[tuple[GraphSpec, GraphView]] = []
    migrated = migrate_legacy_collab_json()
    if migrated is not None:
        presets.append(migrated)

    # Preset 2: 双保险改码门禁流
    delivery_spec = GraphSpec(
        id="preset-safe-delivery",
        name="双保险改码门禁流",
        description="规划 → 隔离 Worktree 改码 → Codex 独立审查 + 自动化校验 → 人工审批合入主仓库 → 沉淀经验。",
        version="1.0.0",
        is_preset=True,
        nodes=[
            NodeInstance(
                id="p2-mem-read",
                kind="memory_read",
                title="检索历史约束",
                model_spec=ModelSpec(agent="system", effort="medium"),
                prompt=PromptConfig(template="{{task}}"),
            ),
            NodeInstance(
                id="p2-plan",
                kind="planner",
                title="Claude 方案规划",
                model_spec=ModelSpec(agent="claude", effort="high"),
                prompt=PromptConfig(
                    template="请先制定清晰的改造方案与验收标准（只读规划，不改文件）：\n任务：{{task}}\n\n已知上下文：\n{{context}}"
                ),
            ),
            NodeInstance(
                id="p2-impl",
                kind="agent_exec",
                title="Codex 隔离改码",
                model_spec=ModelSpec(agent="codex", effort="high"),
                isolation="worktree",
                prompt=PromptConfig(
                    template="请在隔离 worktree 中严格按上游方案完成最小必要改动并运行相关测试：\n任务：{{task}}\n\n规划方案：\n{{prev_output}}"
                ),
            ),
            NodeInstance(
                id="p2-review",
                kind="code_review",
                title="Codex Review 复核",
                model_spec=ModelSpec(agent="codex_review", effort="xhigh"),
                prompt=PromptConfig(
                    template="请以严格的高级审查者视角检查本次 worktree 改动是否存在逻辑漏洞、重复代码或回归风险。"
                ),
            ),
            NodeInstance(
                id="p2-gate",
                kind="human_gate",
                title="人工审批与合入",
                model_spec=ModelSpec(agent="system", effort="medium"),
                prompt=PromptConfig(template="请审查工作区 Diff 与检查结果，确认后批准合入主仓库或批注打回。"),
            ),
            NodeInstance(
                id="p2-mem-write",
                kind="memory_write",
                title="沉淀修复结论",
                model_spec=ModelSpec(agent="system", effort="medium"),
                prompt=PromptConfig(template="归档本次修复的关键设计决策与注意事项。"),
            ),
        ],
        edges=[
            EdgeSpec(id="p2-e1", source_node="p2-mem-read", target_node="p2-plan"),
            EdgeSpec(id="p2-e2", source_node="p2-plan", target_node="p2-impl"),
            EdgeSpec(id="p2-e3", source_node="p2-impl", target_node="p2-review"),
            EdgeSpec(id="p2-e4", source_node="p2-review", target_node="p2-gate"),
            EdgeSpec(id="p2-e5", source_node="p2-gate", target_node="p2-mem-write"),
        ],
        scopes=[
            ScopeBand(
                id="p2-scope-impl",
                title="隔离编码与质量门禁域",
                kind="supervised_delivery",
                from_id="p2-impl",
                to_id="p2-gate",
                node_ids=["p2-impl", "p2-review", "p2-gate"],
                router_enabled=False,
                router_engine="fixed",
                max_isolation="worktree",
                supervisor_agent="codex_review",
                supervisor_trigger="on_exit",
                acceptance_checks=[
                    AcceptanceCheck(id="p2-chk-diff", type="non_empty_diff", label="存在有效代码改动", required=False),
                    AcceptanceCheck(
                        id="p2-chk-rev",
                        type="agent_review",
                        label="Codex 审查无阻断问题",
                        reviewer="codex_review",
                        required=True,
                    ),
                ],
                require_human_approval=True,
            )
        ],
    )
    presets.append((delivery_spec, GraphView(graph_id=delivery_spec.id, direction="LR", theme="light")))

    # Preset 3: 多模型横向对比流
    arena_spec = GraphSpec(
        id="preset-model-compare",
        name="多模型横向对比流",
        description="用同一任务和上下文分别驱动 Codex (6.2sol)、Claude (Opus 5.5) 与 AGY 只读作答，由产物格并排对照质量与耗时。",
        version="1.0.0",
        is_preset=True,
        nodes=[
            NodeInstance(
                id="p3-mem",
                kind="memory_read",
                title="统一上下文装载",
                model_spec=ModelSpec(agent="system", effort="medium"),
                prompt=PromptConfig(template="{{task}}"),
            ),
            NodeInstance(
                id="p3-codex",
                kind="agent_exec",
                title="Codex (6.2sol) 方案",
                model_spec=ModelSpec(agent="codex", effort="high"),
                isolation="readonly",
                prompt=PromptConfig(template="请针对以下任务给出严谨工程方案（只读分析）：\n{{task}}\n\n{{context}}"),
            ),
            NodeInstance(
                id="p3-claude",
                kind="agent_exec",
                title="Claude (Opus 5.5) 方案",
                model_spec=ModelSpec(agent="claude", effort="high"),
                isolation="readonly",
                prompt=PromptConfig(template="请针对以下任务给出架构与交互方案（只读分析）：\n{{task}}\n\n{{context}}"),
            ),
            NodeInstance(
                id="p3-agy",
                kind="agent_exec",
                title="AGY (Gemini 4) 方案",
                model_spec=ModelSpec(agent="agy", effort="high"),
                isolation="readonly",
                prompt=PromptConfig(template="请针对以下任务给出方案及验收标准（只读分析）：\n{{task}}\n\n{{context}}"),
            ),
            NodeInstance(
                id="p3-judge",
                kind="code_review",
                title="综合对比评判",
                model_spec=ModelSpec(agent="claude", effort="high"),
                prompt=PromptConfig(
                    template="请客观对比上游三个模型产物在正确性、工程简洁度与边界覆盖上的优劣，给出推荐结论。"
                ),
            ),
        ],
        edges=[
            EdgeSpec(id="p3-e1", source_node="p3-mem", target_node="p3-codex"),
            EdgeSpec(id="p3-e2", source_node="p3-mem", target_node="p3-claude"),
            EdgeSpec(id="p3-e3", source_node="p3-mem", target_node="p3-agy"),
            EdgeSpec(id="p3-e4", source_node="p3-codex", target_node="p3-judge"),
            EdgeSpec(id="p3-e5", source_node="p3-claude", target_node="p3-judge"),
            EdgeSpec(id="p3-e6", source_node="p3-agy", target_node="p3-judge"),
        ],
        scopes=[
            ScopeBand(
                id="p3-scope-bench",
                title="三端同题对比域",
                kind="review_gate",
                from_id="p3-codex",
                to_id="p3-judge",
                node_ids=["p3-codex", "p3-claude", "p3-agy", "p3-judge"],
                router_enabled=False,
                router_engine="fixed",
                max_isolation="readonly",
                supervisor_agent="claude",
                supervisor_trigger="on_exit",
            )
        ],
    )
    presets.append((arena_spec, GraphView(graph_id=arena_spec.id, direction="LR", theme="light")))

    # Preset 4: JEV 众议排优与 QA 循环流
    jev_consensus_spec = GraphSpec(
        id="preset-jev-consensus-loop",
        name="JEV 众议排优与 QA 循环流",
        description="JEV 按专长派发三端 CLI 专属讨论分工 → 综合排序意见 → JEV 路由最适合模型定稿计划 → 交还 JEV 派发执行 → QA 质量监管域验证并支持打回循环修复。",
        version="1.2.0",
        is_preset=True,
        nodes=[
            NodeInstance(
                id="p4-jev-brief",
                kind="jev_route",
                title="JEV 分工派发三端讨论",
                model_spec=ModelSpec(agent="jev", effort="medium"),
                config={"dispatch_mode": "tri_split"},
                prompt=PromptConfig(
                    template=(
                        "由 JEV 根据任务特征生成三端不重叠的专属讨论分工（Codex 负责工程与测试边界、"
                        "Claude 负责架构与语义一致、AGY 负责端到端交互与风控）：\n{{task}}\n\n{{context}}"
                    )
                ),
            ),
            NodeInstance(
                id="p4-disc-codex",
                kind="agent_exec",
                title="Codex · 工程与测试边界",
                model_spec=ModelSpec(agent="codex", effort="high"),
                isolation="readonly",
                prompt=PromptConfig(
                    template=(
                        "你本次只负责以下 JEV 分配给 Codex 的专属维度，请勿重复其它两端负责的内容（只读分析）：\n"
                        "{{my_brief}}\n\n"
                        "原始任务：{{task}}"
                    )
                ),
            ),
            NodeInstance(
                id="p4-disc-claude",
                kind="agent_exec",
                title="Claude · 架构与语义一致",
                model_spec=ModelSpec(agent="claude", effort="high"),
                isolation="readonly",
                prompt=PromptConfig(
                    template=(
                        "你本次只负责以下 JEV 分配给 Claude 的专属维度，请勿重复其它两端负责的内容（只读分析）：\n"
                        "{{my_brief}}\n\n"
                        "原始任务：{{task}}"
                    )
                ),
            ),
            NodeInstance(
                id="p4-disc-agy",
                kind="agent_exec",
                title="AGY · 交互体验与端到端风控",
                model_spec=ModelSpec(agent="agy", effort="high"),
                isolation="readonly",
                prompt=PromptConfig(
                    template=(
                        "你本次只负责以下 JEV 分配给 AGY 的专属维度，请勿重复其它两端负责的内容（只读分析）：\n"
                        "{{my_brief}}\n\n"
                        "原始任务：{{task}}"
                    )
                ),
            ),
            NodeInstance(
                id="p4-rank",
                kind="code_review",
                title="综合讨论与意见排序",
                model_spec=ModelSpec(agent="claude", effort="high"),
                prompt=PromptConfig(
                    template=(
                        "请汇总并去重上游 Codex、Claude、AGY 三端讨论结论，解决分歧并按「收益 × 可行性 ÷ 风险」"
                        "输出 P0/P1/P2 意见优先级排序表，明确建议由哪类模型负责后续计划定稿：\n任务：{{task}}\n\n三端意见：\n{{prev_output}}"
                    )
                ),
            ),
            NodeInstance(
                id="p4-jev-plan-route",
                kind="jev_route",
                title="JEV 下发适合计划模型",
                model_spec=ModelSpec(agent="jev", effort="medium"),
                prompt=PromptConfig(
                    template="请根据排序后的综合意见与任务特征，选择最适合编写执行计划的模型：\n{{prev_output}}"
                ),
            ),
            NodeInstance(
                id="p4-plan",
                kind="planner",
                title="定稿分步执行计划",
                model_spec=ModelSpec(agent="claude", effort="high"),
                timeout_sec=360,
                config={"follow_jev": True},
                prompt=PromptConfig(
                    template=(
                        "请依据排序后的 P0/P1 意见编制可执行改造计划、改动边界与 QA 验收清单（只读定稿）：\n"
                        "任务：{{task}}\n\n排序结论与路由上下文：\n{{prev_output}}"
                    )
                ),
            ),
            NodeInstance(
                id="p4-jev-exec-route",
                kind="jev_route",
                title="交还 JEV 派发执行模型",
                model_spec=ModelSpec(agent="jev", effort="medium"),
                prompt=PromptConfig(
                    template="计划已定稿，请结合改动范围与配额选择最适合执行落地的 CLI 模型：\n{{prev_output}}"
                ),
            ),
            NodeInstance(
                id="p4-exec",
                kind="agent_exec",
                title="JEV 派发工作区执行",
                model_spec=ModelSpec(agent="codex", effort="high"),
                isolation="worktree",
                timeout_sec=480,
                config={"follow_jev": True},
                prompt=PromptConfig(
                    template=(
                        "请在隔离 worktree 中严格按照上游定稿计划完成代码改造与自测；"
                        "若本轮由 QA 打回循环重修，请优先逐条修复下方 QA 反馈：\n"
                        "任务：{{task}}\n\n计划与上下文：\n{{prev_output}}\n\n附加历史/QA反馈：\n{{context}}"
                    )
                ),
            ),
            NodeInstance(
                id="p4-qa",
                kind="code_review",
                title="QA 验证与质量审查",
                model_spec=ModelSpec(agent="codex_review", effort="xhigh"),
                timeout_sec=360,
                prompt=PromptConfig(
                    template=(
                        "请执行严格的 QA 验收审查（检查 Diff、边界情况与测试覆盖）。"
                        "若全部通过请明确输出 PASS；若发现阻断问题请明确输出 REJECT 并列出修复项，以触发循环返工：\n{{prev_output}}"
                    )
                ),
            ),
            NodeInstance(
                id="p4-gate",
                kind="human_gate",
                title="人工终审与合入",
                model_spec=ModelSpec(agent="system", effort="medium"),
                prompt=PromptConfig(template="QA 监管域已通过，请复核最终 Diff 并批准合入主仓库。"),
            ),
            NodeInstance(
                id="p4-mem-write",
                kind="memory_write",
                title="沉淀众议与 QA 复盘",
                model_spec=ModelSpec(agent="system", effort="medium"),
                prompt=PromptConfig(template="沉淀本轮多端众议排序结论、执行选型及 QA 循环经验。"),
            ),
        ],
        edges=[
            EdgeSpec(id="p4-e1", source_node="p4-jev-brief", target_node="p4-disc-codex"),
            EdgeSpec(id="p4-e2", source_node="p4-jev-brief", target_node="p4-disc-claude"),
            EdgeSpec(id="p4-e3", source_node="p4-jev-brief", target_node="p4-disc-agy"),
            EdgeSpec(id="p4-e4", source_node="p4-disc-codex", target_node="p4-rank"),
            EdgeSpec(id="p4-e5", source_node="p4-disc-claude", target_node="p4-rank"),
            EdgeSpec(id="p4-e6", source_node="p4-disc-agy", target_node="p4-rank"),
            EdgeSpec(id="p4-e7", source_node="p4-rank", target_node="p4-jev-plan-route"),
            EdgeSpec(id="p4-e8", source_node="p4-jev-plan-route", target_node="p4-plan"),
            EdgeSpec(id="p4-e9", source_node="p4-plan", target_node="p4-jev-exec-route"),
            EdgeSpec(id="p4-e10", source_node="p4-jev-exec-route", target_node="p4-exec"),
            EdgeSpec(id="p4-e11", source_node="p4-exec", target_node="p4-qa"),
            EdgeSpec(
                id="p4-e-loop",
                source_node="p4-qa",
                target_node="p4-exec",
                target_port="artifact_in",
                condition="loop_back:3",
            ),
            EdgeSpec(id="p4-e12", source_node="p4-qa", target_node="p4-gate"),
            EdgeSpec(id="p4-e13", source_node="p4-gate", target_node="p4-mem-write"),
        ],
        scopes=[
            ScopeBand(
                id="p4-scope-qa",
                title="QA 环节质量监管域",
                kind="review_gate",
                from_id="p4-qa",
                to_id="p4-qa",
                node_ids=["p4-qa"],
                router_enabled=False,
                router_engine="fixed",
                max_isolation="worktree",
                supervisor_agent="codex_review",
                supervisor_trigger="on_exit",
                max_rejections=3,
                acceptance_checks=[
                    AcceptanceCheck(id="p4-chk-diff", type="non_empty_diff", label="worktree 存在有效产出", required=False),
                    AcceptanceCheck(
                        id="p4-chk-qa",
                        type="agent_review",
                        label="QA 审查通过无 REJECT",
                        reviewer="codex_review",
                        required=True,
                    ),
                ],
                require_human_approval=False,
            )
        ],
    )
    presets.append((jev_consensus_spec, GraphView(graph_id=jev_consensus_spec.id, direction="LR", theme="light")))
    return presets
