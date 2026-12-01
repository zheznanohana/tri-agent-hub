"""Streaming CLI runners with cancellation and quota-aware fallback."""
from __future__ import annotations

import json
import os
import queue
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import (
    AGY_BIN, CHILD_MCP_CONFIG, CLAUDE_BIN, CODEX_BIN, FALLBACK_CHAINS,
    TOKENPLAN_CLI, TOKENPLAN_PYTHON,
)


@dataclass
class RunResult:
    exit_code: int
    output_text: str
    error_message: str | None
    agent_used: str
    model_used: str
    effort_used: str
    fallback_used: bool = False
    fallback_from: str | None = None
    duration_ms: int = 0


def _terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


class CancelController:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._proc: subprocess.Popen | None = None

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            proc = self._proc
        if proc is not None:
            _terminate(proc)

    def is_cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def register_proc(self, proc: subprocess.Popen | None) -> None:
        with self._lock:
            self._proc = proc
            cancelled = self._cancelled
        if cancelled and proc is not None:
            _terminate(proc)


StreamCallback = Callable[[str, str], None]


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    env['TRI_AGENT_CHILD'] = '1'
    return env


def is_quota_or_rate_error(text: str, exit_code: int) -> bool:
    return bool(re.search(
        r'\b429\b|rate[\s_-]*limit|quota[\s_-]*(?:exceeded|exhausted)|'
        r'insufficient[\s_-]*quota|credit[\s_-]*balance|overloaded|'
        r'too many requests|resource[\s_-]*exhausted|usage limit|'
        r'insufficient credits|out of credits|额度不足|额度耗尽|限流',
        text, re.IGNORECASE,
    ))


def build_cli_command(
    agent: str, prompt: str, isolation: str, model: str | None,
    effort: str, out_file: Path | None = None,
) -> list[str]:
    readonly = isolation == 'readonly'
    if agent == 'claude':
        cmd = [str(CLAUDE_BIN), '-p', prompt, '--output-format', 'stream-json',
               '--include-partial-messages', '--verbose', '--strict-mcp-config',
               '--mcp-config', str(CHILD_MCP_CONFIG), '--permission-mode',
               'plan' if readonly else 'acceptEdits']
        if model:
            cmd += ['--model', model]
        if effort:
            cmd += ['--effort', effort]
        return cmd
    if agent == 'codex':
        cmd = [str(CODEX_BIN), 'exec', '--skip-git-repo-check', '--ephemeral',
               '--json', '-c', 'mcp_servers.tri-agent-bridge.enabled=false',
               '--sandbox', 'read-only' if readonly else 'workspace-write']
        if model:
            cmd += ['-m', model]
        if effort:
            cmd += ['-c', f'model_reasoning_effort="{effort}"']
        if out_file is not None:
            cmd += ['-o', str(out_file)]
        return cmd + [prompt]
    if agent == 'codex_review':
        if not prompt.strip() or prompt.strip() == '--uncommitted':
            return [str(CODEX_BIN), 'review', '-c',
                    'mcp_servers.tri-agent-bridge.enabled=false', '--uncommitted']
        review_prompt = (
            "请以独立只读 QA/代码审查员身份检查当前工作区（执行 git status / git diff --stat 并抽检关键文件与测试命令），"
            "严格按下方检查项审核；若发现阻断问题请明确输出 REJECT 并给出修复项，若无阻断问题请输出 PASS 与审阅摘要：\n\n"
            + prompt
        )
        return [str(CODEX_BIN), 'exec', '--skip-git-repo-check', '--ephemeral',
                '--json', '-c', 'mcp_servers.tri-agent-bridge.enabled=false',
                '--sandbox', 'read-only', review_prompt]
    if agent == 'agy':
        cmd = [str(AGY_BIN), '-p', prompt, '--output-format', 'stream-json',
               '--print-timeout', '180s', '--mode', 'plan' if readonly else 'accept-edits']
        if readonly:
            cmd += ['--sandbox']
        if model:
            cmd += ['--model', model]
            # AGY's default model rejects --effort; only pass it with an explicit model.
            if effort:
                cmd += ['--effort', effort]
        return cmd
    if agent == 'tokenplan':
        return [str(TOKENPLAN_PYTHON), str(TOKENPLAN_CLI),
                'decision' if model == 'decision' else 'chat', prompt,
                '--model', model or 'deepseek-v3.2']
    raise ValueError(f'Unknown agent: {agent}')


def _text_content(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = [_text_content(part) for part in value]
        return ''.join(part for part in parts if part is not None) or None
    if isinstance(value, dict):
        for key in ('text', 'content', 'message'):
            if key in value:
                result = _text_content(value[key])
                if result is not None:
                    return result
    return None


def _extract_text_from_line(agent: str, line: str) -> tuple[str | None, str | None]:
    try:
        event = json.loads(line)
    except (ValueError, TypeError):
        return line, None
    if not isinstance(event, dict):
        return line, None
    kind = event.get('type')
    text = None
    if kind == 'stream_event' and isinstance(event.get('event'), dict):
        _, text = _extract_text_from_line(agent, json.dumps(event['event']))
    elif kind == 'content_block_delta':
        delta = event.get('delta', {})
        if isinstance(delta, dict) and delta.get('type') in (None, 'text_delta'):
            text = _text_content(delta)
    elif kind in ('assistant', 'agent_message', 'message'):
        text = _text_content(event.get('message', event.get('content', event.get('text'))))
    elif kind == 'result':
        text = _text_content(event.get('result'))
    elif kind == 'item.completed':
        item = event.get('item')
        if isinstance(item, dict) and item.get('type') in ('agent_message', 'message'):
            text = _text_content(item)
    return (text if text is not None else line), text


def run_agent_streaming(
    agent: str, prompt: str, cwd: Path, isolation: str = 'readonly',
    model: str | None = None, effort: str = 'high', timeout_sec: int = 180,
    on_line: StreamCallback | None = None, cancel_ctrl: CancelController | None = None,
    enable_fallback: bool = True, log_file: Path | None = None,
) -> RunResult:
    started = time.monotonic()
    deadline = started + timeout_sec
    controller = cancel_ctrl if cancel_ctrl is not None else CancelController()
    log = None
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log = log_file.open('a', encoding='utf-8')

    def emit(stream: str, text: str) -> None:
        if log is not None:
            log.write(f'[{stream}] {text}')
            if not text.endswith('\n'):
                log.write('\n')
            log.flush()
        if on_line is not None:
            on_line(stream, text)

    def attempt(name: str, selected_model: str | None, task: str) -> tuple[RunResult, bool, str]:
        used_model = selected_model or ('deepseek-v3.2' if name == 'tokenplan' else '')
        result = RunResult(-1, '', None, name, used_model, effort)
        if controller.is_cancelled():
            result.exit_code, result.error_message = 130, 'Cancelled'
            return result, False, ''
        if time.monotonic() >= deadline:
            result.exit_code, result.error_message = 124, 'Timed out'
            return result, False, ''
        command = build_cli_command(name, task, isolation, selected_model, effort)
        if name == 'agy':
            command[command.index('--print-timeout') + 1] = f'{timeout_sec}s'
        try:
            proc = subprocess.Popen(command, cwd=cwd, start_new_session=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, bufsize=1, env=_child_env(),
                                    encoding='utf-8', errors='replace')
        except OSError as exc:
            result.error_message = str(exc)
            result.exit_code = 127 if isinstance(exc, FileNotFoundError) else 126
            emit('system', result.error_message)
            return result, isinstance(exc, FileNotFoundError), str(exc)
        events: queue.Queue[tuple[str, str | None]] = queue.Queue()

        def read(stream: str, pipe) -> None:
            try:
                for line in pipe:
                    events.put((stream, line))
            finally:
                pipe.close()
                events.put((stream, None))

        readers = [threading.Thread(target=read, args=(stream, pipe), daemon=True)
                   for stream, pipe in (('stdout', proc.stdout), ('stderr', proc.stderr))]
        raw_lines: list[str] = []
        plain_lines: list[str] = []
        assistant = ''
        closed = 0
        try:
            for reader in readers:
                reader.start()
            controller.register_proc(proc)
            while closed < 2 or proc.poll() is None:
                if result.error_message is None:
                    if controller.is_cancelled():
                        result.exit_code, result.error_message = 130, 'Cancelled'
                        _terminate(proc)
                    elif time.monotonic() >= deadline:
                        result.exit_code, result.error_message = 124, 'Timed out'
                        _terminate(proc)
                try:
                    stream, line = events.get(timeout=0.05)
                except queue.Empty:
                    if result.error_message is not None and proc.poll() is not None:
                        break
                    continue
                if line is None:
                    closed += 1
                    continue
                raw_lines.append(line)
                display, extracted = _extract_text_from_line(name, line)
                if display is not None:
                    emit(stream, display)
                if stream == 'stdout':
                    if extracted is not None:
                        # Full assistant/result snapshots may repeat streamed deltas.
                        try:
                            event = json.loads(line)
                        except ValueError:
                            event = {}
                        is_delta = event.get('type') == 'content_block_delta' or (
                            event.get('type') == 'stream_event' and
                            isinstance(event.get('event'), dict) and
                            event['event'].get('type') == 'content_block_delta')
                        if is_delta:
                            assistant += extracted
                        elif extracted != assistant:
                            if extracted.startswith(assistant):
                                assistant = extracted
                            elif not assistant.endswith(extracted):
                                assistant += ('\n' if assistant else '') + extracted
                    else:
                        plain_lines.append(line)
            proc.wait()
            if result.error_message is None:
                result.exit_code = proc.returncode
                if proc.returncode:
                    result.error_message = ''.join(raw_lines).strip() or f'{name} exited with {proc.returncode}'
            result.output_text = assistant if assistant else ''.join(plain_lines)
        finally:
            controller.register_proc(None)
            if proc.poll() is None:
                _terminate(proc)
            for reader in readers:
                reader.join(timeout=0.1)
        return result, False, ''.join(raw_lines)

    try:
        result, missing, raw = attempt(agent, model, prompt)
        if (enable_fallback and result.exit_code != 0 and
                (missing or is_quota_or_rate_error(raw, result.exit_code))):
            for fallback in FALLBACK_CHAINS.get(agent, []):
                if controller.is_cancelled() or time.monotonic() >= deadline:
                    break
                name = fallback['agent'] if isinstance(fallback, dict) else fallback
                fallback_model = fallback.get('model') or None if isinstance(fallback, dict) else None
                task = prompt
                emit('system', f'Fallback: {agent} -> {name}')
                if name == 'tokenplan':
                    notice = ('TokenPlan 降级：仅提供文本建议，不能访问本地仓库或执行工具；'
                              '不要声称已读取文件、修改代码或运行验证。')
                    emit('system', notice)
                    task = notice + '\n\n' + prompt
                result, missing, raw = attempt(name, fallback_model, task)
                result.fallback_used = True
                result.fallback_from = agent
                if result.exit_code == 0 or not (missing or is_quota_or_rate_error(raw, result.exit_code)):
                    break
        result.duration_ms = int((time.monotonic() - started) * 1000)
        return result
    finally:
        if log is not None:
            log.close()
