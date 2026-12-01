"""TypeSafe JEV router with caching, configurable threshold, Chinese explanations, and TokenPlan/rule fallback."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any

from .config import (
    DEFAULT_DELEGATE_THRESHOLD,
    TOKENPLAN_CLI,
    TOKENPLAN_PYTHON,
    get_jev_config,
)
from .store import HubStore

AGENT_LABELS_ZH = {
    "codex_review": "Codex 独立审阅",
    "codex": "Codex (6.2sol)",
    "claude": "Claude (Opus 5.5)",
    "agy": "Antigravity (AGY)",
}


def _build_reason_zh(decision: dict[str, Any], threshold: float) -> str:
    prob = float(decision.get("should_delegate_prob", 0.5))
    target = decision.get("target_agent", "codex")
    target_zh = AGENT_LABELS_ZH.get(target, target)
    mode_zh = "隔离 worktree 写模式" if decision.get("recommended_mode") == "worktree" else "只读分析模式"
    if decision.get("fallback_used"):
        reason = decision.get("fallback_reason") or "JEV 不可用"
        return f"已降级路由（{reason}）：委托概率 {prob:.2f}（阈值 {threshold:.2f}），建议分派给「{target_zh}」并采用{mode_zh}。"
    if prob >= threshold:
        return f"委托概率 {prob:.2f} ≥ 阈值 {threshold:.2f}，建议交由「{target_zh}」以{mode_zh}执行。"
    return f"委托概率 {prob:.2f} < 阈值 {threshold:.2f}，可由当前主控直接处理（若强制委派则优选「{target_zh}」）。"


def _local_rule_route(task: str, threshold: float, reason: str) -> dict[str, Any]:
    lower = task.lower()
    if any(k in lower for k in ("review", "diff", "审", "检查", "回归", "regression")):
        target = "codex_review"
        mode = "readonly"
        prob = 0.82
    elif any(k in lower for k in ("ui", "hig", "design", "截图", "图标", "视觉", "界面", "逆向", "ghidra")):
        target = "agy"
        mode = "readonly"
        prob = 0.78
    elif any(k in lower for k in ("架构", "重构", "方案", "前端", "react", "plan", "文档")):
        target = "claude"
        mode = "worktree" if any(w in lower for w in ("实现", "写", "改", "修复", "fix", "implement")) else "readonly"
        prob = 0.76
    elif any(k in lower for k in ("debug", "bug", "后端", "数据库", "并发", "git", "python", "rust", "c++", "测试")):
        target = "codex"
        mode = "worktree" if any(w in lower for w in ("实现", "写", "改", "修复", "fix", "implement")) else "readonly"
        prob = 0.79
    else:
        target = "codex"
        mode = "readonly"
        prob = 0.55

    probs = {k: (0.65 if k == target else 0.11) for k in ("codex_review", "codex", "claude", "agy")}
    result = {
        "model": "local-deterministic-rule",
        "latency_ms": 1,
        "should_delegate_prob": prob,
        "should_delegate": prob >= threshold,
        "target_agent": target,
        "target_confidence": 0.65,
        "target_probabilities": probs,
        "recommended_mode": mode,
        "mode_confidence": 0.7,
        "threshold_used": threshold,
        "fallback_used": True,
        "fallback_from": "jev",
        "fallback_reason": reason,
        "quota": None,
    }
    result["reason_zh"] = _build_reason_zh(result, threshold)
    return result


def _tokenplan_decision_route(task: str, context: str, threshold: float, jev_err: str) -> dict[str, Any] | None:
    if not (TOKENPLAN_PYTHON.exists() and TOKENPLAN_CLI.exists()):
        return None
    prompt = (
        "请只输出JSON，包含 target_agent(codex_review|codex|claude|agy), "
        "should_delegate_prob(0到1小数), recommended_mode(readonly|worktree)。\n"
        f"任务: {task}\n上下文摘要: {context[:600]}"
    )
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [str(TOKENPLAN_PYTHON), str(TOKENPLAN_CLI), "decision", prompt],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        parsed = json.loads(proc.stdout.strip())
        target = parsed.get("target_agent", "codex")
        if target not in AGENT_LABELS_ZH:
            target = "codex"
        prob = float(parsed.get("should_delegate_prob", 0.72))
        mode = parsed.get("recommended_mode", "readonly")
        if mode not in ("readonly", "worktree"):
            mode = "readonly"
        probs = {k: (0.68 if k == target else 0.10) for k in ("codex_review", "codex", "claude", "agy")}
        res = {
            "model": "tokenplan-decision",
            "latency_ms": round((time.monotonic() - t0) * 1000),
            "should_delegate_prob": prob,
            "should_delegate": prob >= threshold,
            "target_agent": target,
            "target_confidence": 0.68,
            "target_probabilities": probs,
            "recommended_mode": mode,
            "mode_confidence": 0.7,
            "threshold_used": threshold,
            "fallback_used": True,
            "fallback_from": "jev",
            "fallback_reason": f"{jev_err} -> 已切换 TokenPlan 决策",
            "quota": None,
        }
        res["reason_zh"] = _build_reason_zh(res, threshold)
        return res
    except Exception:
        return None


class JevRouter:
    """Queries TypeSafe JEV with SQLite caching and TokenPlan -> local rule fallback."""

    def __init__(self, store: HubStore):
        self.store = store
        self.last_quota: Any = None

    @staticmethod
    def _cache_key(task: str, context: str, caller: str, threshold: float) -> str:
        raw = json.dumps(
            {"task": task.strip(), "context": context[:4000], "caller": caller, "threshold": round(threshold, 3)},
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def decide(
        self,
        task: str,
        context: str = "",
        caller: str = "unknown",
        threshold: float = DEFAULT_DELEGATE_THRESHOLD,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        key = self._cache_key(task, context, caller, threshold)
        if use_cache:
            cached = self.store.get_jev_cache(key)
            if cached is not None:
                return {**cached, "cached": True}

        api_key, base_url, model = get_jev_config()
        if not api_key:
            res = _tokenplan_decision_route(task, context, threshold, "未配置 JEV_API_KEY") or _local_rule_route(
                task, threshold, "未配置 JEV_API_KEY"
            )
            self.store.set_jev_cache(key, res)
            return res

        payload = {
            "model": model,
            "state": {
                "caller": caller,
                "task": task,
                "context": context[:4000] if context else "",
            },
            "questions": {
                "should_delegate": {
                    "type": "noul",
                    "instructions": "Should this task be delegated to a specialist CLI agent instead of being handled directly in a single pass?",
                    "criteria": {
                        "true": "The task benefits from independent code review, deep systems/debugging analysis, multi-file architecture, Apple HIG/UI audit, reverse engineering, or parallel work.",
                        "false": "The task is a trivial one-liner, simple chat question, or already straightforward for the caller to finish directly.",
                    },
                },
                "target_agent": {
                    "type": "choice",
                    "instructions": "Which specialist CLI or tool is best suited for this task?",
                    "criteria": {
                        "codex_review": "Independent code review of git diff/uncommitted changes, catching bugs, edge cases, and regressions.",
                        "codex": "Deep logical debugging, Rust/C/C++/Go/Python/systems root-cause analysis, or focused implementation/tests.",
                        "claude": "Multi-file architecture planning, careful refactoring, frontend UX/React, or structured code edits.",
                        "agy": "UI/Apple HIG design review, multimodal analysis, reverse engineering, or end-to-end verification.",
                    },
                },
                "write_isolation": {
                    "type": "choice",
                    "instructions": "Does the delegated agent need isolated file-write access in a git worktree, or readonly analysis?",
                    "criteria": {
                        "readonly": "Code review, diagnosis, architecture second opinion, audit, or Q&A without editing files.",
                        "worktree": "Implementing a patch or new module in an isolated git worktree for review and merge.",
                    },
                },
            },
        }
        req = urllib.request.Request(
            base_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "User-Agent": "tri-agent-bridge/0.2",
            },
            method="POST",
        )
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read().decode("utf-8")
            latency_ms = round((time.monotonic() - t0) * 1000)
            data = json.loads(raw)
            answers = data.get("answers", {})
            delegate_p = float(answers.get("should_delegate", {}).get("noul", 0.5))
            target_ans = answers.get("target_agent", {})
            mode_ans = answers.get("write_isolation", {})
            self.last_quota = data.get("quota")
            res = {
                "model": data.get("model", model),
                "latency_ms": latency_ms,
                "should_delegate_prob": delegate_p,
                "should_delegate": delegate_p >= threshold,
                "target_agent": target_ans.get("choice", "codex"),
                "target_confidence": target_ans.get("confidence"),
                "target_probabilities": target_ans.get("probabilities", {}),
                "recommended_mode": mode_ans.get("choice", "readonly"),
                "mode_confidence": mode_ans.get("confidence"),
                "threshold_used": threshold,
                "fallback_used": False,
                "fallback_reason": None,
                "quota": self.last_quota,
            }
            res["reason_zh"] = _build_reason_zh(res, threshold)
            self.store.set_jev_cache(key, res)
            return res
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            err_msg = f"JEV 调用异常 ({type(exc).__name__})"
            if isinstance(exc, urllib.error.HTTPError):
                err_msg = f"JEV HTTP {exc.code}"
            res = _tokenplan_decision_route(task, context, threshold, err_msg) or _local_rule_route(
                task, threshold, err_msg
            )
            self.store.set_jev_cache(key, res)
            return res

    def split_tri_briefs(
        self,
        task: str,
        context: str = "",
        threshold: float = DEFAULT_DELEGATE_THRESHOLD,
    ) -> dict[str, Any]:
        """Use JEV decision + task context to assign non-overlapping briefs to Codex, Claude, and AGY."""
        base = dict(self.decide(task=task, context=context, threshold=threshold, caller="tri_split"))
        probs = base.get("target_probabilities") or {}
        raw_target = str(base.get("target_agent") or "codex")
        lead_cli = "codex" if raw_target in ("codex", "codex_review") else raw_target

        specs = {
            "codex": {
                "cli": "codex",
                "title_zh": "Codex (6.2sol) · 工程实现与测试边界",
                "focus": "聚焦底层数据结构、类型契约、算法/并发安全、错误处理、性能与可测性边界。",
                "avoid": "不重复展开 UI 视觉审美或宏大规划排版，优先产出可落地的接口定义与单测检查点。",
                "deliverables": [
                    "核心模块与数据契约改动点（精确到职责层与并发/回滚边界）",
                    "潜在逻辑缺陷、死循环/竞态/兼容性风险清单",
                    "可自动化验证的单元测试与验收断言清单",
                ],
            },
            "claude": {
                "cli": "claude",
                "title_zh": "Claude (Opus 5.5) · 架构分层与语义一致",
                "focus": "聚焦跨模块架构解耦、状态流向、Prompt/API 语义一致性与可维护性权衡。",
                "avoid": "不重复底层命令细节或浏览器像素检查，优先给出清晰架构方案与利弊取舍。",
                "deliverables": [
                    "模块职责边界与状态流转设计（含备选方案权衡）",
                    "既有逻辑复用点与潜在过度设计警戒项",
                    "面向下一步规划/合入的结构化落地路径",
                ],
            },
            "agy": {
                "cli": "agy",
                "title_zh": "AGY (Gemini 4) · 端到端链路与交互风控",
                "focus": "聚焦用户操作闭环、macOS 桌面/HIG 规范、外设或网络环境集成风险及实机验收路径。",
                "avoid": "不重复纯后端实现细节，优先发现端到端断链、人机工程痛点与异常降级场景。",
                "deliverables": [
                    "关键用户路径与交互人机工程缺陷扫描",
                    "多端协同/环境依赖/降级策略的端到端验收标准",
                    "QA 阶段必须实测覆盖的关键路径与回归门禁项",
                ],
            },
        }

        assignments: dict[str, dict[str, Any]] = {}
        for cli, meta in specs.items():
            is_lead = cli == lead_cli
            w = float(probs.get(cli, probs.get("codex_review", 0.25) if cli == "codex" else 0.25))
            role_tag = "主攻领衔视角" if is_lead else "专攻互补视角"
            brief_md = (
                f"【JEV 专属分工：{meta['title_zh']}（{role_tag} · 权重 {w:.2f}）】\n"
                f"- 职责聚焦：{meta['focus']}\n"
                f"- 分工边界：{meta['avoid']}\n"
                f"- 必交产物：\n"
                + "\n".join(f"  {i + 1}. {d}" for i, d in enumerate(meta["deliverables"]))
            )
            assignments[cli] = {
                **meta,
                "role_tag": role_tag,
                "weight_prob": round(w, 3),
                "is_lead": is_lead,
                "brief_markdown": brief_md,
            }

        lead_label = AGENT_LABELS_ZH.get(lead_cli, lead_cli)
        summary_lines = [
            f"JEV 三端分工完成（主领衔方向：{lead_label}，原因为：{base.get('reason_zh', '')}）",
            "",
            *[assignments[c]["brief_markdown"] for c in ("codex", "claude", "agy")],
        ]
        base["dispatch_mode"] = "tri_split"
        base["lead_cli"] = lead_cli
        base["assignments"] = assignments
        base["summary_markdown"] = "\n\n".join(summary_lines)
        return base
