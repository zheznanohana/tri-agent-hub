import { useEffect, useMemo, useState } from "react";
import {
  BookOpen,
  Check,
  Copy,
  Download,
  GitBranch,
  GitCommitHorizontal,
  Play,
  Plus,
  RotateCcw,
  Search,
  ShieldAlert,
  Trash2,
  Undo2,
} from "lucide-react";
import { api, type ArtifactDiffPayload } from "../api/client";
import { useHubStore, type InspectorTab } from "../store/useHubStore";
import type { AcceptanceCheck, AgentName, EffortLevel, NodeAttempt, NodeKind } from "../types/schema";

const TABS: Array<{ id: InspectorTab; label: string }> = [
  { id: "prompt", label: "提示词与模型" },
  { id: "decision", label: "决策与验收" },
  { id: "artifacts", label: "产物与 Diff" },
  { id: "memory", label: "记忆与检索" },
];

const NODE_KIND_OPTIONS: Array<{ id: NodeKind; label: string }> = [
  { id: "memory_read", label: "记忆检索" },
  { id: "jev_route", label: "JEV 智能路由" },
  { id: "planner", label: "方案规划" },
  { id: "agent_exec", label: "Agent 协同执行" },
  { id: "code_review", label: "交叉审查" },
  { id: "human_gate", label: "人工审批门禁" },
  { id: "memory_write", label: "记忆沉淀归档" },
];

function formatDiffLines(diffText: string) {
  const lines = diffText.split("\n");
  return lines.map((line, idx) => {
    const isAdd = line.startsWith("+") && !line.startsWith("+++");
    const isDel = line.startsWith("-") && !line.startsWith("---");
    const isHunk = line.startsWith("@@") || line.startsWith("diff --git");
    if (isHunk) {
      return (
        <div key={idx} className="diff-hunk">
          {line}
        </div>
      );
    }
    return (
      <div key={idx} className={`diff-line ${isAdd ? "is-add" : isDel ? "is-del" : ""}`}>
        <span className="ln">{idx + 1}</span>
        <span className="ln" />
        <span className="sign">{isAdd ? "+" : isDel ? "-" : " "}</span>
        <span>{isAdd || isDel ? line.slice(1) : line}</span>
      </div>
    );
  });
}

export default function Inspector() {
  const activeTab = useHubStore((s) => s.activeInspectorTab);
  const setTab = useHubStore((s) => s.setInspectorTab);
  const selectedRunId = useHubStore((s) => s.selectedRunId);
  const selectedNodeId = useHubStore((s) => s.selectedNodeId);
  const selectedArtifactId = useHubStore((s) => s.selectedArtifactId);
  const selectedScopeId = useHubStore((s) => s.selectedScopeId);
  const runDetailsById = useHubStore((s) => s.runDetailsById);
  const runsById = useHubStore((s) => s.runsById);
  const graphs = useHubStore((s) => s.graphs);
  const draftSpec = useHubStore((s) => s.draftSpec);
  const health = useHubStore((s) => s.health);
  const ragHits = useHubStore((s) => s.ragHits);

  const updateDraftSpec = useHubStore((s) => s.updateDraftSpec);
  const rerunNode = useHubStore((s) => s.rerunNode);
  const resolveGate = useHubStore((s) => s.resolveGate);
  const rollbackArtifact = useHubStore((s) => s.rollbackArtifact);
  const applyArtifact = useHubStore((s) => s.applyArtifact);
  const revertApply = useHubStore((s) => s.revertApply);
  const searchRag = useHubStore((s) => s.searchRag);
  const pinnedContext = useHubStore((s) => s.pinnedContext);
  const pinContext = useHubStore((s) => s.pinContext);
  const clearPinnedContext = useHubStore((s) => s.clearPinnedContext);
  const setError = useHubStore((s) => s.setError);

  const isEditing = draftSpec !== null;
  const run = !isEditing && selectedRunId ? runsById[selectedRunId] : undefined;
  const detail = !isEditing && selectedRunId ? runDetailsById[selectedRunId] : undefined;
  const previewGraph = draftSpec ?? detail?.run.spec_snapshot ?? run?.spec_snapshot ?? graphs[0];

  const attemptsForNode = useMemo(() => {
    const all = detail?.attempts ?? [];
    const targetId = selectedNodeId ?? all[0]?.node_id;
    return all.filter((a) => a.node_id === targetId).sort((a, b) => a.attempt_no - b.attempt_no);
  }, [detail, selectedNodeId]);

  const [selectedAttemptIdx, setSelectedAttemptIdx] = useState<number>(0);
  const [compareIdx, setCompareIdx] = useState<number | null>(null);
  const [promptViewMode, setPromptViewMode] = useState<"resolved" | "template">("resolved");
  const [rerunPrompt, setRerunPrompt] = useState("");
  const [rerunAgent, setRerunAgent] = useState("");
  const [rerunModel, setRerunModel] = useState("");
  const [rerunEffort, setRerunEffort] = useState("high");
  const [copied, setCopied] = useState(false);

  const [gateComment, setGateComment] = useState("");
  const [diffPayload, setDiffPayload] = useState<ArtifactDiffPayload | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);

  const [ragQuery, setRagQuery] = useState("");
  const [ragSources, setRagSources] = useState<Array<"basic-memory" | "repo" | "tokenplan-search">>([
    "basic-memory",
    "repo",
  ]);
  const [noteTitle, setNoteTitle] = useState("");
  const [noteContent, setNoteContent] = useState("");
  const [noteSavedMsg, setNoteSavedMsg] = useState<string | null>(null);

  useEffect(() => {
    if (attemptsForNode.length > 0) {
      setSelectedAttemptIdx(attemptsForNode.length - 1);
      const latest = attemptsForNode[attemptsForNode.length - 1];
      setRerunPrompt(latest.prompt_template || "");
      setRerunAgent(latest.agent || "codex");
      setRerunModel(latest.model || "");
      setRerunEffort(latest.effort || "high");
      setCompareIdx(attemptsForNode.length > 1 ? attemptsForNode.length - 2 : null);
    } else {
      setCompareIdx(null);
    }
  }, [attemptsForNode]);

  const activeArtifact = useMemo(() => {
    const arts = detail?.artifacts ?? [];
    if (!arts.length) return null;
    if (selectedArtifactId) {
      const exact = arts.find((a) => a.id === selectedArtifactId);
      if (exact) return exact;
    }
    if (selectedNodeId) {
      const byNode = arts.filter((a) => a.node_id === selectedNodeId);
      if (byNode.length) return byNode[byNode.length - 1];
    }
    return arts[arts.length - 1];
  }, [detail, selectedArtifactId, selectedNodeId]);

  useEffect(() => {
    if (!activeArtifact) {
      setDiffPayload(null);
      return;
    }
    let alive = true;
    setDiffLoading(true);
    api
      .artifactDiff(activeArtifact.id)
      .then((res) => {
        if (alive) setDiffPayload(res);
      })
      .catch(() => {
        if (alive) setDiffPayload(null);
      })
      .finally(() => {
        if (alive) setDiffLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [activeArtifact?.id]);

  const activeAttempt: NodeAttempt | undefined = attemptsForNode[selectedAttemptIdx];
  const compareAttempt: NodeAttempt | undefined = compareIdx !== null ? attemptsForNode[compareIdx] : undefined;
  const specNode = previewGraph?.nodes.find((n) => n.id === (selectedNodeId ?? activeAttempt?.node_id));
  const activeScope = previewGraph?.scopes.find((s) => s.id === selectedScopeId) ?? previewGraph?.scopes[0];
  const scopeResult = activeScope && detail ? detail.scope_results[activeScope.id] : undefined;

  async function copyPrompt(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* ignore */
    }
  }

  async function doExportMarkdown() {
    if (!run) return;
    try {
      const { markdown } = await api.exportMarkdown(run.id);
      const blob = new Blob([markdown], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${run.id}-复盘.md`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function doSaveMemory() {
    if (!noteTitle.trim() || !noteContent.trim()) return;
    setNoteSavedMsg(null);
    try {
      const res = (await api.writeMemoryNote({
        title: noteTitle.trim(),
        content: noteContent.trim(),
      })) as { path?: string };
      setNoteSavedMsg(`已存入 basic-memory：${res.path ?? "完成"}`);
      setNoteTitle("");
      setNoteContent("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function doSnapshotArtifact() {
    if (!activeArtifact || !selectedRunId) return;
    try {
      await api.snapshotArtifact(activeArtifact.id);
      await useHubStore.getState().loadRunDetail(selectedRunId);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  const catalog = health?.model_catalog ?? {};
  const agentModels = catalog[rerunAgent]?.models ?? [];
  const agentEfforts = catalog[rerunAgent]?.efforts ?? ["low", "medium", "high", "xhigh", "max"];

  const editNodeModels = specNode ? catalog[specNode.model_spec.agent]?.models ?? [] : [];
  const editNodeEfforts = specNode
    ? catalog[specNode.model_spec.agent]?.efforts ?? ["low", "medium", "high", "xhigh", "max"]
    : [];

  return (
    <aside className="inspector" aria-label="详情检查器">
      <div className="inspector-tabs" role="tablist" aria-label="检查器标签页">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={activeTab === t.id}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div className="inspector-body">
        {/* TAB 1: Template Node Editor OR Runtime Prompt/Attempt View */}
        {activeTab === "prompt" && isEditing && draftSpec && (
          <div>
            {!specNode ? (
              <div className="empty-state">
                <div className="empty-state-title">选择节点进行编辑</div>
                <p>在画布中点击任意节点，配置它的类型、执行模型、档位、隔离模式、连线与提示词模板。</p>
              </div>
            ) : (
              <>
                <div className="inspector-section">
                  <span className="inspector-label">节点名称</span>
                  <input
                    value={specNode.title}
                    onChange={(e) =>
                      updateDraftSpec((s) => {
                        const target = s.nodes.find((n) => n.id === specNode.id);
                        if (target) target.title = e.target.value;
                        return s;
                      })
                    }
                  />
                </div>

                <div className="inspector-section" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                  <div>
                    <span className="inspector-label">节点类型</span>
                    <select
                      value={specNode.kind}
                      onChange={(e) =>
                        updateDraftSpec((s) => {
                          const target = s.nodes.find((n) => n.id === specNode.id);
                          if (target) {
                            target.kind = e.target.value as NodeKind;
                            if (!["agent_exec"].includes(target.kind)) target.isolation = "readonly";
                          }
                          return s;
                        })
                      }
                    >
                      {NODE_KIND_OPTIONS.map((k) => (
                        <option key={k.id} value={k.id}>
                          {k.label}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <span className="inspector-label">隔离模式</span>
                    <select
                      value={specNode.isolation}
                      onChange={(e) =>
                        updateDraftSpec((s) => {
                          const target = s.nodes.find((n) => n.id === specNode.id);
                          if (target) target.isolation = e.target.value as "readonly" | "worktree";
                          return s;
                        })
                      }
                    >
                      <option value="readonly">只读</option>
                      <option value="worktree">隔离 Worktree</option>
                    </select>
                  </div>
                </div>

                <div className="inspector-section" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                  <div>
                    <span className="inspector-label">执行 Agent</span>
                    <select
                      value={specNode.model_spec.agent}
                      onChange={(e) =>
                        updateDraftSpec((s) => {
                          const target = s.nodes.find((n) => n.id === specNode.id);
                          if (target) {
                            target.model_spec.agent = e.target.value as AgentName;
                            target.model_spec.model = null;
                          }
                          return s;
                        })
                      }
                    >
                      <option value="codex">Codex (6.2sol)</option>
                      <option value="claude">Claude (Opus 5.5)</option>
                      <option value="codex_review">Codex 审阅</option>
                      <option value="agy">Antigravity (AGY)</option>
                      <option value="tokenplan">TokenPlan (千问/DeepSeek)</option>
                      <option value="jev">TypeSafe JEV</option>
                      <option value="system">系统 / 人工门禁</option>
                    </select>
                  </div>
                  <div>
                    <span className="inspector-label">推理档位</span>
                    <select
                      value={specNode.model_spec.effort}
                      onChange={(e) =>
                        updateDraftSpec((s) => {
                          const target = s.nodes.find((n) => n.id === specNode.id);
                          if (target) target.model_spec.effort = e.target.value as EffortLevel;
                          return s;
                        })
                      }
                    >
                      {editNodeEfforts.map((ef) => (
                        <option key={ef} value={ef}>
                          {ef}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                {editNodeModels.length > 0 && (
                  <div className="inspector-section">
                    <span className="inspector-label">具体模型</span>
                    <select
                      value={specNode.model_spec.model ?? ""}
                      onChange={(e) =>
                        updateDraftSpec((s) => {
                          const target = s.nodes.find((n) => n.id === specNode.id);
                          if (target) target.model_spec.model = e.target.value || null;
                          return s;
                        })
                      }
                    >
                      {editNodeModels.map((m) => (
                        <option key={m.id} value={m.id}>
                          {m.label}
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                <div className="inspector-section">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 6, marginBottom: 6 }}>
                    <span className="inspector-label" style={{ margin: 0, whiteSpace: "nowrap" }}>
                      提示词模板
                    </span>
                    <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                      {["{{task}}", "{{context}}", "{{prev_output}}"].map((v) => (
                        <button
                          key={v}
                          type="button"
                          className="btn-tint-blue"
                          style={{ minHeight: 22, padding: "0 6px", fontSize: "10px", fontFamily: "var(--font-mono)" }}
                          onClick={() =>
                            updateDraftSpec((s) => {
                              const target = s.nodes.find((n) => n.id === specNode.id);
                              if (target) target.prompt.template = `${target.prompt.template}${target.prompt.template ? "\n" : ""}${v}`;
                              return s;
                            })
                          }
                        >
                          +{v}
                        </button>
                      ))}
                    </div>
                  </div>
                  <textarea
                    rows={5}
                    value={specNode.prompt.template}
                    onChange={(e) =>
                      updateDraftSpec((s) => {
                        const target = s.nodes.find((n) => n.id === specNode.id);
                        if (target) target.prompt.template = e.target.value;
                        return s;
                      })
                    }
                  />
                </div>

                <div className="inspector-section">
                  <span className="inspector-label">节点连接关系</span>
                  <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    {draftSpec.edges
                      .filter((e) => e.source_node === specNode.id || e.target_node === specNode.id)
                      .map((e) => {
                        const srcTitle = draftSpec.nodes.find((n) => n.id === e.source_node)?.title ?? e.source_node;
                        const dstTitle = draftSpec.nodes.find((n) => n.id === e.target_node)?.title ?? e.target_node;
                        return (
                          <div
                            key={e.id}
                            style={{
                              display: "flex",
                              justifyContent: "space-between",
                              alignItems: "center",
                              padding: "4px 8px",
                              borderRadius: "var(--radius-sm)",
                              background: "var(--bg-canvas)",
                              fontSize: "var(--fs-caption)",
                            }}
                          >
                            <span>
                              {srcTitle} → {dstTitle}
                            </span>
                            <button
                              type="button"
                              className="btn-icon"
                              style={{ width: 22, height: 22, minWidth: 22, minHeight: 22, color: "var(--red-tint-text)" }}
                              aria-label="删除连线"
                              onClick={() =>
                                updateDraftSpec((s) => {
                                  s.edges = s.edges.filter((ed) => ed.id !== e.id);
                                  return s;
                                })
                              }
                            >
                              <Trash2 size={11} aria-hidden />
                            </button>
                          </div>
                        );
                      })}
                  </div>
                </div>
              </>
            )}
          </div>
        )}

        {activeTab === "prompt" && !isEditing && (
          <div>
            {!specNode && !activeAttempt ? (
              <div className="empty-state">
                <div className="empty-state-title">未选中节点</div>
                <p>点击画布中的任意阶段节点，查看提示词模板、实际生效文本、模型档位和上下文溯源。</p>
              </div>
            ) : (
              <>
                <div className="inspector-section">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <span className="inspector-label" style={{ margin: 0 }}>
                      {specNode?.title ?? activeAttempt?.node_id}
                    </span>
                    {attemptsForNode.length > 0 && (
                      <div style={{ display: "flex", gap: 4 }}>
                        {attemptsForNode.map((a, idx) => (
                          <button
                            key={a.id}
                            type="button"
                            className={idx === selectedAttemptIdx ? "btn-primary" : ""}
                            style={{ padding: "0 8px", fontSize: "var(--fs-caption)" }}
                            onClick={() => setSelectedAttemptIdx(idx)}
                          >
                            #{a.attempt_no}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                  {activeAttempt && (
                    <p className="caption tabular" style={{ margin: "6px 0 0" }}>
                      执行器：{activeAttempt.agent} · 模型：{activeAttempt.model || "默认"} · 档位：{activeAttempt.effort} · 耗时：
                      {activeAttempt.duration_ms ?? 0}ms
                      {activeAttempt.fallback_used && `（由 ${activeAttempt.fallback_from} 降级）`}
                    </p>
                  )}
                </div>

                <div className="inspector-section">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                    <div className="segmented" role="group" aria-label="提示词视图">
                      <button
                        type="button"
                        aria-pressed={promptViewMode === "resolved"}
                        onClick={() => setPromptViewMode("resolved")}
                      >
                        实际生效文本
                      </button>
                      <button
                        type="button"
                        aria-pressed={promptViewMode === "template"}
                        onClick={() => setPromptViewMode("template")}
                      >
                        模板文本
                      </button>
                    </div>
                    <button
                      type="button"
                      className="btn-plain"
                      onClick={() =>
                        void copyPrompt(
                          promptViewMode === "resolved"
                            ? activeAttempt?.resolved_prompt ?? specNode?.prompt.template ?? ""
                            : activeAttempt?.prompt_template ?? specNode?.prompt.template ?? "",
                        )
                      }
                    >
                      {copied ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}
                      <span>{copied ? "已复制" : "复制"}</span>
                    </button>
                  </div>
                  <pre
                    className="mono"
                    style={{
                      margin: 0,
                      padding: "var(--sp-3)",
                      background: "var(--bg-canvas)",
                      borderRadius: "var(--radius-sm)",
                      whiteSpace: "pre-wrap",
                      maxHeight: 200,
                      overflow: "auto",
                    }}
                  >
                    {(promptViewMode === "resolved"
                      ? activeAttempt?.resolved_prompt ?? specNode?.prompt.template
                      : activeAttempt?.prompt_template ?? specNode?.prompt.template) || "（暂无提示词）"}
                  </pre>
                </div>

                <div className="inspector-section">
                  <span className="inspector-label">
                    注入上下文溯源（{activeAttempt?.context_provenance.length ?? 0} 项 ·{" "}
                    <span className="tabular">{activeAttempt?.context_bytes ?? 0} bytes</span>）
                  </span>
                  {activeAttempt?.context_provenance.length ? (
                    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                      {activeAttempt.context_provenance.map((c, idx) => (
                        <div
                          key={`${c.ref_id}-${idx}`}
                          style={{
                            padding: "6px 8px",
                            borderRadius: "var(--radius-sm)",
                            background: "var(--bg-canvas)",
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", fontSize: "var(--fs-caption)" }}>
                            <strong>{c.title}</strong>
                            <span className="tabular text-tertiary">
                              {c.source} · {c.byte_size}B
                            </span>
                          </div>
                          {c.snippet && (
                            <p className="caption" style={{ margin: "4px 0 0", whiteSpace: "pre-wrap" }}>
                              {c.snippet.slice(0, 180)}
                            </p>
                          )}
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="caption">本阶段未注入额外 RAG/记忆条目（可直接消费上游节点输出）。</p>
                  )}
                </div>

                {compareAttempt && activeAttempt && compareAttempt.id !== activeAttempt.id && (
                  <div className="inspector-section">
                    <span className="inspector-label">
                      尝试版本对比：#{compareAttempt.attempt_no} vs #{activeAttempt.attempt_no}
                    </span>
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                      {[compareAttempt, activeAttempt].map((a) => (
                        <div
                          key={a.id}
                          style={{
                            padding: 8,
                            borderRadius: "var(--radius-sm)",
                            background: "var(--bg-canvas)",
                          }}
                        >
                          <div className="caption tabular" style={{ fontWeight: 600 }}>
                            #{a.attempt_no} · {a.agent} ({a.effort}) · {a.duration_ms ?? 0}ms
                          </div>
                          <pre className="mono" style={{ margin: "4px 0 0", whiteSpace: "pre-wrap", maxHeight: 120, overflow: "auto" }}>
                            {(a.output_text || a.error_message || "(无)").slice(0, 500)}
                          </pre>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {run && specNode && (
                  <div className="inspector-section">
                    <span className="inspector-label">切换模型 / 档位 / 微调提示词重跑本节点</span>
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6, marginBottom: 8 }}>
                      <select
                        aria-label="重跑执行器"
                        value={rerunAgent}
                        onChange={(e) => {
                          setRerunAgent(e.target.value);
                          setRerunModel("");
                        }}
                      >
                        <option value="codex">Codex (6.2sol)</option>
                        <option value="claude">Claude (Opus 5.5)</option>
                        <option value="codex_review">Codex 审阅</option>
                        <option value="agy">AGY (Gemini 4)</option>
                        <option value="tokenplan">TokenPlan (千问/DeepSeek)</option>
                      </select>
                      <select aria-label="重跑推理档位" value={rerunEffort} onChange={(e) => setRerunEffort(e.target.value)}>
                        {agentEfforts.map((ef) => (
                          <option key={ef} value={ef}>
                            档位：{ef}
                          </option>
                        ))}
                      </select>
                    </div>
                    {agentModels.length > 0 && (
                      <select
                        aria-label="重跑具体模型"
                        value={rerunModel}
                        onChange={(e) => setRerunModel(e.target.value)}
                        style={{ marginBottom: 8 }}
                      >
                        {agentModels.map((m) => (
                          <option key={m.id} value={m.id}>
                            {m.label}
                          </option>
                        ))}
                      </select>
                    )}
                    <textarea
                      aria-label="微调重跑提示词"
                      value={rerunPrompt}
                      onChange={(e) => setRerunPrompt(e.target.value)}
                      placeholder="输入微调后的提示词…"
                    />
                    <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 8 }}>
                      <button
                        type="button"
                        className="btn-primary"
                        onClick={() =>
                          void rerunNode(run.id, specNode.id, {
                            prompt_override: rerunPrompt,
                            agent: rerunAgent,
                            model: rerunModel || undefined,
                            effort: rerunEffort,
                          })
                        }
                      >
                        <Play size={14} aria-hidden />
                        <span>以此配置生成新 Attempt</span>
                      </button>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {/* TAB 2: Template ScopeBand Editor OR Runtime JEV + Scope Gate */}
        {activeTab === "decision" && isEditing && draftSpec && (
          <div>
            {!activeScope ? (
              <div className="empty-state">
                <div className="empty-state-title">尚未框定治理区间</div>
                <p>在画布上方点击「添加治理区间」，设置从哪一步到哪一步归谁路由/监管以及产物怎么验收。</p>
              </div>
            ) : (
              <>
                <div className="inspector-section">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <span className="inspector-label" style={{ margin: 0 }}>
                      区间名称
                    </span>
                    <button
                      type="button"
                      className="btn-danger"
                      style={{ minHeight: 24, padding: "0 8px", fontSize: "var(--fs-caption)" }}
                      onClick={() =>
                        updateDraftSpec((s) => {
                          s.scopes = s.scopes.filter((sc) => sc.id !== activeScope.id);
                          return s;
                        })
                      }
                    >
                      删除区间
                    </button>
                  </div>
                  <input
                    style={{ marginTop: 6 }}
                    value={activeScope.title}
                    onChange={(e) =>
                      updateDraftSpec((s) => {
                        const sc = s.scopes.find((x) => x.id === activeScope.id);
                        if (sc) sc.title = e.target.value;
                        return s;
                      })
                    }
                  />
                </div>

                <div className="inspector-section" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                  <div>
                    <span className="inspector-label">起始节点</span>
                    <select
                      value={activeScope.from_id}
                      onChange={(e) =>
                        updateDraftSpec((s) => {
                          const sc = s.scopes.find((x) => x.id === activeScope.id);
                          if (sc) sc.from_id = e.target.value;
                          return s;
                        })
                      }
                    >
                      {draftSpec.nodes.map((n) => (
                        <option key={n.id} value={n.id}>
                          {n.title}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <span className="inspector-label">结束节点</span>
                    <select
                      value={activeScope.to_id}
                      onChange={(e) =>
                        updateDraftSpec((s) => {
                          const sc = s.scopes.find((x) => x.id === activeScope.id);
                          if (sc) sc.to_id = e.target.value;
                          return s;
                        })
                      }
                    >
                      {draftSpec.nodes.map((n) => (
                        <option key={n.id} value={n.id}>
                          {n.title}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                <div className="inspector-section" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                  <div>
                    <span className="inspector-label">监管模型</span>
                    <select
                      value={activeScope.supervisor_agent ?? ""}
                      onChange={(e) =>
                        updateDraftSpec((s) => {
                          const sc = s.scopes.find((x) => x.id === activeScope.id);
                          if (sc) sc.supervisor_agent = e.target.value || null;
                          return s;
                        })
                      }
                    >
                      <option value="">无（仅规则验收）</option>
                      <option value="codex_review">Codex Review</option>
                      <option value="claude">Claude (Opus 5.5)</option>
                      <option value="agy">AGY (Gemini 4)</option>
                    </select>
                  </div>
                  <div>
                    <span className="inspector-label">最高隔离权限</span>
                    <select
                      value={activeScope.max_isolation}
                      onChange={(e) =>
                        updateDraftSpec((s) => {
                          const sc = s.scopes.find((x) => x.id === activeScope.id);
                          if (sc) sc.max_isolation = e.target.value as "readonly" | "worktree";
                          return s;
                        })
                      }
                    >
                      <option value="readonly">仅只读</option>
                      <option value="worktree">允许 Worktree 写入</option>
                    </select>
                  </div>
                </div>

                <div className="inspector-section">
                  <label className="caption" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <input
                      type="checkbox"
                      checked={activeScope.require_human_approval}
                      onChange={(e) =>
                        updateDraftSpec((s) => {
                          const sc = s.scopes.find((x) => x.id === activeScope.id);
                          if (sc) sc.require_human_approval = e.target.checked;
                          return s;
                        })
                      }
                    />
                    出口要求人工审批通过后才能解锁下一阶段
                  </label>
                </div>

                <div className="inspector-section">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                    <span className="inspector-label" style={{ margin: 0 }}>
                      产物验收标准（{activeScope.acceptance_checks.length}）
                    </span>
                    <button
                      type="button"
                      className="btn-tint-blue"
                      style={{ minHeight: 24, padding: "0 8px", fontSize: "var(--fs-caption)" }}
                      onClick={() =>
                        updateDraftSpec((s) => {
                          const sc = s.scopes.find((x) => x.id === activeScope.id);
                          if (sc) {
                            const newChk: AcceptanceCheck = {
                              id: `chk-${Date.now().toString(36)}`,
                              type: "command",
                              label: "运行测试命令",
                              cmd: "pytest -q",
                              required: true,
                            };
                            sc.acceptance_checks.push(newChk);
                          }
                          return s;
                        })
                      }
                    >
                      <Plus size={11} aria-hidden />
                      <span>添加验收项</span>
                    </button>
                  </div>
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    {activeScope.acceptance_checks.map((chk, idx) => (
                      <div
                        key={chk.id}
                        style={{
                          padding: 8,
                          borderRadius: "var(--radius-sm)",
                          background: "var(--bg-canvas)",
                          display: "flex",
                          flexDirection: "column",
                          gap: 6,
                        }}
                      >
                        <div style={{ display: "flex", gap: 6 }}>
                          <select
                            value={chk.type}
                            onChange={(e) =>
                              updateDraftSpec((s) => {
                                const sc = s.scopes.find((x) => x.id === activeScope.id);
                                if (sc) sc.acceptance_checks[idx].type = e.target.value as AcceptanceCheck["type"];
                                return s;
                              })
                            }
                          >
                            <option value="command">命令退出码为 0</option>
                            <option value="non_empty_diff">存在有效代码改动</option>
                            <option value="path_guard">目录白名单限制</option>
                            <option value="agent_review">模型审查通过</option>
                          </select>
                          <button
                            type="button"
                            className="btn-icon"
                            style={{ color: "var(--red-tint-text)" }}
                            onClick={() =>
                              updateDraftSpec((s) => {
                                const sc = s.scopes.find((x) => x.id === activeScope.id);
                                if (sc) sc.acceptance_checks.splice(idx, 1);
                                return s;
                              })
                            }
                          >
                            <Trash2 size={12} aria-hidden />
                          </button>
                        </div>
                        <input
                          value={chk.label}
                          placeholder="验收项说明"
                          onChange={(e) =>
                            updateDraftSpec((s) => {
                              const sc = s.scopes.find((x) => x.id === activeScope.id);
                              if (sc) sc.acceptance_checks[idx].label = e.target.value;
                              return s;
                            })
                          }
                        />
                        {chk.type === "command" && (
                          <input
                            className="mono"
                            value={chk.cmd ?? ""}
                            placeholder="如：pytest -q"
                            onChange={(e) =>
                              updateDraftSpec((s) => {
                                const sc = s.scopes.find((x) => x.id === activeScope.id);
                                if (sc) sc.acceptance_checks[idx].cmd = e.target.value;
                                return s;
                              })
                            }
                          />
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              </>
            )}
          </div>
        )}

        {activeTab === "decision" && !isEditing && (
          <div>
            <div className="inspector-section">
              <span className="inspector-label">JEV System-One 路由解释</span>
              {run?.jev_decision ? (
                <div
                  style={{
                    padding: "var(--sp-3)",
                    borderRadius: "var(--radius-md)",
                    background: "var(--bg-canvas)",
                  }}
                >
                  <p style={{ margin: 0, fontWeight: 600 }}>{run.jev_decision.reason_zh || "已完成路由评估"}</p>
                  <p className="caption tabular" style={{ margin: "6px 0 0" }}>
                    模型：{run.jev_decision.model} · 延迟：{run.jev_decision.latency_ms ?? 0}ms · 委托概率：
                    {Math.round((run.jev_decision.should_delegate_prob ?? 0) * 100)}%（阈值{" "}
                    {Math.round((run.jev_decision.threshold_used ?? 0.45) * 100)}%）
                  </p>
                </div>
              ) : (
                <p className="caption">当前运行为固定模板或指定单模型执行，未经过动态 JEV 分类。</p>
              )}
            </div>

            {activeScope && (
              <div className="inspector-section">
                <span className="inspector-label">治理区间：{activeScope.title}</span>
                <p className="caption" style={{ margin: "0 0 8px" }}>
                  管辖范围：<span className="mono">{activeScope.from_id}</span> →{" "}
                  <span className="mono">{activeScope.to_id}</span> · 最高隔离权限：{activeScope.max_isolation}
                  {activeScope.supervisor_agent ? ` · 监工：${activeScope.supervisor_agent}` : ""}
                </p>

                {activeScope.acceptance_checks.length > 0 ? (
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    {activeScope.acceptance_checks.map((chk) => {
                      const res = scopeResult?.checks.find((c) => c.id === chk.id);
                      return (
                        <div
                          key={chk.id}
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                            padding: "6px 8px",
                            borderRadius: "var(--radius-sm)",
                            background: "var(--bg-canvas)",
                          }}
                        >
                          <span>{chk.label}</span>
                          <span
                            className="status-badge"
                            data-status={!res ? "muted" : res.passed ? "success" : "error"}
                          >
                            {!res ? "待核验" : res.passed ? `通过 (${res.detail})` : `未过 (${res.detail})`}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="caption">该区间未配置额外自动化硬验收命令。</p>
                )}
              </div>
            )}

            {run?.status === "waiting_gate" && (
              <div
                className="inspector-section"
                style={{
                  padding: "var(--sp-3)",
                  border: "2px solid var(--status-waiting)",
                  borderRadius: "var(--radius-md)",
                  background: "var(--bg-canvas)",
                }}
              >
                <span className="inspector-label" style={{ color: "var(--status-waiting-text)" }}>
                  <ShieldAlert size={14} style={{ verticalAlign: "text-bottom", marginRight: 4 }} />
                  等待人工门禁决策
                </span>
                <textarea
                  aria-label="审批批注或打回修改意见"
                  value={gateComment}
                  onChange={(e) => setGateComment(e.target.value)}
                  placeholder="可填写批注或驳回修改要求…"
                />
                <div style={{ display: "flex", gap: "var(--sp-2)", marginTop: 8 }}>
                  <button
                    type="button"
                    className="btn-tint-green"
                    style={{ flex: 1 }}
                    onClick={() => {
                      const gateNode =
                        run.spec_snapshot.nodes.find((n) => n.kind === "human_gate")?.id ??
                        run.active_node_id ??
                        "p2-gate";
                      void resolveGate(run.id, gateNode, { action: "approve", comment: gateComment });
                      setGateComment("");
                    }}
                  >
                    批准通过
                  </button>
                  <button
                    type="button"
                    className="btn-danger"
                    style={{ flex: 1 }}
                    onClick={() => {
                      const gateNode =
                        run.spec_snapshot.nodes.find((n) => n.kind === "human_gate")?.id ??
                        run.active_node_id ??
                        "p2-gate";
                      void resolveGate(run.id, gateNode, {
                        action: "reject",
                        comment: gateComment || "人工驳回修改",
                      });
                      setGateComment("");
                    }}
                  >
                    批注打回
                  </button>
                </div>
              </div>
            )}
          </div>
        )}

        {/* TAB 3: Artifacts, Diff, Snapshot Archive, Rollback, Apply & Revert */}
        {activeTab === "artifacts" && (
          <div>
            {!activeArtifact ? (
              <div className="empty-state">
                <div className="empty-state-title">尚无阶段产物</div>
                <p>节点执行完成后，产出将生成独立的产物格与 Git 快照记录。</p>
              </div>
            ) : (
              <>
                <div className="inspector-section">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <strong>{activeArtifact.title}</strong>
                    {activeArtifact.commit_sha && (
                      <span className="caption mono">{activeArtifact.commit_sha.slice(0, 10)}</span>
                    )}
                  </div>
                  <p className="caption" style={{ margin: "4px 0 0" }}>
                    {activeArtifact.git_snapshot_ref
                      ? `Git 快照引用：${activeArtifact.git_snapshot_ref}`
                      : "文件快照模式（非 Git 工作树变更）"}
                  </p>
                </div>

                {activeArtifact.changed_files.length > 0 && (
                  <div className="inspector-section">
                    <span className="inspector-label">变更文件（{activeArtifact.changed_files.length}）</span>
                    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                      {activeArtifact.changed_files.map((f) => (
                        <div
                          key={f.path}
                          className="mono"
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            padding: "4px 8px",
                            background: "var(--bg-canvas)",
                            borderRadius: "var(--radius-xs)",
                          }}
                        >
                          <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{f.path}</span>
                          <span>{f.status}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div className="inspector-section">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                    <span className="inspector-label" style={{ margin: 0 }}>
                      内容与 Diff 预览
                    </span>
                    {(diffPayload?.truncated || activeArtifact.truncated) && (
                      <span className="caption" style={{ color: "var(--status-waiting-text)" }}>
                        预览已截断（完整内容已归档）
                      </span>
                    )}
                  </div>
                  {diffLoading ? (
                    <p className="caption">正在读取产物内容…</p>
                  ) : diffPayload?.diff_text ? (
                    activeArtifact.kind === "diff_patch" ? (
                      <div className="diff" style={{ maxHeight: 320 }}>
                        {formatDiffLines(diffPayload.diff_text)}
                      </div>
                    ) : (
                      <pre
                        className="mono"
                        style={{
                          margin: 0,
                          padding: "var(--sp-3)",
                          background: "var(--bg-canvas)",
                          borderRadius: "var(--radius-sm)",
                          whiteSpace: "pre-wrap",
                          maxHeight: 320,
                          overflow: "auto",
                        }}
                      >
                        {diffPayload.diff_text}
                      </pre>
                    )
                  ) : (
                    <p className="caption">暂无文本/Diff 内容。</p>
                  )}
                </div>

                <div className="inspector-section" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                  <button type="button" className="btn-tint-amber" onClick={() => void doSnapshotArtifact()}>
                    <GitCommitHorizontal size={14} aria-hidden />
                    <span>存档为里程碑</span>
                  </button>
                  <button type="button" className="btn-tint-blue" onClick={() => void rollbackArtifact(activeArtifact.id)}>
                    <RotateCcw size={14} aria-hidden />
                    <span>回退到此产物续跑</span>
                  </button>
                  {activeArtifact.commit_sha && (
                    <button type="button" className="btn-primary" onClick={() => void applyArtifact(activeArtifact.id)}>
                      <GitBranch size={14} aria-hidden />
                      <span>批准合入主仓</span>
                    </button>
                  )}
                  {run?.applied_commit_sha && (
                    <button type="button" className="btn-danger" onClick={() => void revertApply(run.id)}>
                      <Undo2 size={14} aria-hidden />
                      <span>回退已合入提交</span>
                    </button>
                  )}
                </div>
              </>
            )}
          </div>
        )}

        {/* TAB 4: RAG Search, basic-memory, and Markdown Export */}
        {activeTab === "memory" && (
          <div>
            <div className="inspector-section">
              <span className="inspector-label">统一 RAG / 记忆与代码检索</span>
              <div style={{ display: "flex", gap: 6, marginBottom: 8 }}>
                <input
                  value={ragQuery}
                  onChange={(e) => setRagQuery(e.target.value)}
                  placeholder="搜索 basic-memory、当前仓库或联网检索…"
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && ragQuery.trim()) {
                      void searchRag({ query: ragQuery.trim(), cwd: run?.cwd, sources: ragSources });
                    }
                  }}
                />
                <button
                  type="button"
                  className="btn-primary"
                  style={{ flex: "none" }}
                  onClick={() =>
                    ragQuery.trim() && void searchRag({ query: ragQuery.trim(), cwd: run?.cwd, sources: ragSources })
                  }
                >
                  <Search size={14} aria-hidden />
                  <span>检索</span>
                </button>
              </div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                {(
                  [
                    ["basic-memory", "共享记忆"],
                    ["repo", "仓库代码"],
                    ["tokenplan-search", "TokenPlan 联网"],
                  ] as const
                ).map(([id, label]) => {
                  const checked = ragSources.includes(id);
                  return (
                    <label key={id} className="caption" style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() =>
                          setRagSources((prev) => (checked ? prev.filter((x) => x !== id) : [...prev, id]))
                        }
                      />
                      {label}
                    </label>
                  );
                })}
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 10 }}>
                {ragHits.map((hit, idx) => (
                  <div
                    key={`${hit.source}-${hit.ref_id}-${idx}`}
                    style={{
                      padding: 8,
                      borderRadius: "var(--radius-sm)",
                      background: "var(--bg-canvas)",
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                      <strong style={{ fontSize: "var(--fs-footnote)" }}>{hit.title}</strong>
                      <span className="caption tabular">
                        {hit.source} · {hit.byte_size}B
                      </span>
                    </div>
                    <p className="caption" style={{ margin: "4px 0 6px", whiteSpace: "pre-wrap" }}>
                      {hit.snippet.slice(0, 220)}
                    </p>
                    <button
                      type="button"
                      className="btn-tint-blue"
                      style={{ fontSize: "var(--fs-caption)" }}
                      onClick={() => pinContext(hit)}
                    >
                      + 固定为待注入上下文
                    </button>
                  </div>
                ))}
                {pinnedContext.length > 0 && (
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <span className="caption" style={{ color: "var(--status-success-text)" }}>
                      已固定 {pinnedContext.length} 条上下文供下次派发使用
                    </span>
                    <button type="button" className="btn-plain" onClick={clearPinnedContext}>
                      清空
                    </button>
                  </div>
                )}
              </div>
            </div>

            <div className="inspector-section">
              <span className="inspector-label">沉淀经验到 basic-memory</span>
              <input
                value={noteTitle}
                onChange={(e) => setNoteTitle(e.target.value)}
                placeholder="笔记标题（如：ai-hub 路由阈值经验）"
                style={{ marginBottom: 6 }}
              />
              <textarea
                value={noteContent}
                onChange={(e) => setNoteContent(e.target.value)}
                placeholder="记录本次协作的关键结论或避坑要点…"
              />
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 8 }}>
                {run ? (
                  <button type="button" onClick={() => void doExportMarkdown()}>
                    <Download size={14} aria-hidden />
                    <span>导出 Markdown 复盘</span>
                  </button>
                ) : (
                  <span />
                )}
                <button type="button" className="btn-primary" onClick={() => void doSaveMemory()}>
                  <BookOpen size={14} aria-hidden />
                  <span>写入共享记忆</span>
                </button>
              </div>
              {noteSavedMsg && (
                <p className="caption" style={{ color: "var(--status-success-text)", marginTop: 6 }}>
                  {noteSavedMsg}
                </p>
              )}
            </div>
          </div>
        )}
      </div>
    </aside>
  );
}
