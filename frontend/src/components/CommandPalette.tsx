import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { create } from "zustand";
import { FolderOpen, Gauge, Play, X } from "lucide-react";
import { hasNativeBridge, pickDirectoryNative, type DispatchRunBody } from "../api/client";
import { useHubStore } from "../store/useHubStore";
import type { IsolationMode, JevDecision } from "../types/schema";

export type DispatchMode = "auto" | "template" | "single";

export interface DispatchPrefill {
  mode?: DispatchMode;
  graphId?: string;
  cwd?: string;
  task?: string;
}

/** 供侧栏等外部组件预填派发框（如「按此图运行」）。 */
export const useDispatchPrefill = create<{ prefill: DispatchPrefill | null; set: (p: DispatchPrefill | null) => void }>()(
  (set) => ({ prefill: null, set: (prefill) => set({ prefill }) }),
);

export function openDispatch(prefill: DispatchPrefill = {}) {
  useDispatchPrefill.getState().set(prefill);
  useHubStore.getState().setCommandPaletteOpen(true);
}

const MODE_OPTIONS: Array<{ value: DispatchMode; label: string; hint: string }> = [
  { value: "auto", label: "智能路由", hint: "由 JEV 自动判断委托对象与隔离模式" },
  { value: "template", label: "预设模板", hint: "按指定工作流模板逐节点执行" },
  { value: "single", label: "单模型对比", hint: "固定一个 Agent 与模型，便于与自动路由结果对比" },
];

const AGENT_FALLBACK: Array<{ id: string; label: string }> = [
  { id: "codex_review", label: "Codex 审查" },
  { id: "codex", label: "Codex" },
  { id: "claude", label: "Claude" },
  { id: "agy", label: "Antigravity" },
];

const ISOLATION_LABEL: Record<IsolationMode, string> = { readonly: "只读", worktree: "隔离工作树" };

const pct = (v: number | undefined | null) => `${Math.round((v ?? 0) * 100)}%`;

function agentColorKey(agent: string): string {
  if (agent.startsWith("codex")) return "codex";
  if (["claude", "agy", "jev", "tokenplan"].includes(agent)) return agent;
  return "system";
}

function ProbabilityBar({ label, value, agent, threshold }: { label: string; value: number; agent: string; threshold?: number }) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: "96px 1fr 44px", alignItems: "center", gap: "var(--sp-2)" }}>
      <span className="caption" style={{ display: "flex", alignItems: "center", gap: 6 }} data-agent={agentColorKey(agent)}>
        <span className="agent-dot" aria-hidden />
        {label}
      </span>
      <div
        role="meter"
        aria-label={`${label}概率`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(value * 100)}
        data-agent={agentColorKey(agent)}
        style={{ position: "relative", height: 6, borderRadius: 3, background: "var(--bg-hover)" }}
      >
        <div
          style={{
            width: pct(value),
            height: "100%",
            borderRadius: 3,
            background: "var(--agent-color, var(--accent))",
            transition: "width var(--dur-base) var(--ease-standard)",
          }}
        />
        {threshold !== undefined && (
          <div
            aria-hidden
            title={`阈值 ${pct(threshold)}`}
            style={{
              position: "absolute",
              left: pct(threshold),
              top: -3,
              bottom: -3,
              width: 1.5,
              background: "var(--text-primary)",
              opacity: 0.6,
            }}
          />
        )}
      </div>
      <span className="caption tabular" style={{ textAlign: "right" }}>
        {pct(value)}
      </span>
    </div>
  );
}

export default function CommandPalette() {
  const open = useHubStore((s) => s.commandPaletteOpen);
  const setOpen = useHubStore((s) => s.setCommandPaletteOpen);
  const graphs = useHubStore((s) => s.graphs);
  const health = useHubStore((s) => s.health);
  const selectedRun = useHubStore((s) => (s.selectedRunId ? s.runsById[s.selectedRunId] : undefined));
  const previewJev = useHubStore((s) => s.previewJev);
  const dispatchRun = useHubStore((s) => s.dispatchRun);
  const pinnedContext = useHubStore((s) => s.pinnedContext);
  const clearPinnedContext = useHubStore((s) => s.clearPinnedContext);
  const prefill = useDispatchPrefill((s) => s.prefill);
  const clearPrefill = useDispatchPrefill((s) => s.set);

  const [task, setTask] = useState("");
  const [cwd, setCwd] = useState("");
  const [mode, setMode] = useState<DispatchMode>("auto");
  const [graphId, setGraphId] = useState("");
  const [singleAgent, setSingleAgent] = useState("claude");
  const [singleModel, setSingleModel] = useState("");
  const [decision, setDecision] = useState<JevDecision | null>(null);
  const [overrideAgent, setOverrideAgent] = useState("");
  const [overrideMode, setOverrideMode] = useState<IsolationMode | "">("");
  const [busy, setBusy] = useState<"preview" | "run" | "pick" | null>(null);
  const [pickHint, setPickHint] = useState<string | null>(null);
  const taskRef = useRef<HTMLTextAreaElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);

  // ⌘K 全局切换
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen(!useHubStore.getState().commandPaletteOpen);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setOpen]);

  // 打开时初始化/应用预填
  useEffect(() => {
    if (!open) return;
    const p = prefill ?? {};
    setMode(p.mode ?? (p.graphId ? "template" : "auto"));
    if (p.graphId) setGraphId(p.graphId);
    setCwd((prev) => p.cwd ?? (prev || selectedRun?.cwd || ""));
    if (p.task !== undefined) setTask(p.task);
    setDecision(null);
    setOverrideAgent("");
    setOverrideMode("");
    setPickHint(null);
    clearPrefill(null);
    requestAnimationFrame(() => taskRef.current?.focus());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const catalog = health?.model_catalog ?? {};
  const agentOptions = useMemo(() => {
    const ids = Object.keys(catalog);
    if (!ids.length) return AGENT_FALLBACK;
    return ids.map((id) => ({ id, label: catalog[id].label_zh || id }));
  }, [catalog]);
  const modelsOfAgent = catalog[singleAgent]?.models ?? [];
  const agentLabel = (id: string) => agentOptions.find((a) => a.id === id)?.label ?? id;
  const presets = graphs.filter((g) => g.is_preset);
  const userGraphs = graphs.filter((g) => !g.is_preset);

  useEffect(() => {
    if (mode === "template" && !graphId && graphs.length) setGraphId(graphs[0].id);
  }, [mode, graphId, graphs]);

  if (!open) return null;

  const close = () => setOpen(false);
  const canSubmit = task.trim().length > 0 && cwd.trim().length > 0 && busy === null && (mode !== "template" || !!graphId);

  async function pickDir() {
    setBusy("pick");
    setPickHint(null);
    const path = await pickDirectoryNative();
    setBusy(null);
    if (path) setCwd(path);
    else setPickHint(hasNativeBridge() ? "未选择目录，可直接手动输入路径" : "当前环境不支持原生选择，请手动输入绝对路径");
  }

  async function runPreview() {
    if (!task.trim()) return;
    setBusy("preview");
    const d = await previewJev({ task: task.trim(), cwd: cwd.trim() || undefined });
    setDecision(d);
    setBusy(null);
  }

  async function execute() {
    if (!canSubmit) return;
    const body: DispatchRunBody = { task_text: task.trim(), cwd: cwd.trim(), entry_mode: "web_dispatch" };
    if (mode === "template") body.graph_id = graphId;
    if (mode === "single") {
      body.override_agent = singleAgent;
      if (singleModel) body.model = singleModel;
    }
    if (overrideAgent) body.override_agent = overrideAgent;
    if (overrideMode) body.override_mode = overrideMode;
    if (pinnedContext.length) body.context_items = pinnedContext;
    setBusy("run");
    const run = await dispatchRun(body);
    setBusy(null);
    if (run) {
      clearPinnedContext();
      setTask("");
      setDecision(null);
      close();
    }
  }

  function onKeyDown(e: ReactKeyboardEvent<HTMLDivElement>) {
    if (e.key === "Escape") {
      e.preventDefault();
      close();
    } else if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      void execute();
    } else if (e.key === "Tab" && dialogRef.current) {
      // 简易焦点圈定
      const items = dialogRef.current.querySelectorAll<HTMLElement>(
        "button:not([disabled]), input, textarea, select, [tabindex]:not([tabindex='-1'])",
      );
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  }

  const probs = Object.entries(decision?.target_probabilities ?? {}).sort((a, b) => b[1] - a[1]);
  const threshold = decision?.threshold_used;

  const sectionStyle = { padding: "var(--sp-3) var(--sp-4)", borderTop: "0.5px solid var(--border-hairline)" } as const;
  const rowStyle = { display: "flex", alignItems: "center", gap: "var(--sp-2)" } as const;

  return (
    <>
      <div
        aria-hidden
        onClick={close}
        style={{ position: "fixed", inset: 0, zIndex: 99, background: "rgba(0,0,0,0.12)" }}
      />
      <div
        ref={dialogRef}
        className="command-palette glass-floating"
        role="dialog"
        aria-modal="true"
        aria-label="快速派发任务"
        onKeyDown={onKeyDown}
        style={{ maxHeight: "76vh" }}
      >
        <div style={{ ...rowStyle, paddingRight: "var(--sp-2)" }}>
          <textarea
            ref={taskRef}
            aria-label="任务描述"
            placeholder="描述要完成的任务……（⌘↩ 立即执行）"
            value={task}
            onChange={(e) => {
              setTask(e.target.value);
              setDecision(null);
            }}
            rows={2}
            style={{
              border: "none",
              background: "transparent",
              fontSize: "var(--fs-title3)",
              padding: "var(--sp-3) var(--sp-4)",
              minHeight: 64,
              resize: "none",
            }}
          />
          <button type="button" className="btn-plain btn-icon" aria-label="关闭快速派发" onClick={close} style={{ minHeight: 28 }}>
            <X size={16} aria-hidden />
          </button>
        </div>

        <div style={{ overflowY: "auto" }}>
          <div style={sectionStyle}>
            <label className="inspector-label" htmlFor="cp-cwd">
              目标目录
            </label>
            <div style={rowStyle}>
              <input
                id="cp-cwd"
                className="tabular"
                placeholder="/Users/…/project"
                value={cwd}
                onChange={(e) => setCwd(e.target.value)}
                spellCheck={false}
                style={{ fontFamily: "var(--font-mono)", fontSize: "var(--fs-footnote)" }}
              />
              <button
                type="button"
                aria-label="使用原生对话框选择目录"
                disabled={busy !== null}
                onClick={() => void pickDir()}
                style={{ flex: "none", minHeight: 28 }}
              >
                <FolderOpen size={14} aria-hidden />
                选择目录
              </button>
            </div>
            {pickHint && (
              <p className="caption" role="status" style={{ margin: "var(--sp-1) 0 0" }}>
                {pickHint}
              </p>
            )}
          </div>

          <div style={sectionStyle}>
            <span className="inspector-label" id="cp-mode-label">
              派发方式
            </span>
            <div className="segmented" role="radiogroup" aria-labelledby="cp-mode-label">
              {MODE_OPTIONS.map((m) => (
                <button
                  key={m.value}
                  type="button"
                  role="radio"
                  aria-checked={mode === m.value}
                  aria-pressed={mode === m.value}
                  title={m.hint}
                  style={{ minHeight: 28 }}
                  onClick={() => setMode(m.value)}
                >
                  {m.label}
                </button>
              ))}
            </div>
            <p className="caption" style={{ margin: "var(--sp-1) 0 0" }}>
              {MODE_OPTIONS.find((m) => m.value === mode)?.hint}
            </p>

            {mode === "template" && (
              <div style={{ marginTop: "var(--sp-2)" }}>
                <label className="visually-hidden" htmlFor="cp-graph">
                  工作流模板
                </label>
                <select id="cp-graph" value={graphId} onChange={(e) => setGraphId(e.target.value)}>
                  {presets.length > 0 && (
                    <optgroup label="预置模板">
                      {presets.map((g) => (
                        <option key={g.id} value={g.id}>
                          {g.name}
                        </option>
                      ))}
                    </optgroup>
                  )}
                  {userGraphs.length > 0 && (
                    <optgroup label="我的模板">
                      {userGraphs.map((g) => (
                        <option key={g.id} value={g.id}>
                          {g.name}
                        </option>
                      ))}
                    </optgroup>
                  )}
                  {graphs.length === 0 && <option value="">暂无可用模板</option>}
                </select>
              </div>
            )}

            {mode === "single" && (
              <div style={{ ...rowStyle, marginTop: "var(--sp-2)" }}>
                <select
                  aria-label="指定 Agent"
                  value={singleAgent}
                  onChange={(e) => {
                    setSingleAgent(e.target.value);
                    setSingleModel("");
                  }}
                >
                  {agentOptions.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.label}
                    </option>
                  ))}
                </select>
                <select aria-label="指定模型" value={singleModel} onChange={(e) => setSingleModel(e.target.value)}>
                  <option value="">默认模型</option>
                  {modelsOfAgent.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>

          {decision && (
            <div style={sectionStyle} aria-live="polite">
              <div style={{ ...rowStyle, justifyContent: "space-between", marginBottom: "var(--sp-2)" }}>
                <span className="inspector-label" style={{ margin: 0 }}>
                  JEV 预判
                </span>
                <span className="caption tabular">
                  {decision.latency_ms !== undefined ? `${Math.round(decision.latency_ms)} ms` : ""}
                  {decision.fallback_used ? " · 已降级" : ""}
                </span>
              </div>

              <div style={{ display: "grid", gap: "var(--sp-2)" }}>
                <ProbabilityBar
                  label="委托概率"
                  agent="jev"
                  value={decision.should_delegate_prob ?? 0}
                  threshold={threshold}
                />
                {probs.map(([agent, p]) => (
                  <ProbabilityBar key={agent} label={agentLabel(agent)} agent={agent} value={p} />
                ))}
              </div>

              <p className="caption" style={{ margin: "var(--sp-2) 0 0" }}>
                {decision.should_delegate ? "建议委托" : "建议不委托"}
                {decision.target_agent ? ` → ${agentLabel(decision.target_agent)}` : ""}
                {decision.recommended_mode ? ` · ${ISOLATION_LABEL[decision.recommended_mode]}` : ""}
                {threshold !== undefined ? ` · 阈值 ${pct(threshold)}` : ""}
              </p>
              {decision.reason_zh && (
                <p style={{ margin: "var(--sp-1) 0 0", fontSize: "var(--fs-footnote)", lineHeight: "var(--lh-body)" }}>
                  {decision.reason_zh}
                </p>
              )}
              {decision.fallback_used && decision.fallback_reason && (
                <p className="caption" style={{ margin: "var(--sp-1) 0 0", color: "var(--status-waiting-text)" }}>
                  降级原因：{decision.fallback_reason}
                </p>
              )}

              <div style={{ ...rowStyle, marginTop: "var(--sp-3)" }}>
                <select aria-label="手动覆写 Agent" value={overrideAgent} onChange={(e) => setOverrideAgent(e.target.value)}>
                  <option value="">采用 JEV 建议的 Agent</option>
                  {agentOptions.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.label}
                    </option>
                  ))}
                </select>
                <select
                  aria-label="手动覆写隔离模式"
                  value={overrideMode}
                  onChange={(e) => setOverrideMode(e.target.value as IsolationMode | "")}
                >
                  <option value="">采用 JEV 建议的模式</option>
                  <option value="readonly">只读</option>
                  <option value="worktree">隔离工作树</option>
                </select>
              </div>
            </div>
          )}
        </div>

        <div style={{ ...sectionStyle, ...rowStyle, justifyContent: "flex-end" }}>
          <button
            type="button"
            aria-label="JEV 预判分析：查看委托概率与理由"
            disabled={!task.trim() || busy !== null}
            aria-busy={busy === "preview"}
            onClick={() => void runPreview()}
            style={{ minHeight: 28 }}
          >
            <Gauge size={14} aria-hidden />
            {busy === "preview" ? "分析中…" : "JEV 预判分析"}
          </button>
          <button
            type="button"
            className="btn-primary"
            aria-label="立即执行任务，快捷键 Command 回车"
            aria-keyshortcuts="Meta+Enter"
            disabled={!canSubmit}
            aria-busy={busy === "run"}
            onClick={() => void execute()}
            style={{ minHeight: 28 }}
          >
            <Play size={14} aria-hidden />
            {busy === "run" ? "派发中…" : "立即执行"}
          </button>
        </div>
      </div>
    </>
  );
}
