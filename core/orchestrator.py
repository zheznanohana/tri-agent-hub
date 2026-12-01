"""DAG & ad-hoc orchestrator with ScopeBand governance, ArtifactCell extension, and Git checkpoints."""

from __future__ import annotations

import asyncio
import fnmatch
import json
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .config import LOGS_DIR, WORKTREES_DIR
from .git_snapshot import GitSnapshotManager
from .jev_router import JevRouter
from .rag_memory import RagMemoryService
from .runners import CancelController, run_agent_streaming
from .schema import (
    ArtifactCell,
    ContextSourceItem,
    EdgeSpec,
    GraphSpec,
    GraphView,
    ModelSpec,
    NodeAttempt,
    NodeInstance,
    PromptConfig,
    Run,
    ScopeBand,
    is_loop_edge,
    parse_loop_limit,
    utc_now_iso,
    validate_graph_spec,
)
from .store import HubStore


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class Orchestrator:
    """Single-owner execution engine powering both MCP calls and the Web UI."""

    def __init__(
        self,
        store: HubStore,
        git_mgr: GitSnapshotManager | None = None,
        jev: JevRouter | None = None,
        rag: RagMemoryService | None = None,
    ) -> None:
        self.store = store
        self.git = git_mgr or GitSnapshotManager()
        self.jev = jev or JevRouter(store)
        self.rag = rag or RagMemoryService()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="aihub-orch")
        self._lock = threading.RLock()
        self._cancels: dict[str, CancelController] = {}
        self._gate_waiters: dict[tuple[str, str], threading.Event] = {}
        self._gate_results: dict[tuple[str, str], dict[str, Any]] = {}
        self._sse_listeners: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()

    def register_sse(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue) -> None:
        with self._lock:
            self._sse_listeners.add((loop, queue))

    def unregister_sse(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue) -> None:
        with self._lock:
            self._sse_listeners.discard((loop, queue))

    def emit(self, event_type: str, payload: Any, run_id: str | None = None) -> dict[str, Any]:
        ev = self.store.append_event(event_type, payload, run_id=run_id)
        with self._lock:
            listeners = list(self._sse_listeners)
        for loop, q in listeners:
            try:
                loop.call_soon_threadsafe(q.put_nowait, ev)
            except RuntimeError:
                pass
        return ev

    # ---------- Run creation & dispatch ----------

    def start_run(
        self,
        task_text: str,
        cwd: str,
        graph_id: str | None = None,
        entry_mode: str = "web_dispatch",
        override_agent: str | None = None,
        override_mode: str | None = None,
        model: str | None = None,
        effort: str = "high",
        context_items: list[ContextSourceItem] | None = None,
        title: str | None = None,
        skip_jev: bool = False,
    ) -> Run:
        resolved_cwd = str(Path(cwd or str(Path.home())).expanduser().resolve())
        if not Path(resolved_cwd).exists():
            raise ValueError(f"工作目录不存在：{resolved_cwd}")

        jev_decision: dict[str, Any] | None = None
        if graph_id:
            found = self.store.get_graph(graph_id)
            if not found:
                raise ValueError(f"未找到工作流模板：{graph_id}")
            spec = found[0].model_copy(deep=True)
            errs = validate_graph_spec(spec)
            if errs:
                raise ValueError("工作流校验失败：" + "；".join(errs))
        else:
            # Mode 1 / ⌘K ad-hoc collaborative run -> construct clean 1- or 2-stage dynamic spec
            if not skip_jev and not override_agent:
                jev_decision = self.jev.decide(task=task_text, caller=entry_mode)
            chosen_agent = override_agent or (jev_decision or {}).get("target_agent") or "codex"
            chosen_mode = override_mode or (jev_decision or {}).get("recommended_mode") or "readonly"
            if chosen_mode == "worktree" and self.git.is_git_repo(resolved_cwd) is None:
                chosen_mode = "readonly"

            node_kind = "code_review" if chosen_agent == "codex_review" else "agent_exec"
            node_title = {
                "codex": "Codex (6.2sol) 执行",
                "codex_review": "Codex 独立审查",
                "claude": "Claude (Opus 5.5) 执行",
                "agy": "Antigravity (AGY) 执行",
                "tokenplan": "TokenPlan 辅助执行",
            }.get(chosen_agent, f"{chosen_agent} 执行")

            nodes = []
            edges = []
            if jev_decision is not None:
                nodes.append(
                    NodeInstance(
                        id="step-jev",
                        kind="jev_route",
                        title="JEV 自动路由",
                        model_spec=ModelSpec(agent="jev", model="jev-latest", effort="medium"),
                        prompt=PromptConfig(template="{{task}}"),
                    )
                )
            exec_node = NodeInstance(
                id="step-1",
                kind=node_kind,  # type: ignore[arg-type]
                title=node_title,
                model_spec=ModelSpec(agent=chosen_agent, model=model or None, effort=effort),  # type: ignore[arg-type]
                prompt=PromptConfig(template="{{task}}"),
                isolation=chosen_mode,  # type: ignore[arg-type]
                timeout_sec=240,
            )
            nodes.append(exec_node)
            if jev_decision is not None:
                edges.append(EdgeSpec(id="e-jev-1", source_node="step-jev", target_node="step-1"))

            spec = GraphSpec(
                id=_uid("adhoc"),
                name=title or (task_text.strip().splitlines()[0][:28] or "协同任务"),
                description="动态发起的三端协同任务",
                is_preset=False,
                nodes=nodes,
                edges=edges,
                scopes=[],
            )

        run_id = _uid("run")
        run = Run(
            id=run_id,
            graph_id=spec.id,
            graph_version=spec.version,
            spec_hash=spec.spec_hash(),
            entry_mode=entry_mode,  # type: ignore[arg-type]
            title=title or spec.name,
            task_text=task_text,
            cwd=resolved_cwd,
            status="queued",
            spec_snapshot=spec,
            jev_decision=jev_decision,
        )
        self.store.save_run(run)
        self.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=run_id)
        self._cancels[run_id] = CancelController()
        self._pool.submit(self._execute_run_worker, run_id, context_items or [])
        return run

    def run_sync_for_mcp(
        self,
        task_text: str,
        cwd: str,
        graph_id: str | None = None,
        override_agent: str | None = None,
        override_mode: str | None = None,
        model: str | None = None,
        effort: str = "high",
        timeout_sec: int = 180,
        skip_jev: bool = False,
    ) -> dict[str, Any]:
        run = self.start_run(
            task_text=task_text,
            cwd=cwd,
            graph_id=graph_id,
            entry_mode="workflow_graph" if graph_id else "mcp_adhoc",
            override_agent=override_agent,
            override_mode=override_mode,
            model=model,
            effort=effort,
            skip_jev=skip_jev,
        )
        deadline = time.monotonic() + timeout_sec + 15
        terminal = {"succeeded", "applied", "rolled_back", "failed", "cancelled", "interrupted", "waiting_gate"}
        while time.monotonic() < deadline:
            cur = self.store.get_run(run.id)
            if cur and cur.status in terminal:
                break
            time.sleep(0.25)
        detail = self.get_run_detail(run.id)
        return detail

    def resume_run(self, run_id: str, min_timeout_sec: int = 480) -> Run:
        """Resume a failed/timed-out/interrupted run from its incomplete nodes while preserving succeeded outputs."""
        run = self.store.get_run(run_id)
        if not run:
            raise KeyError(run_id)
        spec = run.spec_snapshot.model_copy(deep=True)
        done_ids = {a.node_id for a in self.store.list_node_attempts(run_id) if a.status == "succeeded"}
        for n in spec.nodes:
            if n.id not in done_ids and n.kind in ("planner", "agent_exec", "code_review"):
                n.timeout_sec = max(n.timeout_sec, min_timeout_sec)
        run = self.store.update_run(run_id, spec_snapshot=spec, spec_hash=spec.spec_hash(), status="queued", active_node_id=None)
        self.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=run_id)
        self._cancels[run_id] = CancelController()
        self._pool.submit(self._execute_run_worker, run_id, [], True)
        return run

    # ---------- Execution engine ----------

    def _execute_run_worker(
        self, run_id: str, seed_context: list[ContextSourceItem], resume: bool = False
    ) -> None:
        cancel_ctrl = self._cancels.setdefault(run_id, CancelController())
        try:
            run = self.store.get_run(run_id)
            if not run:
                return
            run = self.store.update_run(run_id, status="running")
            self.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=run_id)

            spec = run.spec_snapshot
            node_map = {n.id: n for n in spec.nodes}
            forward_edges = [e for e in spec.edges if not is_loop_edge(e)]
            loop_edges = [e for e in spec.edges if is_loop_edge(e)]
            preds: dict[str, list[str]] = {n.id: [] for n in spec.nodes}
            succs: dict[str, list[str]] = {n.id: [] for n in spec.nodes}
            for e in forward_edges:
                preds[e.target_node].append(e.source_node)
                succs[e.source_node].append(e.target_node)

            completed_outputs: dict[str, str] = {}
            node_artifacts: dict[str, ArtifactCell] = {}
            scope_done: set[str] = set()
            scope_rejections: dict[str, int] = {}
            edge_loop_counts: dict[str, int] = {}
            shared_context: list[ContextSourceItem] = list(seed_context)
            seq_counter = len(self.store.list_artifacts(run_id))

            if resume:
                for att in self.store.list_node_attempts(run_id):
                    if att.status == "succeeded" and att.node_id in node_map:
                        completed_outputs[att.node_id] = att.output_text
                for nid, nspec in node_map.items():
                    if nspec.kind == "jev_route" and nid in completed_outputs and "[上游延续上下文]" not in completed_outputs[nid]:
                        anc_chunks = [f"[{p}]\n{completed_outputs[p]}" for p in preds.get(nid, []) if p in completed_outputs]
                        if anc_chunks:
                            completed_outputs[nid] += "\n\n[上游延续上下文]\n" + "\n\n".join(anc_chunks)[:6000]
                for art in self.store.list_artifacts(run_id):
                    node_artifacts[art.node_id] = art
                self._log_line(
                    run_id,
                    None,
                    None,
                    "system",
                    f"▶ 从断点恢复执行，保留已完成节点 {len(completed_outputs)}/{len(spec.nodes)} 个",
                )

            # Pre-populate JEV node if start_run already ran JEV
            if run.jev_decision and "step-jev" in node_map:
                att = NodeAttempt(
                    id=_uid("att"),
                    run_id=run_id,
                    node_id="step-jev",
                    attempt_no=1,
                    status="succeeded",
                    agent="jev",
                    model=str(run.jev_decision.get("model") or "jev-latest"),
                    effort="medium",
                    fallback_used=bool(run.jev_decision.get("fallback_used")),
                    fallback_from="jev" if run.jev_decision.get("fallback_used") else None,
                    prompt_template=run.task_text,
                    resolved_prompt=run.task_text,
                    output_text=json.dumps(run.jev_decision, ensure_ascii=False, indent=2),
                    started_at=utc_now_iso(),
                    finished_at=utc_now_iso(),
                    duration_ms=int(run.jev_decision.get("latency_ms") or 1),
                )
                self.store.save_node_attempt(att)
                self.emit("attempt_updated", {"attempt": att.model_dump(mode="json")}, run_id=run_id)
                completed_outputs["step-jev"] = att.output_text

            done_nodes = set(completed_outputs.keys())
            failed_nodes: set[str] = set()
            active_worktree_path: str | None = None
            if resume:
                for prev_att in reversed(self.store.list_node_attempts(run_id)):
                    wt = prev_att.worktree_path
                    if wt and Path(wt).exists():
                        active_worktree_path = wt
                        break
            active_repo_root: str | None = self.git.is_git_repo(run.cwd)

            while len(done_nodes) + len(failed_nodes) < len(spec.nodes):
                if cancel_ctrl.is_cancelled():
                    run = self.store.update_run(run_id, status="cancelled", active_node_id=None)
                    self.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=run_id)
                    return

                ready = [
                    nid
                    for nid in node_map
                    if nid not in done_nodes
                    and nid not in failed_nodes
                    and all(p in done_nodes for p in preds[nid])
                ]
                if not ready:
                    break

                # Execute ready nodes concurrently (or sequentially if single)
                batch_results: dict[str, tuple[NodeAttempt, ArtifactCell | None]] = {}
                with ThreadPoolExecutor(max_workers=min(4, len(ready))) as batch_pool:
                    futures = {
                        batch_pool.submit(
                            self._run_single_node,
                            run_id,
                            node_map[nid],
                            completed_outputs,
                            preds[nid],
                            shared_context,
                            active_worktree_path,
                            active_repo_root,
                            cancel_ctrl,
                            seq_counter + idx + 1,
                        ): nid
                        for idx, nid in enumerate(ready)
                    }
                    seq_counter += len(ready)
                    for fut, nid in futures.items():
                        att, art = fut.result()
                        batch_results[nid] = (att, art)

                for nid, (att, art) in batch_results.items():
                    if att.worktree_path:
                        active_worktree_path = att.worktree_path
                    if art is not None:
                        node_artifacts[nid] = art
                    if att.status == "succeeded":
                        done_nodes.add(nid)
                        completed_outputs[nid] = att.output_text
                    elif att.status == "cancelled":
                        run = self.store.update_run(run_id, status="cancelled", active_node_id=None)
                        self.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=run_id)
                        return
                    else:
                        failed_nodes.add(nid)

                # Evaluate explicit bounded loop-back edges whose source finished in this batch
                loop_triggered = False
                for le in loop_edges:
                    if le.source_node not in batch_results or le.source_node not in done_nodes:
                        continue
                    limit = parse_loop_limit(le)
                    cur_count = edge_loop_counts.get(le.id, 0)
                    if cur_count >= limit:
                        continue
                    src_out = completed_outputs.get(le.source_node, "")
                    cond_l = (le.condition or "").lower()
                    should_loop = cond_l.startswith("loop_always") or any(
                        tok in src_out for tok in ("REJECT", "CHANGES_REQUESTED", "不通过", "驳回", "FAIL")
                    )
                    if should_loop:
                        edge_loop_counts[le.id] = cur_count + 1
                        # Reset nodes between target and source along forward DAG paths
                        to_reset = {le.target_node, le.source_node}
                        frontier = [le.target_node]
                        while frontier:
                            cur = frontier.pop(0)
                            for nxt in succs.get(cur, []):
                                if nxt not in to_reset and nxt != "step-jev":
                                    to_reset.add(nxt)
                                    frontier.append(nxt)
                        for rn in to_reset:
                            done_nodes.discard(rn)
                            if rn != le.source_node:
                                completed_outputs.pop(rn, None)
                        if src_out.strip():
                            shared_context.append(
                                ContextSourceItem(
                                    source="artifact",
                                    ref_id=f"loop-{le.id}-{cur_count + 1}",
                                    title=f"第 {cur_count + 1} 轮 QA 打回反馈（{le.source_node}）",
                                    snippet=src_out.strip()[:1200],
                                    byte_size=len(src_out.encode("utf-8", errors="replace")),
                                    score=1.0,
                                )
                            )
                        self._log_line(
                            run_id,
                            le.source_node,
                            None,
                            "system",
                            f"↻ 触发循环回边 {le.source_node} -> {le.target_node}（第 {cur_count + 1}/{limit} 轮）",
                        )
                        loop_triggered = True
                        break
                if loop_triggered:
                    continue

                # Evaluate completed ScopeBands
                for scope in spec.scopes:
                    if scope.id in scope_done:
                        continue
                    scope_nodes = scope.node_ids or [scope.from_id, scope.to_id]
                    if all(sn in done_nodes for sn in scope_nodes):
                        passed, retry_target = self._evaluate_scope(
                            run_id, scope, node_artifacts, active_worktree_path or run.cwd, active_repo_root
                        )
                        if passed:
                            scope_done.add(scope.id)
                            last_art = next(
                                (node_artifacts[sn] for sn in reversed(scope_nodes) if sn in node_artifacts), None
                            )
                            if last_art and last_art.commit_sha and active_repo_root:
                                mref = self.git.promote_milestone(
                                    active_repo_root, run_id, scope.id, last_art.commit_sha
                                )
                                updated_art = last_art.model_copy(
                                    update={"is_milestone": True, "milestone_ref": mref}
                                )
                                self.store.save_artifact(updated_art)
                                self.emit(
                                    "artifact_created",
                                    {"artifact": updated_art.model_dump(mode="json")},
                                    run_id=run_id,
                                )
                        else:
                            rej = scope_rejections.get(scope.id, 0) + 1
                            scope_rejections[scope.id] = rej
                            if retry_target and rej <= scope.max_rejections:
                                for sn in scope_nodes:
                                    done_nodes.discard(sn)
                                    completed_outputs.pop(sn, None)
                            else:
                                failed_nodes.add(scope.to_id)

            final_status = "succeeded" if not failed_nodes and len(done_nodes) == len(spec.nodes) else "failed"
            run = self.store.update_run(run_id, status=final_status, active_node_id=None)
            self.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=run_id)
        except Exception as exc:  # noqa: BLE001
            self._log_line(run_id, None, None, "stderr", f"[Orchestrator Error] {exc}")
            run = self.store.update_run(run_id, status="failed", active_node_id=None)
            self.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=run_id)

    def _run_single_node(
        self,
        run_id: str,
        node: NodeInstance,
        completed_outputs: dict[str, str],
        pred_ids: list[str],
        shared_context: list[ContextSourceItem],
        inherited_worktree: str | None,
        repo_root: str | None,
        cancel_ctrl: CancelController,
        seq_no: int,
        prompt_override: str | None = None,
        attempt_no: int = 1,
    ) -> tuple[NodeAttempt, ArtifactCell | None]:
        run = self.store.get_run(run_id)
        assert run is not None
        att_id = _uid("att")
        self.store.update_run(run_id, active_node_id=node.id)
        self.emit("run_updated", {"run": self.store.get_run(run_id).model_dump(mode="json")}, run_id=run_id)

        prev_chunks = [f"[{pid}]\n{completed_outputs[pid]}" for pid in pred_ids if pid in completed_outputs]
        prev_output = "\n\n".join(prev_chunks)

        # Build context provenance
        provenance: list[ContextSourceItem] = list(shared_context)
        if node.kind == "memory_read":
            hits = self.rag.hybrid_search(run.task_text, cwd=run.cwd, sources=["basic-memory", "repo"], top_k=5)
            provenance = hits
            shared_context.extend(hits)

        context_text = "\n\n".join(
            f"[{item.source}:{item.title}]\n{item.snippet}" for item in provenance if item.snippet
        )
        # Extract per-CLI JEV assignment brief when upstream jev_route ran in tri_split mode
        my_brief = ""
        agent_key = "codex" if node.model_spec.agent == "codex_review" else node.model_spec.agent
        if isinstance(run.jev_decision, dict):
            assignments = run.jev_decision.get("assignments")
            if isinstance(assignments, dict) and agent_key in assignments:
                entry = assignments[agent_key]
                if isinstance(entry, dict):
                    my_brief = str(entry.get("brief_markdown") or "")
        if not my_brief:
            for pid in pred_ids:
                raw_prev = completed_outputs.get(pid, "")
                if '"assignments"' in raw_prev:
                    try:
                        parsed = json.loads(raw_prev)
                        entry = (parsed.get("assignments") or {}).get(agent_key)
                        if isinstance(entry, dict) and entry.get("brief_markdown"):
                            my_brief = str(entry["brief_markdown"])
                            break
                    except json.JSONDecodeError:
                        pass

        template = prompt_override if prompt_override is not None else (node.prompt.template or "{{task}}")
        resolved_prompt = (
            template.replace("{{task}}", run.task_text)
            .replace("{{context}}", context_text or "(暂无额外上下文)")
            .replace("{{prev_output}}", prev_output or "(无上游文本)")
            .replace("{{my_brief}}", my_brief or prev_output or "(无专属分工，请按角色独立作答)")
        )
        if node.kind not in ("memory_read", "memory_write", "human_gate") and "{{task}}" not in template:
            resolved_prompt = f"{resolved_prompt}\n\n[任务]\n{run.task_text}"
            if prev_output and "{{prev_output}}" not in template:
                resolved_prompt += f"\n\n[上游产出]\n{prev_output[:6000]}"

        context_bytes = len(context_text.encode("utf-8"))
        worktree_path: str | None = inherited_worktree
        if node.isolation == "worktree" and repo_root and not worktree_path:
            wt = self.git.create_worktree(run_id, att_id, repo_root)
            worktree_path = wt["worktree_path"]
            self.store.save_worktree(
                attempt_id=att_id,
                run_id=run_id,
                repo_root=repo_root,
                worktree_path=worktree_path,
                base_sha=wt["base_sha"],
                status="running",
            )

        att = NodeAttempt(
            id=att_id,
            run_id=run_id,
            node_id=node.id,
            attempt_no=attempt_no,
            status="running",
            agent=node.model_spec.agent,
            model=node.model_spec.model or "",
            effort=node.model_spec.effort,
            prompt_template=template,
            resolved_prompt=resolved_prompt,
            context_provenance=provenance,
            context_bytes=context_bytes,
            started_at=utc_now_iso(),
            worktree_path=worktree_path,
        )
        self.store.save_node_attempt(att)
        self.emit("attempt_updated", {"attempt": att.model_dump(mode="json")}, run_id=run_id)

        t0 = time.monotonic()
        artifact: ArtifactCell | None = None

        if node.kind == "memory_read":
            summary_lines = [f"- [{h.source}] {h.title} ({h.byte_size}B)" for h in provenance]
            out_text = "检索到以下上下文：\n" + ("\n".join(summary_lines) or "（无匹配记录）")
            self._log_line(run_id, node.id, att_id, "system", out_text)
            att = self.store.update_node_attempt(
                att_id,
                status="succeeded",
                output_text=out_text,
                finished_at=utc_now_iso(),
                duration_ms=int((time.monotonic() - t0) * 1000),
            )
            artifact = self._create_artifact(run, node, att, seq_no, out_text, worktree_path, repo_root)

        elif node.kind == "jev_route":
            dispatch_mode = str(node.config.get("dispatch_mode") or "single")
            if dispatch_mode == "tri_split":
                dec = self.jev.split_tri_briefs(run.task_text, context=context_text)
                out_summary = str(dec.get("summary_markdown") or dec.get("reason_zh") or "")
            else:
                # Feed upstream output (e.g. ranked consensus or finalized plan) into JEV evaluation
                eval_ctx = f"{prev_output[:2500]}\n\n{context_text}".strip()
                dec = self.jev.decide(run.task_text, context=eval_ctx, caller="workflow")
                out_summary = dec.get("reason_zh") or json.dumps(dec, ensure_ascii=False)
            self.store.update_run(run_id, jev_decision=dec)
            self.emit("run_updated", {"run": self.store.get_run(run_id).model_dump(mode="json")}, run_id=run_id)
            self._log_line(run_id, node.id, att_id, "system", out_summary)
            full_out = json.dumps(dec, ensure_ascii=False, indent=2)
            if dispatch_mode != "tri_split" and prev_output:
                full_out += f"\n\n[上游延续上下文]\n{prev_output[:6000]}"
            att = self.store.update_node_attempt(
                att_id,
                status="succeeded",
                model=str(dec.get("model") or "jev-latest"),
                fallback_used=bool(dec.get("fallback_used")),
                fallback_from=dec.get("fallback_from"),
                output_text=full_out,
                finished_at=utc_now_iso(),
                duration_ms=int((time.monotonic() - t0) * 1000),
            )
            artifact = self._create_artifact(run, node, att, seq_no, att.output_text, worktree_path, repo_root, kind="json_report")

        elif node.kind == "human_gate":
            att = self.store.update_node_attempt(att_id, status="waiting_gate")
            self.emit("attempt_updated", {"attempt": att.model_dump(mode="json")}, run_id=run_id)
            self.store.update_run(run_id, status="waiting_gate")
            self.emit("run_updated", {"run": self.store.get_run(run_id).model_dump(mode="json")}, run_id=run_id)
            self.emit("gate_waiting", {"run_id": run_id, "node_id": node.id, "title": node.title}, run_id=run_id)

            ev = threading.Event()
            key = (run_id, node.id)
            with self._lock:
                self._gate_waiters[key] = ev
            while not ev.wait(timeout=0.5):
                if cancel_ctrl.is_cancelled():
                    att = self.store.update_node_attempt(
                        att_id, status="cancelled", finished_at=utc_now_iso(), duration_ms=int((time.monotonic() - t0) * 1000)
                    )
                    self.emit("attempt_updated", {"attempt": att.model_dump(mode="json")}, run_id=run_id)
                    return att, None
            res = self._gate_results.pop(key, {"action": "approve", "comment": ""})
            if res.get("action") == "approve":
                self.store.update_run(run_id, status="running")
                out_text = f"人工审批通过。{('批注：' + res['comment']) if res.get('comment') else ''}"
                att = self.store.update_node_attempt(
                    att_id,
                    status="succeeded",
                    output_text=out_text,
                    finished_at=utc_now_iso(),
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
                artifact = self._create_artifact(run, node, att, seq_no, out_text, worktree_path, repo_root)
            else:
                att = self.store.update_node_attempt(
                    att_id,
                    status="failed",
                    error_message=f"人工门禁驳回：{res.get('comment') or '未通过'}",
                    finished_at=utc_now_iso(),
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )

        elif node.kind == "memory_write":
            note_body = f"## 任务\n{run.task_text}\n\n## 阶段产出摘要\n{prev_output[:4000]}"
            saved = self.rag.write_memory_note(title=f"协同复盘-{run.title}", content=note_body)
            out_text = f"已写入共享记忆：{saved}"
            self._log_line(run_id, node.id, att_id, "system", out_text)
            att = self.store.update_node_attempt(
                att_id,
                status="succeeded",
                output_text=out_text,
                finished_at=utc_now_iso(),
                duration_ms=int((time.monotonic() - t0) * 1000),
            )
            artifact = self._create_artifact(run, node, att, seq_no, out_text, worktree_path, repo_root)

        else:
            # CLI Agent execution (claude / codex / codex_review / agy / tokenplan)
            effective_agent = node.model_spec.agent
            if node.config.get("follow_jev"):
                latest_run = self.store.get_run(run_id)
                jev_target = (latest_run.jev_decision or {}).get("target_agent") if latest_run else None
                if jev_target in ("claude", "codex", "codex_review", "agy", "tokenplan"):
                    effective_agent = jev_target  # type: ignore[assignment]
                    self._log_line(
                        run_id,
                        node.id,
                        att_id,
                        "system",
                        f"[JEV 动态指派] 节点「{node.title}」由 {effective_agent} 执行",
                    )

            exec_cwd = Path(worktree_path or run.cwd)
            log_file = LOGS_DIR / f"{run_id}_{att_id}.log"
            res = run_agent_streaming(
                agent=effective_agent,
                prompt=resolved_prompt,
                cwd=exec_cwd,
                isolation=node.isolation,
                model=node.model_spec.model,
                effort=node.model_spec.effort,
                timeout_sec=node.timeout_sec,
                on_line=lambda stream, line: self._log_line(run_id, node.id, att_id, stream, line.rstrip("\n")),
                cancel_ctrl=cancel_ctrl,
                enable_fallback=True,
                log_file=log_file,
            )
            status = (
                "cancelled"
                if res.exit_code == 130
                else "timed_out"
                if res.exit_code == 124
                else "succeeded"
                if res.exit_code == 0
                else "failed"
            )
            att = self.store.update_node_attempt(
                att_id,
                status=status,  # type: ignore[arg-type]
                agent=res.agent_used,
                model=res.model_used,
                effort=res.effort_used,
                fallback_used=res.fallback_used,
                fallback_from=res.fallback_from,
                output_text=res.output_text,
                error_message=res.error_message,
                finished_at=utc_now_iso(),
                duration_ms=res.duration_ms,
            )
            if worktree_path and self.store.get_worktree(att_id):
                self.store.update_worktree(att_id, status=status)
            if status == "succeeded":
                art_kind = "diff_patch" if worktree_path and repo_root else "markdown"
                artifact = self._create_artifact(run, node, att, seq_no, res.output_text, worktree_path, repo_root, kind=art_kind)

        if artifact is not None:
            att = self.store.update_node_attempt(att_id, artifact_id=artifact.id)
        self.emit("attempt_updated", {"attempt": att.model_dump(mode="json")}, run_id=run_id)
        return att, artifact

    def _create_artifact(
        self,
        run: Run,
        node: NodeInstance,
        att: NodeAttempt,
        seq_no: int,
        text_content: str,
        worktree_path: str | None,
        repo_root: str | None,
        kind: str = "markdown",
    ) -> ArtifactCell:
        snap_source = worktree_path or run.cwd
        snap = self.git.capture_artifact_snapshot(
            worktree_path=snap_source if worktree_path else Path(run.cwd) / "__non_git_text__",
            repo_root=repo_root if worktree_path else None,
            run_id=run.id,
            seq=seq_no,
            title=f"{node.title} (Attempt #{att.attempt_no})",
            text_content=text_content,
        )
        preview = snap["diff_preview"] if (worktree_path and snap["diff_preview"]) else text_content[:12288]
        truncated = snap["truncated"] or (len(text_content) > 12288)
        summary_line = (text_content.strip().splitlines()[0][:120] if text_content.strip() else "") or (
            f"变更 {len(snap['changed_files'])} 个文件" if snap["changed_files"] else "阶段产出"
        )
        art = ArtifactCell(
            id=_uid("art"),
            run_id=run.id,
            node_id=node.id,
            attempt_id=att.id,
            seq=seq_no,
            kind=kind,  # type: ignore[arg-type]
            title=f"{node.title} · 产物 #{seq_no}",
            summary=summary_line,
            content_preview=preview,
            content_path=snap["content_path"],
            truncated=truncated,
            git_repo_root=repo_root if worktree_path else None,
            git_snapshot_ref=snap["git_snapshot_ref"],
            commit_sha=snap["commit_sha"],
            base_sha=snap["base_sha"],
            changed_files=snap["changed_files"],
        )
        self.store.save_artifact(art)
        self.emit("artifact_created", {"artifact": art.model_dump(mode="json")}, run_id=run.id)
        return art

    def _evaluate_scope(
        self,
        run_id: str,
        scope: ScopeBand,
        artifacts: dict[str, ArtifactCell],
        exec_dir: str,
        repo_root: str | None,
    ) -> tuple[bool, str | None]:
        checks_out: list[dict[str, Any]] = []
        all_passed = True
        scope_nodes = scope.node_ids or [scope.from_id, scope.to_id]
        changed: list[str] = []
        for sn in scope_nodes:
            if sn in artifacts:
                changed.extend(f["path"] for f in artifacts[sn].changed_files if isinstance(f, dict) and "path" in f)

        for chk in scope.acceptance_checks:
            passed = True
            detail = "通过"
            if chk.type == "non_empty_diff":
                passed = len(changed) > 0
                detail = f"变更文件数：{len(changed)}"
            elif chk.type == "path_guard" and chk.allow_paths:
                disallowed = [p for p in changed if not any(fnmatch.fnmatch(p, pat) for pat in chk.allow_paths)]
                passed = len(disallowed) == 0
                detail = "全部在允许目录内" if passed else f"越界文件：{', '.join(disallowed[:5])}"
            elif chk.type == "command" and chk.cmd:
                proc = subprocess.run(chk.cmd, cwd=exec_dir, shell=True, capture_output=True, text=True, timeout=60)
                passed = proc.returncode == 0
                detail = f"exit={proc.returncode}" + (f" ({proc.stderr.strip()[:120]})" if not passed else "")
            elif chk.type == "agent_review":
                passed = True
                detail = "关联审查节点已完成"

            checks_out.append({"id": chk.id, "label": chk.label, "passed": passed, "detail": detail})
            if chk.required and not passed:
                all_passed = False

        status = "passed" if all_passed else "failed"
        result = {"status": status, "checks": checks_out}
        self.store.save_scope_state(run_id, scope.id, result)
        self.emit("scope_updated", {"run_id": run_id, "scope_id": scope.id, "result": result}, run_id=run_id)
        return all_passed, scope.from_id if not all_passed else None

    def _log_line(self, run_id: str, node_id: str | None, attempt_id: str | None, stream: str, text: str) -> None:
        if not text:
            return
        self.emit(
            "log_line",
            {
                "run_id": run_id,
                "node_id": node_id,
                "attempt_id": attempt_id,
                "stream": stream,
                "text": text,
                "ts": utc_now_iso(),
            },
            run_id=run_id,
        )

    # ---------- Interactive mutations (Mode 3 & Mode 4) ----------

    def cancel_run(self, run_id: str) -> Run:
        ctrl = self._cancels.get(run_id)
        if ctrl:
            ctrl.cancel()
        run = self.store.update_run(run_id, status="cancelled", active_node_id=None)
        self.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=run_id)
        return run

    def resolve_gate(self, run_id: str, node_id: str, action: str, comment: str = "") -> dict[str, Any]:
        key = (run_id, node_id)
        with self._lock:
            self._gate_results[key] = {"action": action, "comment": comment}
            ev = self._gate_waiters.pop(key, None)
        if ev:
            ev.set()
        return {"run_id": run_id, "node_id": node_id, "action": action}

    def rerun_node(
        self,
        run_id: str,
        node_id: str,
        prompt_override: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        agent: str | None = None,
    ) -> NodeAttempt:
        run = self.store.get_run(run_id)
        if not run:
            raise KeyError(run_id)
        node = next((n for n in run.spec_snapshot.nodes if n.id == node_id), None)
        if not node:
            raise KeyError(node_id)
        updated_node = node.model_copy(deep=True)
        if agent:
            updated_node.model_spec.agent = agent  # type: ignore[assignment]
        if model is not None:
            updated_node.model_spec.model = model or None
        if effort:
            updated_node.model_spec.effort = effort  # type: ignore[assignment]

        prev_attempts = [a for a in self.store.list_node_attempts(run_id) if a.node_id == node_id]
        next_no = max((a.attempt_no for a in prev_attempts), default=0) + 1
        completed = {a.node_id: a.output_text for a in self.store.list_node_attempts(run_id) if a.status == "succeeded"}
        preds = [e.source_node for e in run.spec_snapshot.edges if e.target_node == node_id]
        seq_no = len(self.store.list_artifacts(run_id)) + 1
        repo_root = self.git.is_git_repo(run.cwd)
        cancel_ctrl = self._cancels.setdefault(run_id, CancelController())
        inherited_wt = next(
            (
                a.worktree_path
                for a in reversed(self.store.list_node_attempts(run_id))
                if a.worktree_path and Path(a.worktree_path).exists()
            ),
            None,
        )

        fut = self._pool.submit(
            self._run_single_node,
            run_id,
            updated_node,
            completed,
            preds,
            [],
            inherited_wt,
            repo_root,
            cancel_ctrl,
            seq_no,
            prompt_override,
            next_no,
        )
        att, _ = fut.result()
        return att

    def extend_run(
        self,
        run_id: str,
        from_artifact_id: str,
        title: str,
        agent: str,
        prompt: str,
        kind: str = "agent_exec",
        model: str | None = None,
        effort: str = "high",
        isolation: str = "readonly",
    ) -> Run:
        run = self.store.get_run(run_id)
        if not run:
            raise KeyError(run_id)
        from_art = self.store.get_artifact(from_artifact_id)
        if not from_art:
            raise KeyError(from_artifact_id)

        spec = run.spec_snapshot.model_copy(deep=True)
        new_nid = _uid("ext")
        new_node = NodeInstance(
            id=new_nid,
            kind=kind,  # type: ignore[arg-type]
            title=title,
            model_spec=ModelSpec(agent=agent, model=model or None, effort=effort),  # type: ignore[arg-type]
            prompt=PromptConfig(template=prompt),
            isolation=isolation,  # type: ignore[arg-type]
        )
        spec.nodes.append(new_node)
        spec.edges.append(EdgeSpec(id=_uid("e"), source_node=from_art.node_id, target_node=new_nid))
        run = self.store.update_run(run_id, spec_snapshot=spec, spec_hash=spec.spec_hash(), status="running")
        self.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=run_id)

        repo_root = self.git.is_git_repo(run.cwd)
        inherited_wt: str | None = None
        if isolation == "worktree" and repo_root and from_art.commit_sha:
            wt = self.git.rollback_to_snapshot(repo_root, from_art.commit_sha, run_id, _uid("att"))
            inherited_wt = wt["worktree_path"]

        completed = {a.node_id: a.output_text for a in self.store.list_node_attempts(run_id) if a.status == "succeeded"}
        seq_no = len(self.store.list_artifacts(run_id)) + 1
        cancel_ctrl = self._cancels.setdefault(run_id, CancelController())

        def _bg():
            att, _ = self._run_single_node(
                run_id, new_node, completed, [from_art.node_id], [], inherited_wt, repo_root, cancel_ctrl, seq_no
            )
            final = "succeeded" if att.status == "succeeded" else "failed"
            upd = self.store.update_run(run_id, status=final, active_node_id=None)
            self.emit("run_updated", {"run": upd.model_dump(mode="json")}, run_id=run_id)

        self._pool.submit(_bg)
        return run

    def rollback_from_artifact(self, artifact_id: str, prompt: str | None = None, agent: str | None = None) -> Run:
        art = self.store.get_artifact(artifact_id)
        if not art:
            raise KeyError(artifact_id)
        old_run = self.store.get_run(art.run_id)
        if not old_run:
            raise KeyError(art.run_id)
        if art.commit_sha and art.git_repo_root:
            new_run = self.start_run(
                task_text=prompt or f"基于快照 {art.commit_sha[:8]} 继续：\n{old_run.task_text}",
                cwd=art.git_repo_root,
                entry_mode="extended",
                override_agent=agent or "codex",
                override_mode="worktree",
                title=f"回退续跑 · {old_run.title}",
                skip_jev=True,
            )
            return new_run
        return self.start_run(
            task_text=prompt or f"基于产物「{art.title}」重跑：\n{old_run.task_text}",
            cwd=old_run.cwd,
            entry_mode="extended",
            override_agent=agent or "claude",
            override_mode="readonly",
            title=f"从产物重跑 · {old_run.title}",
            skip_jev=True,
        )

    def save_run_as_workflow(self, run_id: str, name: str, description: str = "") -> tuple[GraphSpec, GraphView]:
        run = self.store.get_run(run_id)
        if not run:
            raise KeyError(run_id)
        spec = run.spec_snapshot.model_copy(
            deep=True,
            update={
                "id": _uid("wf"),
                "name": name,
                "description": description or f"固化自运行 {run.id}",
                "is_preset": False,
                "created_at": utc_now_iso(),
                "updated_at": utc_now_iso(),
            },
        )
        view = GraphView(graph_id=spec.id, direction="LR", theme="light")
        self.store.save_graph(spec, view)
        return spec, view

    def get_run_detail(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if not run:
            raise KeyError(run_id)
        attempts = self.store.list_node_attempts(run_id)
        artifacts = self.store.list_artifacts(run_id)
        scopes = {s["scope_id"]: s["state"] for s in self.store.list_scope_states(run_id)}
        raw_events = self.store.list_events_after(0, run_id=run_id)
        logs = [
            {"seq": ev["seq"], **ev["payload"]}
            for ev in raw_events
            if ev["event_type"] == "log_line"
        ][-2500:]
        return {
            "run": run.model_dump(mode="json"),
            "attempts": [a.model_dump(mode="json") for a in attempts],
            "artifacts": [a.model_dump(mode="json") for a in artifacts],
            "scope_results": scopes,
            "logs": logs,
        }

    def export_markdown(self, run_id: str) -> str:
        detail = self.get_run_detail(run_id)
        run = detail["run"]
        lines = [
            f"# 协同复盘报告：{run['title']}",
            "",
            f"- **Run ID**: `{run['id']}`",
            f"- **状态**: `{run['status']}`",
            f"- **接入形态**: `{run['entry_mode']}`",
            f"- **工作目录**: `{run['cwd']}`",
            "",
            "## 任务描述",
            run["task_text"],
            "",
            "## 各阶段执行明细",
        ]
        for att in detail["attempts"]:
            lines.extend(
                [
                    f"### {att['node_id']} (Attempt #{att['attempt_no']})",
                    f"- **执行器**: `{att['agent']}` · 模型 `{att['model'] or '默认'}` · 档位 `{att['effort']}`"
                    + (f"（由 `{att['fallback_from']}` 降级）" if att.get("fallback_used") else ""),
                    f"- **状态 / 耗时**: `{att['status']}` / `{att.get('duration_ms') or 0} ms`",
                    f"- **上下文注入**: {len(att.get('context_provenance', []))} 项 ({att.get('context_bytes', 0)} bytes)",
                    "",
                    "#### 生效提示词",
                    "```text",
                    att.get("resolved_prompt", "")[:3000],
                    "```",
                    "",
                    "#### 输出摘要",
                    (att.get("output_text") or att.get("error_message") or "(无)")[:3000],
                    "",
                ]
            )
        return "\n".join(lines)
