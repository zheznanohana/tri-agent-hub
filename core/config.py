"""Central configuration, model/effort catalogs, fallback chains, and safe paths."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

HUB_DIR = Path(os.environ.get("AI_HUB_HOME") or Path.home() / ".ai-hub").expanduser()
BRIDGE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = HUB_DIR / ".env"

RUN_DIR = HUB_DIR / "run"
DAEMON_INFO_FILE = RUN_DIR / "daemon.json"
DAEMON_LOCK_FILE = RUN_DIR / "daemon.lock"

DATA_DIR = HUB_DIR / "data"
DB_PATH = DATA_DIR / "hub.db"

WORKTREES_DIR = HUB_DIR / "worktrees"
ARTIFACTS_DIR = HUB_DIR / "artifacts"
LOGS_DIR = HUB_DIR / "logs"
WORKFLOWS_DIR = HUB_DIR / "workflows"
LEGACY_COLLAB_JSON = WORKFLOWS_DIR / "tri-agent-collab.json"
WEB_DIST_DIR = BRIDGE_DIR / "web" / "dist"
CHILD_MCP_CONFIG = Path(os.environ.get("AI_HUB_CHILD_MCP_CONFIG") or BRIDGE_DIR / "child-mcp.json")

DEFAULT_JEV_URL = "https://api.typesafe.ai/v1/systemone"
DEFAULT_JEV_MODEL = "jev-latest"
DEFAULT_DELEGATE_THRESHOLD = 0.45

CLAUDE_BIN = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
CODEX_BIN = shutil.which("codex") or str(Path.home() / ".local" / "bin" / "codex")
AGY_BIN = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")
BM_BIN = shutil.which("bm") or str(Path.home() / ".local" / "bin" / "bm")

# Optional OpenAI-compatible "TokenPlan" fallback CLI (DeepSeek / Qwen). Point these at your own wrapper.
TOKENPLAN_PYTHON = Path(os.environ.get("AI_HUB_TOKENPLAN_PYTHON") or sys.executable)
TOKENPLAN_CLI = Path(os.environ.get("AI_HUB_TOKENPLAN_CLI") or HUB_DIR / "tokenplan_cli.py")

MODEL_CATALOG: dict[str, dict[str, Any]] = {
    "claude": {
        "label_zh": "Claude (Opus 5.5)",
        "color_token": "claude",
        "supports_write": True,
        "models": [
            {"id": "", "label": "默认配置 (Opus 5.5)"},
            {"id": "opus", "label": "Opus (最新)"},
            {"id": "sonnet", "label": "Sonnet (最新)"},
            {"id": "haiku", "label": "Haiku (轻量)"},
        ],
        "efforts": ["low", "medium", "high", "max"],
    },
    "codex": {
        "label_zh": "Codex (6.2sol)",
        "color_token": "codex",
        "supports_write": True,
        "models": [
            {"id": "", "label": "默认配置 (6.2sol)"},
            {"id": "gpt-5.3-codex", "label": "GPT-5.3 Codex"},
            {"id": "o3", "label": "o3 深度推理"},
        ],
        "efforts": ["low", "medium", "high", "xhigh"],
    },
    "codex_review": {
        "label_zh": "Codex Review (6.2sol 审阅)",
        "color_token": "codex",
        "supports_write": False,
        "models": [
            {"id": "", "label": "默认配置 (6.2sol Review)"},
        ],
        "efforts": ["medium", "high", "xhigh"],
    },
    "agy": {
        "label_zh": "Antigravity (AGY)",
        "color_token": "agy",
        "supports_write": True,
        "models": [
            {"id": "", "label": "默认配置 (Gemini 4 Hydrogen)"},
            {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro"},
            {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash"},
        ],
        "efforts": ["low", "medium", "high", "xhigh", "max"],
    },
    "tokenplan": {
        "label_zh": "TokenPlan (千问 / DeepSeek 补位)",
        "color_token": "tokenplan",
        "supports_write": False,
        "models": [
            {"id": "deepseek-v3.2", "label": "DeepSeek V3.2 (TokenPlan)"},
            {"id": "deepseek-r1", "label": "DeepSeek R1 (TokenPlan)"},
            {"id": "qwen3-max", "label": "千问 Qwen3 Max (TokenPlan)"},
            {"id": "qwen3-coder-plus", "label": "千问 Coder Plus (TokenPlan)"},
        ],
        "efforts": ["medium", "high"],
    },
    "jev": {
        "label_zh": "TypeSafe JEV 路由",
        "color_token": "jev",
        "supports_write": False,
        "models": [{"id": "jev-latest", "label": "jev-latest"}],
        "efforts": ["medium"],
    },
    "system": {
        "label_zh": "系统步骤 / 人工门禁",
        "color_token": "memory",
        "supports_write": False,
        "models": [{"id": "builtin", "label": "内置确定性执行"}],
        "efforts": ["medium"],
    },
}

FALLBACK_CHAINS: dict[str, list[dict[str, str]]] = {
    "jev": [
        {"agent": "tokenplan", "model": "decision", "label": "千问 TokenPlan 决策"},
        {"agent": "system", "model": "local_rule", "label": "本地确定性规则"},
    ],
    "codex": [
        {"agent": "tokenplan", "model": "deepseek-v3.2", "label": "DeepSeek (TokenPlan)"},
        {"agent": "claude", "model": "", "label": "Claude (Opus 5.5)"},
    ],
    "codex_review": [
        {"agent": "claude", "model": "", "label": "Claude 只读审查"},
        {"agent": "tokenplan", "model": "qwen3-max", "label": "千问 Qwen3 Max"},
    ],
    "claude": [
        {"agent": "agy", "model": "", "label": "Antigravity (AGY)"},
        {"agent": "tokenplan", "model": "qwen3-max", "label": "千问 Qwen3 Max"},
    ],
    "agy": [
        {"agent": "tokenplan", "model": "qwen3-max", "label": "千问 TokenPlan"},
        {"agent": "claude", "model": "", "label": "Claude (Opus 5.5)"},
    ],
}


def ensure_runtime_dirs() -> None:
    """Create runtime directories with safe permissions."""
    for directory in (RUN_DIR, DATA_DIR, WORKTREES_DIR, ARTIFACTS_DIR, LOGS_DIR, WORKFLOWS_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    os.chmod(RUN_DIR, 0o700)


def load_hub_env() -> dict[str, str]:
    """Read ~/.ai-hub/.env in memory only. Never expose secrets through API or logs."""
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for raw in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            values[key.strip()] = val.strip().strip('"').strip("'")
    return values


def get_jev_config() -> tuple[str, str, str]:
    """Return (api_key, base_url, model) for TypeSafe JEV."""
    hub_env = load_hub_env()
    api_key = (
        os.environ.get("JEV_API_KEY")
        or os.environ.get("TYPESAFE_API_KEY")
        or hub_env.get("JEV_API_KEY")
        or hub_env.get("TYPESAFE_API_KEY")
        or ""
    )
    base_url = os.environ.get("JEV_BASE_URL") or hub_env.get("JEV_BASE_URL") or DEFAULT_JEV_URL
    model = os.environ.get("JEV_MODEL") or hub_env.get("JEV_MODEL") or DEFAULT_JEV_MODEL
    return api_key, base_url, model
