"""Unit & integration tests for HubStore, GitSnapshotManager, JevRouter, and RagMemoryService."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

from core import git_snapshot as gs_mod  # noqa: E402
from core.jev_router import JevRouter  # noqa: E402
from core.rag_memory import BasicMemoryProvider, RagMemoryService, RepoCodeSearchProvider  # noqa: E402
from core.schema import ArtifactCell, NodeAttempt, Run  # noqa: E402
from core.store import HubStore  # noqa: E402


class CoreLayerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="aihub-test-"))
        self.store = HubStore(self.tmp / "hub.db")

    def tearDown(self) -> None:
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_store_presets_events_and_interrupted_recovery(self) -> None:
        graphs = self.store.list_graphs()
        ids = {g.id for g, _ in graphs}
        self.assertIn("preset-safe-delivery", ids)
        self.assertIn("preset-model-compare", ids)

        spec, _ = graphs[0]
        run = Run(
            id="run-1",
            graph_id=spec.id,
            spec_hash=spec.spec_hash(),
            title="Test Run",
            task_text="Verify store",
            cwd=str(self.tmp),
            status="running",
            spec_snapshot=spec,
        )
        self.store.save_run(run)
        att = NodeAttempt(id="att-1", run_id="run-1", node_id=spec.nodes[0].id, status="running", agent="codex")
        self.store.save_node_attempt(att)

        e1 = self.store.append_event("log_line", {"text": "hello"}, run_id="run-1")
        e2 = self.store.append_event("run_updated", {"status": "running"}, run_id="run-1")
        self.assertGreater(e2["seq"], e1["seq"])
        replay = self.store.list_events_after(e1["seq"], run_id="run-1")
        self.assertEqual(len(replay), 1)
        self.assertEqual(replay[0]["event_type"], "run_updated")

        recovered = self.store.mark_stale_running_interrupted()
        self.assertEqual(recovered, 2)
        self.assertEqual(self.store.get_run("run-1").status, "interrupted")
        self.assertEqual(self.store.get_node_attempt("att-1").status, "interrupted")

    def test_git_snapshot_untracked_rollback_apply_and_revert(self) -> None:
        repo = self.tmp / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@local"], check=True)
        (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

        wt_root = self.tmp / "worktrees"
        art_root = self.tmp / "artifacts"
        with mock.patch.object(gs_mod, "WORKTREES_DIR", wt_root), mock.patch.object(gs_mod, "ARTIFACTS_DIR", art_root):
            mgr = gs_mod.GitSnapshotManager()
            self.assertEqual(Path(mgr.is_git_repo(repo)).resolve(), repo.resolve())

            wt_info = mgr.create_worktree("r1", "a1", str(repo))
            wt_path = Path(wt_info["worktree_path"])
            (wt_path / "app.py").write_text("print('v2')\n", encoding="utf-8")
            (wt_path / "new_feature.py").write_text("def added():\n    return 42\n", encoding="utf-8")

            snap = mgr.capture_artifact_snapshot(wt_path, str(repo), "r1", 1, "Stage 1 snapshot")
            self.assertIsNotNone(snap["commit_sha"])
            changed_paths = {item["path"]: item["status"] for item in snap["changed_files"]}
            self.assertIn("app.py", changed_paths)
            self.assertIn("new_feature.py", changed_paths)
            self.assertIn("def added()", snap["diff_preview"])

            # Rollback into a new worktree from snapshot_sha
            wt2_info = mgr.rollback_to_snapshot(str(repo), snap["commit_sha"], "r2", "a2")
            wt2_path = Path(wt2_info["worktree_path"])
            self.assertTrue((wt2_path / "new_feature.py").exists())

            # Dirty main repo must reject apply cleanly without touching user work
            (repo / "dirty.txt").write_text("unsaved", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                mgr.apply_snapshot_to_repo(str(repo), "r1", snap["commit_sha"])
            (repo / "dirty.txt").unlink()

            # Clean main repo applies and reverts cleanly
            applied = mgr.apply_snapshot_to_repo(str(repo), "r1", snap["commit_sha"], "Apply r1")
            self.assertTrue((repo / "new_feature.py").exists())
            self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "print('v2')\n")

            reverted = mgr.revert_applied_commit(str(repo), applied["applied_commit_sha"])
            self.assertIsNotNone(reverted["reverted_sha"])
            self.assertFalse((repo / "new_feature.py").exists())
            self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "print('v1')\n")

    def test_jev_router_fallback_chain_and_cache(self) -> None:
        router = JevRouter(self.store)
        with mock.patch("core.jev_router.get_jev_config", return_value=("", "http://invalid", "jev")), mock.patch(
            "core.jev_router._tokenplan_decision_route", return_value=None
        ):
            res = router.decide("请做一次前端 React 架构重构", caller="test")
            self.assertTrue(res["fallback_used"])
            self.assertEqual(res["target_agent"], "claude")
            res2 = router.decide("请做一次前端 React 架构重构", caller="test")
            self.assertTrue(res2.get("cached"))

    def test_rag_hybrid_search_and_note_write(self) -> None:
        mem_dir = self.tmp / "mem"
        repo_dir = self.tmp / "code"
        repo_dir.mkdir()
        (repo_dir / "router.py").write_text("def route_task():\n    return 'jev_decide'\n", encoding="utf-8")

        provider = BasicMemoryProvider(mem_dir)
        provider.write_note("JEV 路由决策记录", "使用 jev_decide 阈值 0.45 并配合 worktree 隔离。")
        rag = RagMemoryService(providers=[provider, RepoCodeSearchProvider()])
        hits = rag.hybrid_search("jev_decide", cwd=str(repo_dir), sources=["basic-memory", "repo"], top_k=5)
        sources = {h.source for h in hits}
        self.assertEqual(sources, {"basic-memory", "repo"})


if __name__ == "__main__":
    unittest.main()
