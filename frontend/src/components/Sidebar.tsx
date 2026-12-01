import { useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { Pencil, Play, Plus, Trash2 } from "lucide-react";
import { useHubStore } from "../store/useHubStore";
import { api } from "../api/client";
import { openDispatch } from "./CommandPalette";
import type { Run, RunStatus } from "../types/schema";

const ACTIVE: RunStatus[] = ["queued", "deciding", "running"];

const STATUS_ZH: Record<RunStatus, string> = {
  queued: "排队中",
  deciding: "决策中",
  running: "运行中",
  waiting_gate: "待审批",
  succeeded: "已成功",
  applied: "已应用",
  rolled_back: "已回滚",
  failed: "失败",
  cancelled: "已取消",
  interrupted: "已中断",
};

const ENTRY_ZH: Record<Run["entry_mode"], string> = {
  mcp_adhoc: "终端MCP",
  workflow_graph: "画布",
  web_dispatch: "控制台",
  extended: "延伸",
};

const HIT: CSSProperties = { minHeight: 28, minWidth: 28 };

function byUpdatedDesc(a: Run, b: Run) {
  return b.updated_at.localeCompare(a.updated_at);
}

function Section(props: {
  title: string;
  count?: number;
  badge?: boolean;
  defaultOpen?: boolean;
  action?: ReactNode;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(props.defaultOpen ?? true);
  return (
    <section className="sidebar-section">
      <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
        <button
          type="button"
          className="sidebar-heading"
          style={{ ...HIT, flex: 1, display: "flex", alignItems: "center", gap: 6 }}
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          <span aria-hidden>{open ? "▾" : "▸"}</span>
          <span style={{ flex: 1, textAlign: "left" }}>{props.title}</span>
          {props.count !== undefined && (
            <span
              className={props.badge && props.count > 0 ? "status-badge" : undefined}
              data-status={props.badge && props.count > 0 ? "waiting" : undefined}
              style={{ fontVariantNumeric: "tabular-nums" }}
            >
              {props.count}
            </span>
          )}
        </button>
        {props.action}
      </div>
      {open && <div>{props.children}</div>}
    </section>
  );
}

function Empty({ text }: { text: string }) {
  return (
    <div className="sidebar-item" style={{ opacity: 0.65, cursor: "default", fontSize: "var(--fs-footnote)" }}>
      {text}
    </div>
  );
}

function SaveAsTemplate({ runId }: { runId: string }) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  async function submit() {
    const n = name.trim();
    if (!n) return;
    setBusy(true);
    setMsg(null);
    try {
      await api.saveRunAsWorkflow(runId, n);
      const { graphs } = await api.listWorkflows();
      useHubStore.setState({ graphs });
      setEditing(false);
      setName("");
      setMsg("已保存到模板库");
    } catch (e) {
      setMsg(`保存失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  }

  if (!editing) {
    return (
      <div style={{ padding: "4px 8px" }}>
        <button type="button" className="btn-tint-blue" style={{ ...HIT, fontSize: "var(--fs-caption)" }} onClick={() => setEditing(true)}>
          另存为模板
        </button>
        {msg && <span style={{ marginLeft: 8, fontSize: 12 }}>{msg}</span>}
      </div>
    );
  }
  return (
    <form
      style={{ display: "flex", gap: 4, padding: "4px 8px" }}
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <input
        autoFocus
        value={name}
        placeholder="输入模板名称"
        aria-label="模板名称"
        style={{ ...HIT, flex: 1, minWidth: 0 }}
        onChange={(e) => setName(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") setEditing(false);
        }}
      />
      <button type="submit" className="btn-primary" style={HIT} disabled={busy || !name.trim()}>
        {busy ? "…" : "保存"}
      </button>
      <button type="button" style={HIT} onClick={() => setEditing(false)}>
        取消
      </button>
    </form>
  );
}

export default function Sidebar() {
  const runsById = useHubStore((s) => s.runsById);
  const graphs = useHubStore((s) => s.graphs);
  const selectedRunId = useHubStore((s) => s.selectedRunId);
  const editingGraphId = useHubStore((s) => s.editingGraphId);
  const selectRun = useHubStore((s) => s.selectRun);
  const openTemplateEditor = useHubStore((s) => s.openTemplateEditor);
  const createBlankTemplate = useHubStore((s) => s.createBlankTemplate);
  const deleteWorkflow = useHubStore((s) => s.deleteWorkflow);
  const error = useHubStore((s) => s.error);

  const { gates, active, history } = useMemo(() => {
    const all = Object.values(runsById).sort(byUpdatedDesc);
    return {
      gates: all.filter((r) => r.status === "waiting_gate"),
      active: all.filter((r) => ACTIVE.includes(r.status)),
      history: all.filter((r) => r.status !== "waiting_gate" && !ACTIVE.includes(r.status)),
    };
  }, [runsById]);

  const presets = graphs.filter((g) => g.is_preset);
  const userGraphs = graphs.filter((g) => !g.is_preset);
  const selectedRun = selectedRunId ? runsById[selectedRunId] : undefined;

  const renderRun = (r: Run, showEntry = false) => (
    <div key={r.id}>
      <button
        type="button"
        className="sidebar-item"
        aria-current={r.id === selectedRunId ? "true" : undefined}
        style={{ ...HIT, width: "100%", display: "flex", alignItems: "center", gap: 6, textAlign: "left" }}
        title={r.task_text}
        onClick={() => {
          useHubStore.getState().closeTemplateEditor();
          void selectRun(r.id);
        }}
      >
        <span className="agent-dot" aria-hidden />
        <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          {r.title || r.task_text || r.id}
        </span>
        {showEntry && <span className="status-badge">{ENTRY_ZH[r.entry_mode] ?? r.entry_mode}</span>}
        <span className="status-badge" data-status={r.status === "waiting_gate" ? "waiting" : r.status === "succeeded" || r.status === "applied" ? "success" : r.status === "failed" ? "error" : "muted"}>
          {STATUS_ZH[r.status] ?? r.status}
        </span>
      </button>
      {showEntry && r.id === selectedRunId && <SaveAsTemplate runId={r.id} />}
    </div>
  );

  return (
    <aside className="sidebar" aria-label="运行与模板">
      {selectedRun && !history.includes(selectedRun) && (
        <div className="sidebar-section" style={{ padding: "0 var(--sp-2)" }}>
          <div className="sidebar-heading">当前选中：{selectedRun.title || selectedRun.id}</div>
          <SaveAsTemplate runId={selectedRun.id} />
        </div>
      )}
      {error && (
        <div
          className="sidebar-item"
          role="alert"
          style={{ color: "var(--status-error-text)", background: "var(--red-tint-bg)", margin: "4px 8px", width: "auto" }}
        >
          {error}
        </div>
      )}
      <div className="sidebar-scroll">
        <Section title="待审批门禁" count={gates.length} badge>
          {gates.length ? gates.map((r) => renderRun(r)) : <Empty text="暂无等待审批的门禁" />}
        </Section>
        <Section title="运行中" count={active.length}>
          {active.length ? active.map((r) => renderRun(r)) : <Empty text="当前没有正在运行的任务" />}
        </Section>
        <Section title="历史运行" count={history.length}>
          {history.length ? history.map((r) => renderRun(r, true)) : <Empty text="还没有历史运行记录" />}
        </Section>
        <Section
          title="模板库"
          count={graphs.length}
          action={
            <button
              type="button"
              className="btn-tint-blue"
              style={{ minHeight: 24, padding: "0 10px", fontSize: "var(--fs-caption)" }}
              aria-label="新建空白工作流模板"
              onClick={() => createBlankTemplate()}
            >
              <Plus size={12} aria-hidden />
              <span>新建</span>
            </button>
          }
        >
          {graphs.length === 0 && <Empty text="模板库为空，点击「新建」制作模板" />}
          {[
            { label: "预置模板", list: presets, canDelete: false },
            { label: "我的模板", list: userGraphs, canDelete: true },
          ].map(
            ({ label, list, canDelete }) =>
              list.length > 0 && (
                <div key={label} style={{ marginTop: 4 }}>
                  <div className="sidebar-heading" style={{ fontSize: 11, opacity: 0.72 }}>
                    {label}
                  </div>
                  {list.map((g) => (
                    <div
                      key={g.id}
                      className={`sidebar-item ${editingGraphId === g.id ? "is-selected" : ""}`}
                      style={{ ...HIT, display: "flex", alignItems: "center", gap: 4, paddingRight: 4 }}
                      title={g.description}
                    >
                      <span
                        style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontSize: "var(--fs-footnote)" }}
                      >
                        {g.name}
                      </span>
                      <button
                        type="button"
                        className="btn-icon"
                        style={{ width: 26, height: 26, minWidth: 26, minHeight: 26 }}
                        title={g.is_preset ? "基于此模板复制并编辑" : "编辑模板"}
                        aria-label={`编辑模板 ${g.name}`}
                        onClick={() => openTemplateEditor(g.id)}
                      >
                        <Pencil size={12} aria-hidden />
                      </button>
                      {canDelete && (
                        <button
                          type="button"
                          className="btn-icon"
                          style={{ width: 26, height: 26, minWidth: 26, minHeight: 26, color: "var(--red-tint-text)" }}
                          title="删除模板"
                          aria-label={`删除模板 ${g.name}`}
                          onClick={() => void deleteWorkflow(g.id)}
                        >
                          <Trash2 size={12} aria-hidden />
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn-tint-blue"
                        style={{ minHeight: 24, padding: "0 9px", fontSize: "var(--fs-caption)" }}
                        onClick={() =>
                          openDispatch({ mode: "template", graphId: g.id, cwd: selectedRun?.cwd })
                        }
                      >
                        <Play size={11} aria-hidden />
                        <span>运行</span>
                      </button>
                    </div>
                  ))}
                </div>
              ),
          )}
        </Section>
      </div>
    </aside>
  );
}
