"""Integration tests for Daemon API/Security, Orchestrator lifecycle, Gate, Extend, Runners, and MCP guard."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import core.git_snapshot as gs_mod  # noqa: E402
import core.orchestrator as orch_mod  # noqa: E402
from core.runners import CancelController, RunResult, _extract_text_from_line, is_quota_or_rate_error, run_agent_streaming  # noqa: E402
from core.schema import EdgeSpec, GraphSpec, ModelSpec, NodeInstance, PromptConfig, ScopeBand, validate_graph_spec  # noqa: E402
from core.store import HubStore  # noqa: E402
import daemon as daemon_mod  # noqa: E402
import server as mcp_server  # noqa: E402


class DaemonAndOrchestratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="aihub-e2e-"))
        self.store = HubStore(self.tmp / "hub.db")
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", str(self.repo)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Tester"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "test@local"], check=True)
        (self.repo / "main.py").write_text("print('init')\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "main.py"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-m", "init"], check=True, capture_output=True)

    def tearDown(self) -> None:
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_schema_rejects_cycles_and_invalid_ports_and_scope_violation(self) -> None:
        cyclic = GraphSpec(
            id="bad-cyc",
            name="Cyclic",
            nodes=[
                NodeInstance(id="a", kind="planner", title="A"),
                NodeInstance(id="b", kind="planner", title="B"),
            ],
            edges=[
                EdgeSpec(id="e1", source_node="a", target_node="b"),
                EdgeSpec(id="e2", source_node="b", target_node="a"),
            ],
        )
        errs = validate_graph_spec(cyclic)
        self.assertTrue(any("环路" in e for e in errs))

        bad_port = GraphSpec(
            id="bad-port",
            name="Bad Port",
            nodes=[
                NodeInstance(id="a", kind="agent_exec", title="A"),
                NodeInstance(id="b", kind="planner", title="B"),
            ],
            edges=[EdgeSpec(id="e1", source_node="a", source_port="stream", target_node="b", target_port="in")],
        )
        errs2 = validate_graph_spec(bad_port)
        self.assertTrue(any("端口类型不兼容" in e for e in errs2))

        bad_scope = GraphSpec(
            id="bad-scope",
            name="Bad Scope",
            nodes=[NodeInstance(id="w", kind="agent_exec", title="Write", isolation="worktree")],
            edges=[],
            scopes=[
                ScopeBand(
                    id="s1",
                    title="Readonly Only",
                    from_id="w",
                    to_id="w",
                    node_ids=["w"],
                    max_isolation="readonly",
                )
            ],
        )
        errs3 = validate_graph_spec(bad_scope)
        self.assertTrue(any("readonly" in e for e in errs3))

    def test_daemon_auth_and_full_delivery_gate_extend_apply_revert(self) -> None:
        wt_root = self.tmp / "worktrees"
        art_root = self.tmp / "artifacts"
        log_root = self.tmp / "logs"

        def fake_runner(
            agent,
            prompt,
            cwd,
            isolation="readonly",
            model=None,
            effort="high",
            timeout_sec=180,
            on_line=None,
            cancel_ctrl=None,
            enable_fallback=True,
            log_file=None,
        ):
            if on_line:
                on_line("stdout", f"[{agent}] running in {cwd}\n")
            if isolation == "worktree" and agent == "codex":
                (Path(cwd) / "feature.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
            return RunResult(
                exit_code=0,
                output_text=f"{agent} completed successfully.",
                error_message=None,
                agent_used=agent,
                model_used=model or "test-model",
                effort_used=effort,
                duration_ms=25,
            )

        with (
            mock.patch.object(gs_mod, "WORKTREES_DIR", wt_root),
            mock.patch.object(gs_mod, "ARTIFACTS_DIR", art_root),
            mock.patch.object(orch_mod, "LOGS_DIR", log_root),
            mock.patch.object(orch_mod, "run_agent_streaming", side_effect=fake_runner),
            mock.patch("core.jev_router.get_jev_config", return_value=("", "http://127.0.0.1:0", "jev")),
            mock.patch("core.jev_router._tokenplan_decision_route", return_value=None),
        ):
            app, orch, token = daemon_mod.create_app(store=self.store, token="secret-test-token")
            client = TestClient(app)

            # Security checks
            self.assertEqual(client.get("/api/health").status_code, 403)
            self.assertEqual(
                client.get(
                    "/api/health",
                    headers={"X-AI-Hub-Token": "secret-test-token", "Origin": "https://evil.example"},
                ).status_code,
                403,
            )

            headers = {"X-AI-Hub-Token": "secret-test-token", "Origin": "http://127.0.0.1:8765"}
            h_res = client.get("/api/health", headers=headers)
            self.assertEqual(h_res.status_code, 200)
            self.assertIn("codex", h_res.json()["model_catalog"])

            # Start preset-safe-delivery (reaches human_gate and pauses)
            d_res = client.post(
                "/api/runs",
                headers=headers,
                json={"graph_id": "preset-safe-delivery", "task_text": "新增 feature.py", "cwd": str(self.repo)},
            )
            self.assertEqual(d_res.status_code, 200)
            run_id = d_res.json()["run"]["id"]

            deadline = time.monotonic() + 8.0
            detail = None
            while time.monotonic() < deadline:
                detail = client.get(f"/api/runs/{run_id}", headers=headers).json()
                if detail["run"]["status"] == "waiting_gate":
                    break
                time.sleep(0.05)
            self.assertIsNotNone(detail)
            self.assertEqual(detail["run"]["status"], "waiting_gate")

            # Approve gate
            g_res = client.post(
                f"/api/runs/{run_id}/gates/p2-gate",
                headers=headers,
                json={"action": "approve", "comment": "代码干净，同意放行"},
            )
            self.assertEqual(g_res.status_code, 200)

            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                detail = client.get(f"/api/runs/{run_id}", headers=headers).json()
                if detail["run"]["status"] == "succeeded":
                    break
                time.sleep(0.05)
            self.assertEqual(detail["run"]["status"], "succeeded")

            # Verify milestone & worktree diff artifact exists
            diff_arts = [a for a in detail["artifacts"] if a["commit_sha"]]
            self.assertTrue(len(diff_arts) >= 1)
            art_id = diff_arts[0]["id"]
            diff_res = client.get(f"/api/artifacts/{art_id}/diff", headers=headers)
            self.assertEqual(diff_res.status_code, 200)
            self.assertIn("def hello()", diff_res.json()["diff_text"])

            # Apply snapshot -> verify repo file -> revert -> verify reverted
            app_res = client.post(f"/api/artifacts/{art_id}/apply", headers=headers)
            self.assertEqual(app_res.status_code, 200)
            self.assertTrue((self.repo / "feature.py").exists())

            rev_res = client.post(f"/api/runs/{run_id}/revert-apply", headers=headers)
            self.assertEqual(rev_res.status_code, 200)
            self.assertFalse((self.repo / "feature.py").exists())

            # Extend run from artifact
            ext_res = client.post(
                f"/api/runs/{run_id}/extend",
                headers=headers,
                json={
                    "from_artifact_id": art_id,
                    "title": "延伸补充审查",
                    "agent": "claude",
                    "effort": "high",
                    "isolation": "readonly",
                    "prompt": "再复核一遍。",
                },
            )
            self.assertEqual(ext_res.status_code, 200)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                detail = client.get(f"/api/runs/{run_id}", headers=headers).json()
                if detail["run"]["status"] == "succeeded" and len(detail["attempts"]) >= 7:
                    break
                time.sleep(0.05)
            self.assertEqual(detail["run"]["status"], "succeeded")

            # Export markdown & save as template
            md_res = client.get(f"/api/runs/{run_id}/export-markdown", headers=headers)
            self.assertEqual(md_res.status_code, 200)
            self.assertIn("协同复盘报告", md_res.json()["markdown"])

            tpl_res = client.post(
                f"/api/runs/{run_id}/save-as-workflow",
                headers=headers,
                json={"name": "我的延伸模板"},
            )
            self.assertEqual(tpl_res.status_code, 200)

    def test_runners_jsonl_parser_cancel_and_fallback(self) -> None:
        # Heterogeneous JSONL parsing + raw fallback
        disp1, ext1 = _extract_text_from_line("claude", '{"type":"content_block_delta","delta":{"type":"text_delta","text":"你好"}}')
        self.assertEqual((disp1, ext1), ("你好", "你好"))
        disp2, ext2 = _extract_text_from_line("codex", '{"type":"item.completed","item":{"type":"agent_message","text":"完成"}}')
        self.assertEqual((disp2, ext2), ("完成", "完成"))
        disp3, ext3 = _extract_text_from_line("codex", "plain raw stderr line")
        self.assertEqual((disp3, ext3), ("plain raw stderr line", None))

        self.assertTrue(is_quota_or_rate_error("HTTP 429 rate limit exceeded", 1))
        self.assertFalse(is_quota_or_rate_error("all tests passed", 0))

        # Process group cancel
        ctrl = CancelController()
        def _delayed_cancel():
            time.sleep(0.25)
            ctrl.cancel()

        import threading
        t = threading.Thread(target=_delayed_cancel, daemon=True)
        t.start()
        with mock.patch(
            "core.runners.build_cli_command",
            return_value=[sys.executable, "-c", "import time; time.sleep(10)"],
        ):
            res = run_agent_streaming("codex", "noop", self.tmp, cancel_ctrl=ctrl, enable_fallback=False)
        self.assertEqual(res.exit_code, 130)

        # Quota fallback chain: codex -> tokenplan
        calls: list[str] = []

        def fake_build(agent, prompt, isolation, model, effort, out_file=None):
            calls.append(agent)
            if agent == "codex":
                return [sys.executable, "-c", "import sys; sys.stderr.write('429 quota exceeded\\n'); sys.exit(1)"]
            return [sys.executable, "-c", "print('deepseek fallback ok')"]

        with mock.patch("core.runners.build_cli_command", side_effect=fake_build):
            res2 = run_agent_streaming("codex", "test fallback", self.tmp, enable_fallback=True)
        self.assertEqual(res2.exit_code, 0)
        self.assertTrue(res2.fallback_used)
        self.assertEqual(res2.fallback_from, "codex")
        self.assertIn("deepseek fallback ok", res2.output_text)

    def test_mcp_recursion_guard_blocks_nested_delegation(self) -> None:
        with mock.patch.dict(os.environ, {"TRI_AGENT_CHILD": "1"}):
            out = mcp_server.ask_codex("should block")
            self.assertIn("Blocked: recursion guard active", out)


if __name__ == "__main__":
    unittest.main()
