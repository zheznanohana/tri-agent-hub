"""Single-owner local HTTP + SSE daemon for AI Hub Orchestrator."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import uvicorn
from sse_starlette.sse import EventSourceResponse
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from core.config import (
    AGY_BIN,
    CLAUDE_BIN,
    CODEX_BIN,
    DAEMON_INFO_FILE,
    MODEL_CATALOG,
    TOKENPLAN_CLI,
    TOKENPLAN_PYTHON,
    WEB_DIST_DIR,
    ensure_runtime_dirs,
)
from core.orchestrator import Orchestrator
from core.schema import ContextSourceItem, GraphSpec, GraphView, validate_graph_spec
from core.store import HubStore

STARTED_AT = time.monotonic()


def _load_or_create_token() -> str:
    if DAEMON_INFO_FILE.exists():
        try:
            existing = json.loads(DAEMON_INFO_FILE.read_text(encoding="utf-8"))
            if existing.get("token"):
                return str(existing["token"])
        except Exception:
            pass
    return secrets.token_urlsafe(24)


def create_app(store: HubStore | None = None, token: str | None = None) -> tuple[Starlette, Orchestrator, str]:
    ensure_runtime_dirs()
    hub_store = store or HubStore()
    recovered = hub_store.mark_stale_running_interrupted()
    orch = Orchestrator(hub_store)
    session_token = token or _load_or_create_token()

    def _is_origin_allowed(origin: str) -> bool:
        if not origin:
            return True
        parsed = urlparse(origin)
        return parsed.hostname in ("127.0.0.1", "localhost")

    def _authorized(request: Request) -> Response | None:
        origin = request.headers.get("origin", "")
        if origin and not _is_origin_allowed(origin):
            return JSONResponse({"error": "Forbidden origin"}, status_code=403)
        req_token = request.headers.get("x-ai-hub-token") or request.query_params.get("token") or ""
        if not secrets.compare_digest(req_token, session_token):
            return JSONResponse({"error": "Unauthorized token"}, status_code=403)
        return None

    async def _json_body(request: Request) -> dict[str, Any]:
        raw = await request.body()
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    # ---------- Health & Config ----------
    async def api_health(request: Request) -> Response:
        if err := _authorized(request):
            return err
        return JSONResponse(
            {
                "daemon_pid": os.getpid(),
                "uptime_sec": round(time.monotonic() - STARTED_AT, 1),
                "recovered_interrupted": recovered,
                "jev": {
                    "configured": bool(orch.jev.decide.__globals__["get_jev_config"]()[0]),
                    "model": orch.jev.decide.__globals__["get_jev_config"]()[2],
                    "last_quota": orch.jev.last_quota,
                },
                "binaries": {
                    "claude": {"path": CLAUDE_BIN, "exists": Path(CLAUDE_BIN).exists()},
                    "codex": {"path": CODEX_BIN, "exists": Path(CODEX_BIN).exists()},
                    "agy": {"path": AGY_BIN, "exists": Path(AGY_BIN).exists()},
                },
                "tokenplan": {"available": TOKENPLAN_PYTHON.exists() and TOKENPLAN_CLI.exists()},
                "model_catalog": MODEL_CATALOG,
                "active_worktrees": len(hub_store.list_worktrees()),
            }
        )

    # ---------- Workflows ----------
    async def api_list_workflows(request: Request) -> Response:
        if err := _authorized(request):
            return err
        pairs = hub_store.list_graphs()
        return JSONResponse(
            {
                "graphs": [g.model_dump(mode="json") for g, _ in pairs],
                "views": {g.id: v.model_dump(mode="json") for g, v in pairs},
            }
        )

    async def api_save_workflow(request: Request) -> Response:
        if err := _authorized(request):
            return err
        body = await _json_body(request)
        spec = GraphSpec.model_validate(body.get("spec", body))
        errs = validate_graph_spec(spec)
        if errs:
            return JSONResponse({"error": "；".join(errs), "errors": errs}, status_code=400)
        view = GraphView.model_validate(body["view"]) if body.get("view") else None
        hub_store.save_graph(spec, view)
        saved = hub_store.get_graph(spec.id)
        return JSONResponse({"spec": saved[0].model_dump(mode="json"), "view": saved[1].model_dump(mode="json")})

    async def api_delete_workflow(request: Request) -> Response:
        if err := _authorized(request):
            return err
        graph_id = request.path_params["graph_id"]
        found = hub_store.get_graph(graph_id)
        if not found:
            return JSONResponse({"error": "未找到模板"}, status_code=404)
        if found[0].is_preset:
            return JSONResponse({"error": "系统预置模板不可删除，可另存副本后编辑"}, status_code=400)
        hub_store.delete_graph(graph_id)
        return JSONResponse({"deleted": graph_id})

    async def api_validate_workflow(request: Request) -> Response:
        if err := _authorized(request):
            return err
        body = await _json_body(request)
        spec = GraphSpec.model_validate(body.get("spec", body))
        errs = validate_graph_spec(spec)
        return JSONResponse({"valid": len(errs) == 0, "errors": errs, "spec_hash": spec.spec_hash()})

    async def api_save_view(request: Request) -> Response:
        if err := _authorized(request):
            return err
        graph_id = request.path_params["graph_id"]
        found = hub_store.get_graph(graph_id)
        if not found:
            return JSONResponse({"error": "Workflow not found"}, status_code=404)
        body = await _json_body(request)
        view = GraphView.model_validate({**found[1].model_dump(), **body, "graph_id": graph_id})
        hub_store.save_graph(found[0], view)
        return JSONResponse({"view": view.model_dump(mode="json")})

    # ---------- JEV Preview ----------
    async def api_jev_preview(request: Request) -> Response:
        if err := _authorized(request):
            return err
        body = await _json_body(request)
        decision = await asyncio.to_thread(
            orch.jev.decide,
            task=str(body.get("task", "")),
            context=str(body.get("context", "")),
            caller="web_preview",
            threshold=float(body.get("threshold", 0.45)),
        )
        return JSONResponse(decision)

    # ---------- Runs ----------
    async def api_list_runs(request: Request) -> Response:
        if err := _authorized(request):
            return err
        runs = list(reversed(hub_store.list_runs()))
        return JSONResponse({"runs": [r.model_dump(mode="json") for r in runs]})

    async def api_dispatch_run(request: Request) -> Response:
        if err := _authorized(request):
            return err
        body = await _json_body(request)
        ctx_items = [ContextSourceItem.model_validate(c) for c in body.get("context_items", [])]
        try:
            run = orch.start_run(
                task_text=str(body.get("task_text", "")),
                cwd=str(body.get("cwd", str(Path.home()))),
                graph_id=body.get("graph_id") or None,
                entry_mode=body.get("entry_mode") or "web_dispatch",
                override_agent=body.get("override_agent") or None,
                override_mode=body.get("override_mode") or None,
                model=body.get("model") or None,
                effort=str(body.get("effort") or "high"),
                context_items=ctx_items,
                title=body.get("title") or None,
                skip_jev=bool(body.get("skip_jev", False)),
            )
            return JSONResponse({"run": run.model_dump(mode="json")})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_mcp_run_sync(request: Request) -> Response:
        if err := _authorized(request):
            return err
        body = await _json_body(request)
        try:
            detail = await asyncio.to_thread(
                orch.run_sync_for_mcp,
                task_text=str(body.get("task_text", "")),
                cwd=str(body.get("cwd", str(Path.home()))),
                graph_id=body.get("graph_id") or None,
                override_agent=body.get("override_agent") or None,
                override_mode=body.get("override_mode") or None,
                model=body.get("model") or None,
                effort=str(body.get("effort") or "high"),
                timeout_sec=int(body.get("timeout_sec") or 180),
                skip_jev=bool(body.get("skip_jev", False)),
            )
            return JSONResponse(detail)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_get_run(request: Request) -> Response:
        if err := _authorized(request):
            return err
        run_id = request.path_params["run_id"]
        try:
            return JSONResponse(orch.get_run_detail(run_id))
        except KeyError:
            return JSONResponse({"error": "Run not found"}, status_code=404)

    async def api_cancel_run(request: Request) -> Response:
        if err := _authorized(request):
            return err
        run_id = request.path_params["run_id"]
        run = orch.cancel_run(run_id)
        return JSONResponse({"run": run.model_dump(mode="json")})

    async def api_resume_run(request: Request) -> Response:
        if err := _authorized(request):
            return err
        run_id = request.path_params["run_id"]
        body = await _json_body(request)
        min_timeout = int(body.get("min_timeout_sec") or 480)
        run = orch.resume_run(run_id, min_timeout_sec=min_timeout)
        return JSONResponse({"run": run.model_dump(mode="json")})

    async def api_rerun_node(request: Request) -> Response:
        if err := _authorized(request):
            return err
        run_id = request.path_params["run_id"]
        node_id = request.path_params["node_id"]
        body = await _json_body(request)
        att = await asyncio.to_thread(
            orch.rerun_node,
            run_id,
            node_id,
            body.get("prompt_override"),
            body.get("model"),
            body.get("effort"),
            body.get("agent"),
        )
        return JSONResponse({"attempt": att.model_dump(mode="json")})

    async def api_resolve_gate(request: Request) -> Response:
        if err := _authorized(request):
            return err
        run_id = request.path_params["run_id"]
        node_id = request.path_params["node_id"]
        body = await _json_body(request)
        res = orch.resolve_gate(run_id, node_id, str(body.get("action", "approve")), str(body.get("comment", "")))
        return JSONResponse(res)

    async def api_extend_run(request: Request) -> Response:
        if err := _authorized(request):
            return err
        run_id = request.path_params["run_id"]
        body = await _json_body(request)
        run = orch.extend_run(
            run_id=run_id,
            from_artifact_id=str(body["from_artifact_id"]),
            title=str(body.get("title", "延伸阶段")),
            agent=str(body.get("agent", "codex")),
            prompt=str(body.get("prompt", "")),
            kind=str(body.get("kind", "agent_exec")),
            model=body.get("model") or None,
            effort=str(body.get("effort", "high")),
            isolation=str(body.get("isolation", "readonly")),
        )
        return JSONResponse({"run": run.model_dump(mode="json")})

    async def api_save_run_as_workflow(request: Request) -> Response:
        if err := _authorized(request):
            return err
        run_id = request.path_params["run_id"]
        body = await _json_body(request)
        spec, view = orch.save_run_as_workflow(
            run_id, str(body.get("name", "自定义协同模板")), str(body.get("description", ""))
        )
        return JSONResponse({"spec": spec.model_dump(mode="json"), "view": view.model_dump(mode="json")})

    async def api_export_markdown(request: Request) -> Response:
        if err := _authorized(request):
            return err
        run_id = request.path_params["run_id"]
        return JSONResponse({"markdown": orch.export_markdown(run_id)})

    # ---------- Artifacts & Git Snapshot / Rollback / Apply ----------
    async def api_artifact_diff(request: Request) -> Response:
        if err := _authorized(request):
            return err
        art = hub_store.get_artifact(request.path_params["artifact_id"])
        if not art:
            return JSONResponse({"error": "Artifact not found"}, status_code=404)
        diff_text = art.content_preview
        if art.content_path and Path(art.content_path).exists():
            raw = Path(art.content_path).read_text(encoding="utf-8", errors="replace")
            diff_text = raw[:65536]
        return JSONResponse({"diff_text": diff_text, "truncated": art.truncated, "files": art.changed_files})

    async def api_snapshot_artifact(request: Request) -> Response:
        if err := _authorized(request):
            return err
        art = hub_store.get_artifact(request.path_params["artifact_id"])
        if not art:
            return JSONResponse({"error": "Artifact not found"}, status_code=404)
        if art.git_repo_root and art.commit_sha:
            ref = orch.git.promote_milestone(art.git_repo_root, art.run_id, f"manual-{art.seq}", art.commit_sha)
            updated = art.model_copy(update={"is_milestone": True, "milestone_ref": ref})
            hub_store.save_artifact(updated)
            orch.emit("artifact_created", {"artifact": updated.model_dump(mode="json")}, run_id=art.run_id)
            return JSONResponse({"artifact": updated.model_dump(mode="json")})
        return JSONResponse({"artifact": art.model_dump(mode="json")})

    async def api_rollback_artifact(request: Request) -> Response:
        if err := _authorized(request):
            return err
        body = await _json_body(request)
        new_run = orch.rollback_from_artifact(
            request.path_params["artifact_id"], body.get("prompt"), body.get("agent")
        )
        return JSONResponse({"run": new_run.model_dump(mode="json")})

    async def api_apply_artifact(request: Request) -> Response:
        if err := _authorized(request):
            return err
        art = hub_store.get_artifact(request.path_params["artifact_id"])
        if not art or not art.git_repo_root or not art.commit_sha:
            return JSONResponse({"error": "该产物没有可合入的 Git 快照"}, status_code=400)
        try:
            res = await asyncio.to_thread(
                orch.git.apply_snapshot_to_repo, art.git_repo_root, art.run_id, art.commit_sha, art.title
            )
            run = hub_store.update_run(
                art.run_id,
                status="applied",
                pre_apply_ref=res["pre_apply_ref"],
                pre_apply_sha=res["pre_apply_sha"],
                applied_commit_sha=res["applied_commit_sha"],
            )
            orch.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=art.run_id)
            return JSONResponse({"run": run.model_dump(mode="json"), **res})
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)

    async def api_revert_apply(request: Request) -> Response:
        if err := _authorized(request):
            return err
        run = hub_store.get_run(request.path_params["run_id"])
        if not run or not run.applied_commit_sha:
            return JSONResponse({"error": "该运行尚未合入主仓库"}, status_code=400)
        repo_root = orch.git.is_git_repo(run.cwd)
        if not repo_root:
            return JSONResponse({"error": "工作目录不是 Git 仓库"}, status_code=400)
        try:
            res = await asyncio.to_thread(orch.git.revert_applied_commit, repo_root, run.applied_commit_sha)
            run = hub_store.update_run(run.id, status="rolled_back")
            orch.emit("run_updated", {"run": run.model_dump(mode="json")}, run_id=run.id)
            return JSONResponse({"run": run.model_dump(mode="json"), **res})
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)

    async def api_cleanup_worktrees(request: Request) -> Response:
        if err := _authorized(request):
            return err
        cleaned = await asyncio.to_thread(orch.git.cleanup_expired_worktrees, hub_store)
        return JSONResponse({"cleaned": cleaned})

    # ---------- RAG & Memory ----------
    async def api_search_rag(request: Request) -> Response:
        if err := _authorized(request):
            return err
        body = await _json_body(request)
        hits = await asyncio.to_thread(
            orch.rag.hybrid_search,
            query=str(body.get("query", "")),
            cwd=body.get("cwd"),
            sources=body.get("sources"),
            top_k=int(body.get("top_k", 6)),
        )
        return JSONResponse({"hits": [h.model_dump(mode="json") for h in hits]})

    async def api_memory_search(request: Request) -> Response:
        if err := _authorized(request):
            return err
        q = request.query_params.get("q", "")
        hits = await asyncio.to_thread(orch.rag.hybrid_search, query=q, sources=["basic-memory"], top_k=8)
        return JSONResponse({"hits": [h.model_dump(mode="json") for h in hits]})

    async def api_write_memory_note(request: Request) -> Response:
        if err := _authorized(request):
            return err
        body = await _json_body(request)
        path = await asyncio.to_thread(
            orch.rag.write_memory_note,
            title=str(body.get("title", "协同笔记")),
            content=str(body.get("content", "")),
            folder=str(body.get("folder", "ai-hub-notes")),
            tags=body.get("tags"),
        )
        return JSONResponse({"path": path})

    # ---------- SSE ----------
    async def api_events(request: Request) -> Response:
        if err := _authorized(request):
            return err
        last_seq = int(request.query_params.get("last_seq") or request.headers.get("last-event-id") or 0)
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=1024)
        orch.register_sse(loop, q)

        async def event_gen():
            try:
                for ev in hub_store.list_events_after(last_seq):
                    yield {
                        "id": str(ev["seq"]),
                        "event": ev["event_type"],
                        "data": json.dumps(ev, ensure_ascii=False),
                    }
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield {
                            "id": str(ev["seq"]),
                            "event": ev["event_type"],
                            "data": json.dumps(ev, ensure_ascii=False),
                        }
                    except asyncio.TimeoutError:
                        yield {"event": "heartbeat", "data": json.dumps({"ts": time.time()})}
            finally:
                orch.unregister_sse(loop, q)

        return EventSourceResponse(event_gen())

    # ---------- Static SPA ----------
    async def serve_index(request: Request) -> Response:
        index = WEB_DIST_DIR / "index.html"
        if index.exists():
            return FileResponse(index)
        return JSONResponse({"status": "daemon_ready", "message": "Frontend not built yet."})

    routes: list[Any] = [
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/workflows", api_list_workflows, methods=["GET"]),
        Route("/api/workflows", api_save_workflow, methods=["POST"]),
        Route("/api/workflows/{graph_id}", api_delete_workflow, methods=["DELETE"]),
        Route("/api/workflows/validate", api_validate_workflow, methods=["POST"]),
        Route("/api/workflows/{graph_id}/view", api_save_view, methods=["PUT"]),
        Route("/api/jev/preview", api_jev_preview, methods=["POST"]),
        Route("/api/runs", api_list_runs, methods=["GET"]),
        Route("/api/runs", api_dispatch_run, methods=["POST"]),
        Route("/api/mcp/run-sync", api_mcp_run_sync, methods=["POST"]),
        Route("/api/runs/{run_id}", api_get_run, methods=["GET"]),
        Route("/api/runs/{run_id}/cancel", api_cancel_run, methods=["POST"]),
        Route("/api/runs/{run_id}/resume", api_resume_run, methods=["POST"]),
        Route("/api/runs/{run_id}/nodes/{node_id}/rerun", api_rerun_node, methods=["POST"]),
        Route("/api/runs/{run_id}/gates/{node_id}", api_resolve_gate, methods=["POST"]),
        Route("/api/runs/{run_id}/extend", api_extend_run, methods=["POST"]),
        Route("/api/runs/{run_id}/save-as-workflow", api_save_run_as_workflow, methods=["POST"]),
        Route("/api/runs/{run_id}/export-markdown", api_export_markdown, methods=["GET"]),
        Route("/api/runs/{run_id}/revert-apply", api_revert_apply, methods=["POST"]),
        Route("/api/artifacts/{artifact_id}/diff", api_artifact_diff, methods=["GET"]),
        Route("/api/artifacts/{artifact_id}/snapshot", api_snapshot_artifact, methods=["POST"]),
        Route("/api/artifacts/{artifact_id}/rollback", api_rollback_artifact, methods=["POST"]),
        Route("/api/artifacts/{artifact_id}/apply", api_apply_artifact, methods=["POST"]),
        Route("/api/worktrees/cleanup", api_cleanup_worktrees, methods=["POST"]),
        Route("/api/search/rag", api_search_rag, methods=["POST"]),
        Route("/api/memory/search", api_memory_search, methods=["GET"]),
        Route("/api/memory/notes", api_write_memory_note, methods=["POST"]),
        Route("/api/events", api_events, methods=["GET"]),
        Route("/", serve_index, methods=["GET"]),
    ]
    if (WEB_DIST_DIR / "assets").exists():
        routes.append(Mount("/assets", app=StaticFiles(directory=str(WEB_DIST_DIR / "assets")), name="assets"))

    app = Starlette(routes=routes)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1", "http://localhost"],
        allow_origin_regex=r"^http://(127\.0\.0\.1|localhost)(:\d+)?$",
        allow_methods=["*"],
        allow_headers=["*"],
    )
    return app, orch, session_token


def write_daemon_info(port: int, token: str) -> None:
    ensure_runtime_dirs()
    payload = {"pid": os.getpid(), "host": "127.0.0.1", "port": port, "token": token}
    DAEMON_INFO_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.chmod(DAEMON_INFO_FILE, 0o600)


def run_daemon(port: int = 8765) -> None:
    app, _, token = create_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    orig_startup = server.startup

    async def _startup(sockets=None):
        await orig_startup(sockets=sockets)
        bound_port = port
        if server.servers:
            for srv in server.servers:
                for sock in srv.sockets:
                    bound_port = sock.getsockname()[1]
                    break
        write_daemon_info(bound_port, token)

    server.startup = _startup  # type: ignore[method-assign]
    server.run()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="AI Hub Orchestrator Daemon")
    parser.add_argument("--port", type=int, default=int(os.environ.get("AI_HUB_DAEMON_PORT", "8765")))
    args = parser.parse_args()
    run_daemon(port=args.port)
