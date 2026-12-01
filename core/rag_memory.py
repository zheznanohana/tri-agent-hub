"""Extensible RAG, search, and basic-memory provider layer."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .config import BM_BIN, TOKENPLAN_CLI, TOKENPLAN_PYTHON
from .schema import ContextSourceItem


class SearchProvider(ABC):
    """Pluggable provider contract for local memory, repo code, vector DB, or web RAG."""

    source_id: str

    @abstractmethod
    def search(self, query: str, cwd: str | None = None, top_k: int = 5) -> list[ContextSourceItem]:
        """Return ranked ContextSourceItem matches."""


def _tokenize_query(query: str) -> list[str]:
    parts = [p.strip().lower() for p in re.split(r"[\s,，。;；/]+", query) if len(p.strip()) >= 2]
    return parts or ([query.strip().lower()] if query.strip() else [])


def _score_text(text: str, terms: list[str]) -> float:
    if not terms:
        return 0.0
    lower = text.lower()
    hits = sum(lower.count(t) for t in terms)
    unique_hits = sum(1 for t in terms if t in lower)
    return round(unique_hits * 2.0 + min(hits, 10) * 0.2, 3)


class BasicMemoryProvider(SearchProvider):
    source_id = "basic-memory"

    def __init__(self, memory_root: Path | None = None):
        self.memory_root = memory_root or Path(os.environ.get("AI_HUB_MEMORY_ROOT") or Path.home() / "basic-memory").expanduser()

    def search(self, query: str, cwd: str | None = None, top_k: int = 5) -> list[ContextSourceItem]:
        if not self.memory_root.exists():
            return []
        terms = _tokenize_query(query)
        results: list[ContextSourceItem] = []
        for md in self.memory_root.rglob("*.md"):
            if any(part.startswith(".") for part in md.relative_to(self.memory_root).parts):
                continue
            try:
                text = md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            score = _score_text(f"{md.stem}\n{text}", terms)
            if terms and score <= 0:
                continue
            rel = str(md.relative_to(self.memory_root))
            snippet = self._extract_snippet(text, terms)
            results.append(
                ContextSourceItem(
                    source="basic-memory",
                    ref_id=rel,
                    title=md.stem,
                    snippet=snippet,
                    byte_size=len(snippet.encode("utf-8")),
                    score=score if terms else 1.0,
                )
            )
        results.sort(key=lambda item: item.score or 0.0, reverse=True)
        return results[:top_k]

    @staticmethod
    def _extract_snippet(text: str, terms: list[str], limit: int = 520) -> str:
        lines = [line for line in text.splitlines() if line.strip() and line.strip() != "---"]
        for i, line in enumerate(lines):
            low = line.lower()
            if any(t in low for t in terms):
                chunk = "\n".join(lines[max(0, i - 1) : i + 5])
                return chunk[:limit]
        return "\n".join(lines[:6])[:limit]

    def write_note(self, title: str, content: str, folder: str = "ai-hub-notes", tags: list[str] | None = None) -> Path:
        target_dir = self.memory_root / folder
        target_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "-", title).strip("-") or "note"
        note_path = target_dir / f"{slug}.md"
        tag_list = ", ".join(tags or ["ai-hub", "orchestrator"])
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        body = (
            f"---\n"
            f"title: {title}\n"
            f"type: note\n"
            f"tags: [{tag_list}]\n"
            f"updated_at: {now}\n"
            f"---\n\n"
            f"# {title}\n\n"
            f"{content.strip()}\n"
        )
        note_path.write_text(body, encoding="utf-8")
        if Path(BM_BIN).exists():
            try:
                subprocess.Popen(
                    [BM_BIN, "reindex"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                pass
        return note_path


class RepoCodeSearchProvider(SearchProvider):
    source_id = "repo"
    SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", "dist", "build", ".vite"}

    def search(self, query: str, cwd: str | None = None, top_k: int = 5) -> list[ContextSourceItem]:
        if not cwd:
            return []
        root = Path(cwd).expanduser().resolve()
        if not root.exists():
            return []
        terms = _tokenize_query(query)
        if not terms:
            return []

        rg_bin = shutil.which("rg")
        if rg_bin:
            hits = self._search_with_rg(rg_bin, root, terms, top_k)
            if hits:
                return hits

        results: list[ContextSourceItem] = []
        scanned = 0
        for path in root.rglob("*"):
            if scanned >= 400:
                break
            if any(part in self.SKIP_DIRS for part in path.parts) or not path.is_file():
                continue
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".icns", ".dmg", ".db", ".lock", ".woff2"}:
                continue
            if path.stat().st_size > 120_000:
                continue
            scanned += 1
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            score = _score_text(f"{path.name}\n{text}", terms)
            if score <= 0:
                continue
            rel = str(path.relative_to(root))
            snippet = BasicMemoryProvider._extract_snippet(text, terms, limit=420)
            results.append(
                ContextSourceItem(
                    source="repo",
                    ref_id=rel,
                    title=rel,
                    snippet=snippet,
                    byte_size=len(snippet.encode("utf-8")),
                    score=score,
                )
            )
        results.sort(key=lambda item: item.score or 0.0, reverse=True)
        return results[:top_k]

    def _search_with_rg(self, rg_bin: str, root: Path, terms: list[str], top_k: int) -> list[ContextSourceItem]:
        pattern = "|".join(re.escape(t) for t in terms[:5])
        try:
            proc = subprocess.run(
                [rg_bin, "-i", "-n", "--max-count", "3", "--max-filesize", "120K", "-e", pattern, str(root)],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        if proc.returncode not in (0, 1) or not proc.stdout.strip():
            return []
        grouped: dict[str, list[str]] = {}
        for line in proc.stdout.splitlines():
            parts = line.split(":", 2)
            if len(parts) < 3:
                continue
            fpath, lineno, content = parts
            try:
                rel = str(Path(fpath).relative_to(root))
            except ValueError:
                rel = fpath
            grouped.setdefault(rel, []).append(f"L{lineno}: {content.strip()}")
        items: list[ContextSourceItem] = []
        for rel, lines in grouped.items():
            snippet = "\n".join(lines[:4])[:450]
            items.append(
                ContextSourceItem(
                    source="repo",
                    ref_id=rel,
                    title=rel,
                    snippet=snippet,
                    byte_size=len(snippet.encode("utf-8")),
                    score=float(len(lines)),
                )
            )
        items.sort(key=lambda x: x.score or 0.0, reverse=True)
        return items[:top_k]


class TokenPlanSearchProvider(SearchProvider):
    source_id = "tokenplan-search"

    def search(self, query: str, cwd: str | None = None, top_k: int = 3) -> list[ContextSourceItem]:
        if not (query.strip() and TOKENPLAN_PYTHON.exists() and TOKENPLAN_CLI.exists()):
            return []
        try:
            proc = subprocess.run(
                [str(TOKENPLAN_PYTHON), str(TOKENPLAN_CLI), "search", query],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return []
            snippet = proc.stdout.strip()[:1200]
            return [
                ContextSourceItem(
                    source="tokenplan-search",
                    ref_id="tokenplan-web-search",
                    title="千问 TokenPlan 联网检索摘要",
                    snippet=snippet,
                    byte_size=len(snippet.encode("utf-8")),
                    score=2.5,
                )
            ]
        except Exception:
            return []


class RagMemoryService:
    """Unified RAG / search facade across basic-memory, target repo, and optional external providers."""

    def __init__(self, providers: Iterable[SearchProvider] | None = None):
        self.memory_provider = BasicMemoryProvider()
        default_providers: list[SearchProvider] = [
            self.memory_provider,
            RepoCodeSearchProvider(),
            TokenPlanSearchProvider(),
        ]
        self.providers: dict[str, SearchProvider] = {
            p.source_id: p for p in (providers if providers is not None else default_providers)
        }

    def register_provider(self, provider: SearchProvider) -> None:
        self.providers[provider.source_id] = provider

    def hybrid_search(
        self,
        query: str,
        cwd: str | None = None,
        sources: list[str] | None = None,
        top_k: int = 6,
    ) -> list[ContextSourceItem]:
        selected = sources or ["basic-memory", "repo"]
        hits: list[ContextSourceItem] = []
        for sid in selected:
            provider = self.providers.get(sid)
            if provider is not None:
                hits.extend(provider.search(query=query, cwd=cwd, top_k=top_k))
        hits.sort(key=lambda item: item.score or 0.0, reverse=True)
        return hits[:top_k]

    def write_memory_note(self, title: str, content: str, folder: str = "ai-hub-notes", tags: list[str] | None = None) -> str:
        path = self.memory_provider.write_note(title=title, content=content, folder=folder, tags=tags)
        return str(path)
