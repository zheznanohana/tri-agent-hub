"""Detached worktrees and durable, non-invasive Git artifact snapshots."""
from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from pathlib import Path

from .config import ARTIFACTS_DIR, WORKTREES_DIR


class GitSnapshotManager:
    _locks: dict[str, threading.Lock] = {}
    _locks_guard = threading.Lock()
    _preview_limit = 12 * 1024
    _dirty_message = "主仓库存在未提交改动，拒绝覆盖合入，请先提交或清理工作区"

    @staticmethod
    def _git(cwd, *args, env=None, data=None, check=True):
        result = subprocess.run(
            ["git", "-C", str(cwd), *map(str, args)], input=data,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        )
        if check and result.returncode:
            raise RuntimeError(result.stderr.decode("utf-8", "replace").strip()
                               or f"git {args[0]} failed ({result.returncode})")
        return result

    @staticmethod
    def _component(value: str) -> str:
        if not value or value in (".", "..") or any(c in value for c in "/\\\0"):
            raise ValueError("Expected a single path component")
        return value

    @classmethod
    def _lock(cls, root):
        key = str(Path(root).resolve())
        with cls._locks_guard:
            return cls._locks.setdefault(key, threading.Lock())

    def is_git_repo(self, cwd: str | Path) -> str | None:
        try:
            result = self._git(cwd, "rev-parse", "--show-toplevel", check=False)
        except OSError:
            return None
        if result.returncode:
            return None
        return str(Path(os.fsdecode(result.stdout.rstrip(b"\n"))).resolve())

    def create_worktree(self, run_id: str, attempt_id: str, repo_root: str,
                        start_ref: str = "HEAD") -> dict:
        root = self.is_git_repo(repo_root)
        if root is None:
            raise ValueError("Not a Git repository")
        path = (Path(WORKTREES_DIR) / self._component(run_id)
                / self._component(attempt_id)).resolve()
        sha = self._git(root, "rev-parse", "--verify", "--end-of-options",
                        f"{start_ref}^{{commit}}").stdout.decode().strip()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._git(root, "worktree", "add", "--detach", str(path), sha)
        return {"worktree_path": str(path), "base_sha": sha, "repo_root": root}

    @classmethod
    def _preview(cls, content: bytes) -> dict:
        return {"diff_preview": content[:cls._preview_limit].decode("utf-8", "replace"),
                "truncated": len(content) > cls._preview_limit}

    @staticmethod
    def _excluded(path: bytes) -> bool:
        return any(part in (b".git", b"node_modules", b".venv")
                   for part in path.split(b"/"))

    def _ref(self, root, kind, run_id, suffix):
        ref = f"refs/ai-hub/{kind}/{self._component(run_id)}/{self._component(str(suffix))}"
        self._git(root, "check-ref-format", ref)
        return ref

    def capture_artifact_snapshot(self, worktree_path: str | Path,
                                  repo_root: str | None, run_id: str, seq: int,
                                  title: str, text_content: str = "") -> dict:
        directory = Path(ARTIFACTS_DIR) / self._component(run_id)
        directory.mkdir(parents=True, exist_ok=True)
        root = self.is_git_repo(worktree_path)
        if root is None:
            path = directory / f"artifact-{int(seq)}.md"
            content = text_content.encode("utf-8")
            path.write_bytes(content)
            return {"git_snapshot_ref": None, "commit_sha": None, "base_sha": None,
                    "changed_files": [], "content_path": str(path), **self._preview(content)}

        base = self._git(root, "rev-parse", "HEAD").stdout.decode().strip()
        status = self._git(root, "status", "--porcelain=v1", "-z",
                           "--untracked-files=all").stdout.split(b"\0")
        paths = set()
        index = 0
        while index < len(status):
            entry = status[index]
            index += 1
            if not entry:
                continue
            code, path = entry[:2], entry[3:]
            if not self._excluded(path):
                paths.add(path)
            # Porcelain -z emits destination followed by original for renames/copies.
            if b"R" in code or b"C" in code:
                old = status[index]
                index += 1
                if not self._excluded(old):
                    paths.add(old)

        target = repo_root or root
        ref = self._ref(target, "snapshots", run_id, seq)
        with tempfile.TemporaryDirectory(prefix="ai-hub-index-") as tmp:
            env = os.environ.copy()
            env["GIT_INDEX_FILE"] = str(Path(tmp) / "index")
            env["GIT_LITERAL_PATHSPECS"] = "1"
            self._git(root, "read-tree", base, env=env)
            if paths:
                self._git(root, "add", "-A", "--pathspec-from-file=-",
                          "--pathspec-file-nul", env=env,
                          data=b"\0".join(sorted(paths)) + b"\0")
            tree = self._git(root, "write-tree", env=env).stdout.decode().strip()
            # A tree-to-tree diff includes staged, unstaged, and newly added files.
            content = self._git(root, "diff", "--no-ext-diff", "--no-textconv",
                                "--binary", "--full-index", base, tree, "--").stdout
            env.setdefault("GIT_AUTHOR_NAME", "AI Hub")
            env.setdefault("GIT_AUTHOR_EMAIL", "ai-hub@localhost")
            env.setdefault("GIT_COMMITTER_NAME", "AI Hub")
            env.setdefault("GIT_COMMITTER_EMAIL", "ai-hub@localhost")
            sha = self._git(root, "commit-tree", tree, "-p", base, env=env,
                            data=(title or f"Artifact {seq}").encode("utf-8")).stdout.decode().strip()
        self._git(target, "update-ref", ref, sha)
        path = directory / f"artifact-{int(seq)}.patch"
        path.write_bytes(content)
        changed_raw = self._git(root, "diff", "--name-status", "-z", base, sha, "--").stdout.split(b"\0")
        changed_files: list[dict[str, str]] = []
        ci = 0
        while ci < len(changed_raw):
            st_bytes = changed_raw[ci]
            ci += 1
            if not st_bytes:
                continue
            st = st_bytes.decode("utf-8", "replace")
            if ci >= len(changed_raw):
                break
            fpath = os.fsdecode(changed_raw[ci])
            ci += 1
            if st.startswith(("R", "C")) and ci < len(changed_raw):
                fpath = os.fsdecode(changed_raw[ci])
                ci += 1
            changed_files.append({"path": fpath, "status": st[:1]})
        return {"git_snapshot_ref": ref, "commit_sha": sha, "base_sha": base,
                "changed_files": changed_files,
                "content_path": str(path), **self._preview(content)}

    def promote_milestone(self, repo_root: str, run_id: str, scope_id: str,
                          commit_sha: str) -> str:
        ref = self._ref(repo_root, "milestones", run_id, scope_id)
        sha = self._git(repo_root, "rev-parse", "--verify", "--end-of-options",
                        f"{commit_sha}^{{commit}}").stdout.decode().strip()
        self._git(repo_root, "update-ref", ref, sha)
        return ref

    def rollback_to_snapshot(self, repo_root: str, snapshot_sha: str,
                             new_run_id: str, new_attempt_id: str) -> dict:
        return self.create_worktree(new_run_id, new_attempt_id, repo_root, snapshot_sha)

    def _require_clean(self, root):
        if self._git(root, "status", "--porcelain", "--untracked-files=all").stdout:
            raise RuntimeError(self._dirty_message)

    def apply_snapshot_to_repo(self, repo_root: str, run_id: str, commit_sha: str,
                               message: str = "") -> dict:
        root = self.is_git_repo(repo_root)
        if root is None:
            raise ValueError("Not a Git repository")
        with self._lock(root):
            self._require_clean(root)
            pre = self._git(root, "rev-parse", "HEAD").stdout.decode().strip()
            sha = self._git(root, "rev-parse", "--verify", "--end-of-options",
                            f"{commit_sha}^{{commit}}").stdout.decode().strip()
            ref = f"refs/ai-hub/pre-apply/{self._component(run_id)}"
            self._git(root, "check-ref-format", ref)
            self._git(root, "update-ref", ref, pre)
            try:
                self._git(root, "cherry-pick", "--no-commit", sha)
                self._git(root, "-c", "user.name=AI Hub", "-c",
                          "user.email=ai-hub@localhost", "-c", "core.hooksPath=/dev/null",
                          "commit", "--no-gpg-sign", "--allow-empty", "-m",
                          message or f"Apply AI Hub snapshot {run_id}")
            except RuntimeError:
                self._git(root, "cherry-pick", "--abort", check=False)
                # --no-commit does not always create a sequencer; restore only
                # after our own operation, never to bypass the dirty-worktree guard.
                self._git(root, "reset", "--merge", pre)
                raise
            applied = self._git(root, "rev-parse", "HEAD").stdout.decode().strip()
            return {"applied_commit_sha": applied, "pre_apply_sha": pre, "pre_apply_ref": ref}

    def revert_applied_commit(self, repo_root: str, applied_commit_sha: str) -> dict:
        root = self.is_git_repo(repo_root)
        if root is None:
            raise ValueError("Not a Git repository")
        with self._lock(root):
            self._require_clean(root)
            sha = self._git(root, "rev-parse", "--verify", "--end-of-options",
                            f"{applied_commit_sha}^{{commit}}").stdout.decode().strip()
            try:
                self._git(root, "-c", "user.name=AI Hub", "-c",
                          "user.email=ai-hub@localhost", "-c", "core.hooksPath=/dev/null",
                          "-c", "commit.gpgSign=false", "revert", "--no-edit", sha)
            except RuntimeError:
                self._git(root, "revert", "--abort", check=False)
                raise
            return {"reverted_sha": self._git(root, "rev-parse", "HEAD").stdout.decode().strip()}

    def cleanup_expired_worktrees(self, store, keep_run_ids: set[str] | None = None) -> int:
        keep = keep_run_ids or set()
        active = {"queued", "pending", "running", "cancelling", "waiting", "paused",
                  "deciding", "waiting_gate", "ready"}
        count = 0
        boundary = Path(WORKTREES_DIR).resolve()
        for record in store.list_worktrees():
            run_id = record["run_id"]
            if run_id in keep:
                continue
            run = store.get_run(run_id)
            attempt = store.get_node_attempt(record["attempt_id"])
            if attempt is not None and attempt.status in active:
                continue
            if ((run is not None and run.status in active)
                    or (run is None and record["status"] in active)):
                continue
            path = Path(record["worktree_path"])
            resolved = path.resolve()
            if (path.is_symlink() or boundary not in resolved.parents
                    or len(resolved.relative_to(boundary).parts) != 2):
                continue
            root = record["repo_root"]
            with self._lock(root):
                if path.exists():
                    # Only Git removes registered worktrees; never recursively
                    # delete an arbitrary directory supplied by a stale record.
                    result = self._git(root, "worktree", "remove", "--force", str(resolved), check=False)
                    if result.returncode:
                        continue
                self._git(root, "worktree", "prune")
                store.delete_worktree(record["attempt_id"])
                count += 1
        return count
