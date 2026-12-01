"""Thread-safe SQLite persistence. Public reads return detached models/dicts."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .config import DB_PATH
from .migration import build_preset_workflows
from .schema import ArtifactCell, GraphSpec, GraphView, NodeAttempt, Run, utc_now_iso


def _dump(value: Any) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, ensure_ascii=False)


class HubStore:
    def __init__(self, db_path: str | Path = DB_PATH):
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.lock, self.conn:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript("""
                CREATE TABLE IF NOT EXISTS graphs (
                    id TEXT PRIMARY KEY, spec TEXT NOT NULL, view TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS node_attempts (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS attempts_run ON node_attempts(run_id);
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL,
                    payload TEXT NOT NULL, run_id TEXT, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS events_run_seq ON events(run_id, seq);
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, data TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS artifacts_run ON artifacts(run_id);
                CREATE TABLE IF NOT EXISTS worktrees (
                    attempt_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, repo_root TEXT NOT NULL,
                    worktree_path TEXT NOT NULL UNIQUE, base_sha TEXT NOT NULL, branch TEXT,
                    status TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS scope_states (
                    run_id TEXT NOT NULL, scope_id TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(run_id, scope_id));
                CREATE TABLE IF NOT EXISTS jev_cache (
                    cache_key TEXT PRIMARY KEY, data TEXT NOT NULL, created_at TEXT NOT NULL);
            """)
            for spec, view in build_preset_workflows():
                existing = self.conn.execute("SELECT spec FROM graphs WHERE id=?", (spec.id,)).fetchone()
                if existing is None:
                    self.conn.execute("INSERT INTO graphs VALUES (?, ?, ?)", (spec.id, _dump(spec), _dump(view)))
                else:
                    old_spec = GraphSpec.model_validate_json(existing[0])
                    if old_spec.is_preset and old_spec.version != spec.version:
                        self.conn.execute(
                            "UPDATE graphs SET spec=?, view=? WHERE id=?",
                            (_dump(spec), _dump(view), spec.id),
                        )

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def save_graph(self, spec: GraphSpec, view: GraphView | None = None) -> None:
        with self.lock, self.conn:
            if view is None:
                old = self.get_graph(spec.id)
                view = old[1] if old else GraphView(graph_id=spec.id)
            if view.graph_id != spec.id:
                raise ValueError("GraphView.graph_id must match GraphSpec.id")
            self.conn.execute("INSERT INTO graphs VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                              "spec=excluded.spec, view=excluded.view", (spec.id, _dump(spec), _dump(view)))

    def get_graph(self, graph_id: str) -> tuple[GraphSpec, GraphView] | None:
        with self.lock:
            row = self.conn.execute("SELECT spec, view FROM graphs WHERE id=?", (graph_id,)).fetchone()
            return (GraphSpec.model_validate_json(row[0]), GraphView.model_validate_json(row[1])) if row else None

    def list_graphs(self) -> list[tuple[GraphSpec, GraphView]]:
        with self.lock:
            return [(GraphSpec.model_validate_json(r[0]), GraphView.model_validate_json(r[1]))
                    for r in self.conn.execute("SELECT spec, view FROM graphs ORDER BY id")]

    def delete_graph(self, graph_id: str) -> bool:
        return self._delete("graphs", graph_id)

    def _save_model(self, table: str, value: Any) -> None:
        data = value.model_dump(mode="json")
        columns = ["id"] + (["run_id"] if table != "runs" else [])
        if table != "artifacts":
            columns.append("status")
        values = [data[c] for c in columns] + [_dump(data)]
        columns.append("data")
        with self.lock, self.conn:
            self.conn.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES "
                              f"({','.join('?' for _ in columns)}) ON CONFLICT(id) DO UPDATE SET "
                              + ",".join(f"{c}=excluded.{c}" for c in columns[1:]), values)

    def _get_model(self, table: str, key: str, model: Any):
        with self.lock:
            row = self.conn.execute(f"SELECT data FROM {table} WHERE id=?", (key,)).fetchone()
            return model.model_validate_json(row[0]) if row else None

    def _list_models(self, table: str, model: Any, run_id=None, status=None):
        filters, params = [], []
        for column, value in (("run_id", run_id), ("status", status)):
            if value is not None:
                filters.append(f"{column}=?")
                params.append(value)
        with self.lock:
            rows = self.conn.execute(f"SELECT data FROM {table}" +
                                     (" WHERE " + " AND ".join(filters) if filters else "") + " ORDER BY rowid", params)
            return [model.model_validate_json(r[0]) for r in rows]

    def _delete(self, table: str, key: str) -> bool:
        with self.lock, self.conn:
            return bool(self.conn.execute(f"DELETE FROM {table} WHERE id=?", (key,)).rowcount)

    def save_run(self, run: Run) -> None:
        self._save_model("runs", run)

    def get_run(self, run_id: str) -> Run | None:
        return self._get_model("runs", run_id, Run)

    def list_runs(self, status: str | None = None) -> list[Run]:
        return self._list_models("runs", Run, status=status)

    def update_run(self, run_id: str, **changes) -> Run:
        with self.lock:
            old = self.get_run(run_id)
            if old is None:
                raise KeyError(run_id)
            changes["updated_at"] = utc_now_iso()
            run = Run.model_validate({**old.model_dump(), **changes, "id": run_id})
            self.save_run(run)
            return run

    def delete_run(self, run_id: str) -> bool:
        # Worktree registrations survive run deletion for explicit safe cleanup.
        with self.lock, self.conn:
            for table in ("node_attempts", "artifacts", "events", "scope_states"):
                self.conn.execute(f"DELETE FROM {table} WHERE run_id=?", (run_id,))
            return bool(self.conn.execute("DELETE FROM runs WHERE id=?", (run_id,)).rowcount)

    def save_node_attempt(self, attempt: NodeAttempt) -> None:
        self._save_model("node_attempts", attempt)

    def get_node_attempt(self, attempt_id: str) -> NodeAttempt | None:
        return self._get_model("node_attempts", attempt_id, NodeAttempt)

    def list_node_attempts(self, run_id: str | None = None) -> list[NodeAttempt]:
        return self._list_models("node_attempts", NodeAttempt, run_id)

    def update_node_attempt(self, attempt_id: str, **changes) -> NodeAttempt:
        with self.lock:
            old = self.get_node_attempt(attempt_id)
            if old is None:
                raise KeyError(attempt_id)
            value = NodeAttempt.model_validate({**old.model_dump(), **changes, "id": attempt_id})
            self.save_node_attempt(value)
            return value

    def delete_node_attempt(self, attempt_id: str) -> bool:
        return self._delete("node_attempts", attempt_id)

    def save_artifact(self, artifact: ArtifactCell) -> None:
        self._save_model("artifacts", artifact)

    def get_artifact(self, artifact_id: str) -> ArtifactCell | None:
        return self._get_model("artifacts", artifact_id, ArtifactCell)

    def list_artifacts(self, run_id: str | None = None) -> list[ArtifactCell]:
        return self._list_models("artifacts", ArtifactCell, run_id)

    def delete_artifact(self, artifact_id: str) -> bool:
        return self._delete("artifacts", artifact_id)

    def append_event(self, event_type: str, payload: Any, run_id: str | None = None) -> dict:
        now = utc_now_iso()
        with self.lock, self.conn:
            seq = self.conn.execute("INSERT INTO events(event_type,payload,run_id,created_at) VALUES (?,?,?,?)",
                                    (event_type, _dump(payload), run_id, now)).lastrowid
            return dict(seq=seq, event_type=event_type, payload=json.loads(_dump(payload)), run_id=run_id, created_at=now)

    def list_events_after(self, after_seq: int, run_id: str | None = None) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT * FROM events WHERE seq>?" +
                                     (" AND run_id=?" if run_id is not None else "") + " ORDER BY seq",
                                     (after_seq, run_id) if run_id is not None else (after_seq,))
            return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def mark_stale_running_interrupted(self) -> int:
        count, now = 0, utc_now_iso()
        with self.lock, self.conn:
            for table in ("runs", "node_attempts"):
                rows = self.conn.execute(f"SELECT id,data FROM {table} WHERE status IN ('running','cancelling')").fetchall()
                for row in rows:
                    data = json.loads(row["data"])
                    data["status"] = "interrupted"
                    data["updated_at" if table == "runs" else "finished_at"] = now
                    self.conn.execute(f"UPDATE {table} SET status='interrupted',data=? WHERE id=?", (_dump(data), row["id"]))
                    count += 1
            self.conn.execute("UPDATE worktrees SET status='interrupted' WHERE status IN ('running','cancelling')")
        return count

    def save_worktree(self, record: dict | None = None, **fields) -> dict:
        value = {"status": "running", "created_at": utc_now_iso(), **(record or {}), **fields}
        columns = ("attempt_id", "run_id", "repo_root", "worktree_path", "base_sha", "branch", "status", "created_at")
        value.setdefault("branch", None)
        with self.lock, self.conn:
            self.conn.execute(f"INSERT INTO worktrees ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) "
                              "ON CONFLICT(attempt_id) DO UPDATE SET " +
                              ",".join(f"{c}=excluded.{c}" for c in columns[1:]), [value[c] for c in columns])
        return {c: value[c] for c in columns}

    register_worktree = save_worktree

    def get_worktree(self, attempt_id: str) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT * FROM worktrees WHERE attempt_id=?", (attempt_id,)).fetchone()
            return dict(row) if row else None

    def list_worktrees(self, run_id: str | None = None) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute("SELECT * FROM worktrees" +
                    (" WHERE run_id=?" if run_id is not None else ""), (run_id,) if run_id is not None else ())]

    def update_worktree(self, attempt_id: str, **fields) -> dict:
        with self.lock:
            value = self.get_worktree(attempt_id)
            if value is None:
                raise KeyError(attempt_id)
            return self.save_worktree({**value, **fields, "attempt_id": attempt_id})

    def delete_worktree(self, attempt_id: str) -> bool:
        with self.lock, self.conn:
            return bool(self.conn.execute("DELETE FROM worktrees WHERE attempt_id=?", (attempt_id,)).rowcount)

    def save_scope_state(self, run_id: str, scope_id: str, state: dict) -> None:
        with self.lock, self.conn:
            self.conn.execute("INSERT INTO scope_states VALUES (?,?,?) ON CONFLICT(run_id,scope_id) "
                              "DO UPDATE SET data=excluded.data", (run_id, scope_id, _dump(state)))

    def get_scope_state(self, run_id: str, scope_id: str) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT data FROM scope_states WHERE run_id=? AND scope_id=?", (run_id, scope_id)).fetchone()
            return json.loads(row[0]) if row else None

    def list_scope_states(self, run_id: str) -> list[dict]:
        with self.lock:
            return [{"run_id": run_id, "scope_id": r[0], "state": json.loads(r[1])}
                    for r in self.conn.execute("SELECT scope_id,data FROM scope_states WHERE run_id=? ORDER BY scope_id", (run_id,))]

    def delete_scope_state(self, run_id: str, scope_id: str) -> bool:
        with self.lock, self.conn:
            return bool(self.conn.execute("DELETE FROM scope_states WHERE run_id=? AND scope_id=?", (run_id, scope_id)).rowcount)

    def set_jev_cache(self, cache_key: str, value: dict) -> None:
        with self.lock, self.conn:
            self.conn.execute("INSERT INTO jev_cache VALUES (?,?,?) ON CONFLICT(cache_key) DO UPDATE SET "
                              "data=excluded.data,created_at=excluded.created_at", (cache_key, _dump(value), utc_now_iso()))

    def get_jev_cache(self, cache_key: str) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT data FROM jev_cache WHERE cache_key=?", (cache_key,)).fetchone()
            return json.loads(row[0]) if row else None

    def list_jev_cache(self) -> list[dict]:
        with self.lock:
            return [{"cache_key": r[0], "value": json.loads(r[1]), "created_at": r[2]}
                    for r in self.conn.execute("SELECT * FROM jev_cache ORDER BY created_at")]

    def delete_jev_cache(self, cache_key: str) -> bool:
        with self.lock, self.conn:
            return bool(self.conn.execute("DELETE FROM jev_cache WHERE cache_key=?", (cache_key,)).rowcount)
