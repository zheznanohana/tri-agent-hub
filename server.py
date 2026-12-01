"""Thin MCP bridge that ensures the single-owner AI Hub Daemon is running and routes CLI/graph calls."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

from core.config import (
    AGY_BIN,
    BRIDGE_DIR,
    CHILD_MCP_CONFIG,
    CLAUDE_BIN,
    CODEX_BIN,
    DAEMON_INFO_FILE,
    ensure_runtime_dirs,
    get_jev_config,
)
from core.schema import GraphSpec, validate_graph_spec
from core.store import HubStore

mcp = MCPServer("tri-agent-bridge")
VENV_PYTHON = str(BRIDGE_DIR / ".venv" / "bin" / "python")


def _is_child_process() -> bool:
    return os.environ.get("TRI_AGENT_CHILD") == "1"


def _guard_recursion() -> str | None:
    if _is_child_process():
        return (
            "Blocked: recursion guard active (TRI_AGENT_CHILD=1). "
            "Sub-agents cannot delegate further through tri-agent-bridge."
        )
    return None


def _http_json(
    host: str,
    port: int,
    token: str,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    timeout: int = 12,
) -> dict[str, Any]:
    url = f"http://{host}:{port}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-AI-Hub-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ensure_daemon(timeout_sec: int = 12) -> tuple[str, int, str]:
    """Return (host, port, token) of running daemon, auto-spawning it cleanly if needed."""
    ensure_runtime_dirs()
    if DAEMON_INFO_FILE.exists():
        try:
            info = json.loads(DAEMON_INFO_FILE.read_text(encoding="utf-8"))
            host = info.get("host", "127.0.0.1")
            port = int(info["port"])
            token = str(info["token"])
            _http_json(host, port, token, "GET", "/api/health", timeout=2)
            return host, port, token
        except Exception:
            pass

    py_bin = VENV_PYTHON if Path(VENV_PYTHON).exists() else sys.executable
    env = os.environ.copy()
    env["PYTHONPATH"] = str(BRIDGE_DIR)
    subprocess.Popen(
        [py_bin, str(BRIDGE_DIR / "daemon.py"), "--port", "8765"],
        cwd=str(BRIDGE_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if DAEMON_INFO_FILE.exists():
            try:
                info = json.loads(DAEMON_INFO_FILE.read_text(encoding="utf-8"))
                host = info.get("host", "127.0.0.1")
                port = int(info["port"])
                token = str(info["token"])
                _http_json(host, port, token, "GET", "/api/health", timeout=2)
                return host, port, token
            except Exception:
                pass
        time.sleep(0.2)
    raise RuntimeError("无法启动 AI Hub Daemon，请检查 ~/.ai-hub/tri-agent-bridge/daemon.py。")


def _format_run_output(detail: dict[str, Any]) -> str:
    run = detail["run"]
    attempts = detail.get("attempts", [])
    artifacts = detail.get("artifacts", [])
    last_att = attempts[-1] if attempts else {}
    out = last_att.get("output_text") or last_att.get("error_message") or "(无输出)"
    header = json.dumps(
        {
            "run_id": run["id"],
            "status": run["status"],
            "agent": last_att.get("agent"),
            "model": last_att.get("model") or "default",
            "effort": last_att.get("effort"),
            "fallback_used": last_att.get("fallback_used", False),
            "artifacts": len(artifacts),
        },
        ensure_ascii=False,
    )
    if run.get("status") == "waiting_gate":
        return f"[AI Hub Run {header}]\n任务已暂停在人工审批门禁，请在控制台审阅 Diff 或调用 resolve_gate。\n\n{out}"
    return f"[AI Hub Run {header}]\n\n{out}"


@mcp.tool()
def list_agents() -> str:
    """Inspect available local CLIs (claude, codex, agy), JEV status, recursion guard, and Daemon status."""
    _, base_url, model = get_jev_config()
    api_key, _, _ = get_jev_config()
    daemon_info = None
    if DAEMON_INFO_FILE.exists():
        try:
            raw = json.loads(DAEMON_INFO_FILE.read_text(encoding="utf-8"))
            daemon_info = {"pid": raw.get("pid"), "host": raw.get("host"), "port": raw.get("port")}
        except Exception:
            pass
    info = {
        "recursion_guard_active": _is_child_process(),
        "jev": {"configured": bool(api_key), "base_url": base_url, "model": model},
        "binaries": {
            "claude": {"path": CLAUDE_BIN, "exists": Path(CLAUDE_BIN).exists()},
            "codex": {"path": CODEX_BIN, "exists": Path(CODEX_BIN).exists()},
            "agy": {"path": AGY_BIN, "exists": Path(AGY_BIN).exists()},
        },
        "child_mcp_config": str(CHILD_MCP_CONFIG),
        "daemon": daemon_info,
    }
    return json.dumps(info, ensure_ascii=False, indent=2)


@mcp.tool()
def jev_decide(task: str, context: str = "", caller: str = "unknown") -> str:
    """Use TypeSafe JEV (with TokenPlan/rule fallback) via Daemon to decide routing and cache result."""
    host, port, token = ensure_daemon()
    res = _http_json(host, port, token, "POST", "/api/jev/preview", {"task": task, "context": context})
    return json.dumps(res, ensure_ascii=False, indent=2)


@mcp.tool()
def auto_dispatch(
    task: str,
    cwd: str | None = None,
    context: str = "",
    caller: str = "unknown",
    allow_write: bool = False,
    dry_run: bool = False,
    timeout_sec: int = 180,
) -> str:
    """Auto-decision mode: consult JEV, register visible Run in Daemon, and dispatch to winning specialist CLI."""
    if blocked := _guard_recursion():
        return blocked
    host, port, token = ensure_daemon()
    decision = _http_json(host, port, token, "POST", "/api/jev/preview", {"task": task, "context": context})
    if dry_run or not decision.get("should_delegate", True):
        return json.dumps(
            {
                "status": "dry_run" if dry_run else "handle_directly",
                "effective_mode": "worktree" if (allow_write and decision.get("recommended_mode") == "worktree") else "readonly",
                "decision": decision,
            },
            ensure_ascii=False,
            indent=2,
        )
    mode = "worktree" if (allow_write and decision.get("recommended_mode") == "worktree") else "readonly"
    full_prompt = f"{task}\n\n[Shared Context]\n{context}" if context else task
    detail = _http_json(
        host,
        port,
        token,
        "POST",
        "/api/mcp/run-sync",
        {
            "task_text": full_prompt,
            "cwd": cwd or os.getcwd(),
            "override_agent": decision.get("target_agent"),
            "override_mode": mode,
            "timeout_sec": timeout_sec,
            "skip_jev": True,
        },
        timeout=timeout_sec + 30,
    )
    return _format_run_output(detail)


def _mcp_direct_call(
    agent: str,
    prompt: str,
    cwd: str | None,
    mode: str,
    model: str | None,
    timeout_sec: int,
) -> str:
    if blocked := _guard_recursion():
        return blocked
    host, port, token = ensure_daemon()
    detail = _http_json(
        host,
        port,
        token,
        "POST",
        "/api/mcp/run-sync",
        {
            "task_text": prompt,
            "cwd": cwd or os.getcwd(),
            "override_agent": agent,
            "override_mode": mode,
            "model": model,
            "timeout_sec": timeout_sec,
            "skip_jev": True,
        },
        timeout=timeout_sec + 30,
    )
    return _format_run_output(detail)


@mcp.tool()
def ask_claude(
    prompt: str,
    cwd: str | None = None,
    mode: Literal["readonly", "worktree"] = "readonly",
    model: str | None = None,
    timeout_sec: int = 180,
) -> str:
    """Delegate a task to Claude Code CLI (visible live in AI Hub Console)."""
    return _mcp_direct_call("claude", prompt, cwd, mode, model, timeout_sec)


@mcp.tool()
def ask_codex(
    prompt: str,
    cwd: str | None = None,
    mode: Literal["readonly", "worktree"] = "readonly",
    model: str | None = None,
    timeout_sec: int = 180,
) -> str:
    """Delegate a task to Codex CLI (visible live in AI Hub Console)."""
    return _mcp_direct_call("codex", prompt, cwd, mode, model, timeout_sec)


@mcp.tool()
def codex_review(
    prompt: str | None = None,
    cwd: str | None = None,
    uncommitted: bool = True,
    base: str | None = None,
    timeout_sec: int = 180,
) -> str:
    """Run Codex review on repository changes (visible live in AI Hub Console)."""
    task = prompt or ("审查未提交的本地代码变更" if uncommitted else f"基于 {base} 审查代码变更")
    return _mcp_direct_call("codex_review", task, cwd, "readonly", None, timeout_sec)


@mcp.tool()
def ask_agy(
    prompt: str,
    cwd: str | None = None,
    mode: Literal["readonly", "worktree"] = "readonly",
    model: str | None = None,
    timeout_sec: int = 180,
) -> str:
    """Delegate a task to Antigravity CLI (visible live in AI Hub Console)."""
    return _mcp_direct_call("agy", prompt, cwd, mode, model, timeout_sec)


# ---------- Mode 2 & Mode 3: Graph execution & Human Gate tools ----------


@mcp.tool()
def list_workflows() -> str:
    """List all validated workflow templates available in AI Hub Console."""
    host, port, token = ensure_daemon()
    res = _http_json(host, port, token, "GET", "/api/workflows")
    summary = [
        {
            "id": g["id"],
            "name": g["name"],
            "description": g["description"],
            "nodes": len(g["nodes"]),
            "scopes": len(g["scopes"]),
        }
        for g in res.get("graphs", [])
    ]
    return json.dumps(summary, ensure_ascii=False, indent=2)


@mcp.tool()
def validate_workflow(workflow_json: str) -> str:
    """Validate a GraphSpec JSON string against port contracts, DAG acyclicity, and ScopeBand rules."""
    spec = GraphSpec.model_validate_json(workflow_json)
    errs = validate_graph_spec(spec)
    return json.dumps({"valid": not errs, "errors": errs, "spec_hash": spec.spec_hash()}, ensure_ascii=False, indent=2)


@mcp.tool()
def run_workflow(
    workflow_id: str,
    task: str,
    cwd: str | None = None,
    wait: bool = False,
    timeout_sec: int = 240,
) -> str:
    """Execute a saved visual workflow graph by ID (Mode 2) and stream progress to AI Hub Console."""
    if blocked := _guard_recursion():
        return blocked
    host, port, token = ensure_daemon()
    if wait:
        detail = _http_json(
            host,
            port,
            token,
            "POST",
            "/api/mcp/run-sync",
            {"graph_id": workflow_id, "task_text": task, "cwd": cwd or os.getcwd(), "timeout_sec": timeout_sec},
            timeout=timeout_sec + 30,
        )
        return _format_run_output(detail)
    res = _http_json(
        host,
        port,
        token,
        "POST",
        "/api/runs",
        {"graph_id": workflow_id, "task_text": task, "cwd": cwd or os.getcwd(), "entry_mode": "workflow_graph"},
    )
    return json.dumps({"started": True, "run": res["run"]}, ensure_ascii=False, indent=2)


@mcp.tool()
def get_run_status(run_id: str) -> str:
    """Inspect current status, attempts, artifacts, and scope gate checks of a run."""
    host, port, token = ensure_daemon()
    detail = _http_json(host, port, token, "GET", f"/api/runs/{run_id}")
    return json.dumps(
        {
            "run": {
                "id": detail["run"]["id"],
                "status": detail["run"]["status"],
                "active_node_id": detail["run"].get("active_node_id"),
            },
            "attempts": [
                {"node_id": a["node_id"], "status": a["status"], "agent": a["agent"], "effort": a["effort"]}
                for a in detail.get("attempts", [])
            ],
            "artifacts": [
                {"id": ar["id"], "title": ar["title"], "snapshot_ref": ar.get("git_snapshot_ref")}
                for ar in detail.get("artifacts", [])
            ],
            "scope_results": detail.get("scope_results", {}),
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def resolve_gate(run_id: str, node_id: str, action: Literal["approve", "reject"], comment: str = "") -> str:
    """Approve or reject a paused human_gate node from CLI/MCP."""
    host, port, token = ensure_daemon()
    res = _http_json(
        host,
        port,
        token,
        "POST",
        f"/api/runs/{run_id}/gates/{node_id}",
        {"action": action, "comment": comment},
    )
    return json.dumps(res, ensure_ascii=False, indent=2)


@mcp.tool()
def extend_run(
    run_id: str,
    from_artifact_id: str,
    title: str,
    agent: str,
    prompt: str,
    isolation: Literal["readonly", "worktree"] = "readonly",
    effort: str = "high",
) -> str:
    """Extend a run from an existing artifact checkpoint with a new stage."""
    if blocked := _guard_recursion():
        return blocked
    host, port, token = ensure_daemon()
    res = _http_json(
        host,
        port,
        token,
        "POST",
        f"/api/runs/{run_id}/extend",
        {
            "from_artifact_id": from_artifact_id,
            "title": title,
            "agent": agent,
            "prompt": prompt,
            "isolation": isolation,
            "effort": effort,
        },
    )
    return json.dumps(res, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    mcp.run(transport="stdio")
