import { useState } from "react";
import {
  Check,
  Command,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Plus,
  Save,
  Sun,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../api/client";
import { useHubStore, type Direction } from "../store/useHubStore";
import type { SystemHealthPayload } from "../types/schema";

export interface ToolbarProps {
  sidebarOpen: boolean;
  inspectorOpen: boolean;
  onToggleSidebar: () => void;
  onToggleInspector: () => void;
}

const DIRECTIONS: Array<{ value: Direction; label: string }> = [
  { value: "LR", label: "左右视图" },
  { value: "TB", label: "上下视图" },
];

function describeQuota(q: unknown): string | null {
  if (!q || typeof q !== "object") return null;
  const o = q as Record<string, unknown>;
  const num = (k: string) => (typeof o[k] === "number" ? (o[k] as number) : null);
  const remaining = num("remaining") ?? num("left") ?? num("quota_remaining");
  const limit = num("limit") ?? num("total") ?? num("quota_limit");
  if (remaining === null) return null;
  return limit !== null ? `${remaining}/${limit}` : String(remaining);
}

function cliOnline(health: SystemHealthPayload | null): { online: number; total: number } {
  if (!health) return { online: 0, total: 0 };
  const list = Object.values(health.binaries ?? {});
  return { online: list.filter((b) => b.exists).length, total: list.length };
}

export default function Toolbar({ sidebarOpen, inspectorOpen, onToggleSidebar, onToggleInspector }: ToolbarProps) {
  const theme = useHubStore((s) => s.theme);
  const direction = useHubStore((s) => s.direction);
  const health = useHubStore((s) => s.health);
  const sseConnected = useHubStore((s) => s.sseConnected);
  const draftSpec = useHubStore((s) => s.draftSpec);
  const setDirection = useHubStore((s) => s.setDirection);
  const toggleTheme = useHubStore((s) => s.toggleTheme);
  const setCommandPaletteOpen = useHubStore((s) => s.setCommandPaletteOpen);
  const createBlankTemplate = useHubStore((s) => s.createBlankTemplate);
  const closeTemplateEditor = useHubStore((s) => s.closeTemplateEditor);
  const validateDraftWorkflow = useHubStore((s) => s.validateDraftWorkflow);
  const saveDraftWorkflow = useHubStore((s) => s.saveDraftWorkflow);
  const setError = useHubStore((s) => s.setError);
  const [cleaning, setCleaning] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedFlag, setSavedFlag] = useState(false);

  const jevConfigured = !!health?.jev.configured;
  const quota = describeQuota(health?.jev.last_quota);
  const cli = cliOnline(health);
  const worktrees = health?.active_worktrees ?? 0;

  const jevStatus = !health ? "muted" : jevConfigured ? "success" : "waiting";
  const cliStatus = !health || cli.total === 0 ? "muted" : cli.online === cli.total ? "success" : cli.online > 0 ? "waiting" : "error";

  async function cleanup() {
    setCleaning(true);
    try {
      await api.cleanupWorktrees();
      const next = await api.health();
      useHubStore.setState({ health: next });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setCleaning(false);
    }
  }

  async function handleSaveTemplate() {
    setSaving(true);
    const valid = await validateDraftWorkflow();
    if (valid) {
      const saved = await saveDraftWorkflow();
      if (saved) {
        setSavedFlag(true);
        setTimeout(() => setSavedFlag(false), 1800);
      }
    }
    setSaving(false);
  }

  const iconSize = 15;

  return (
    <header className="toolbar" role="toolbar" aria-label="主工具栏">
      <div className="toolbar-group">
        <button
          type="button"
          className="btn-icon"
          aria-label={sidebarOpen ? "收起侧栏" : "展开侧栏"}
          aria-pressed={sidebarOpen}
          title={sidebarOpen ? "收起侧栏" : "展开侧栏"}
          onClick={onToggleSidebar}
        >
          {sidebarOpen ? <PanelLeftClose size={iconSize} aria-hidden /> : <PanelLeftOpen size={iconSize} aria-hidden />}
        </button>
        <h1 className="toolbar-title" style={{ margin: 0, fontSize: "var(--fs-headline)" }}>
          AI Hub
        </h1>
        <button
          type="button"
          className="btn-primary"
          style={{ padding: "0 11px", fontSize: "var(--fs-footnote)" }}
          aria-label="快速派发任务，快捷键 Command K"
          aria-keyshortcuts="Meta+K"
          onClick={() => setCommandPaletteOpen(true)}
        >
          <Command size={13} aria-hidden />
          <span>⌘K 派发</span>
        </button>
        {!draftSpec ? (
          <button
            type="button"
            className="btn-tint-blue"
            style={{ padding: "0 11px", fontSize: "var(--fs-footnote)" }}
            aria-label="制作新工作流模板"
            onClick={() => createBlankTemplate()}
          >
            <Plus size={14} aria-hidden />
            <span>制作模板</span>
          </button>
        ) : (
          <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
            <button
              type="button"
              className="btn-tint-green"
              style={{ padding: "0 11px", fontSize: "var(--fs-footnote)" }}
              disabled={saving}
              onClick={() => void handleSaveTemplate()}
            >
              {savedFlag ? <Check size={13} aria-hidden /> : <Save size={13} aria-hidden />}
              <span>{savedFlag ? "已保存" : saving ? "保存中…" : "保存模板"}</span>
            </button>
            <button
              type="button"
              className="btn-icon"
              aria-label="退出模板编辑"
              title="退出模板编辑"
              onClick={() => closeTemplateEditor()}
            >
              <X size={14} aria-hidden />
            </button>
          </div>
        )}
      </div>

      <div className="toolbar-spacer" />

      <div className="segmented" role="radiogroup" aria-label="画布布局方向">
        {DIRECTIONS.map((d) => (
          <button
            key={d.value}
            type="button"
            role="radio"
            aria-checked={direction === d.value}
            aria-pressed={direction === d.value}
            aria-label={d.label}
            style={{ minHeight: 26, padding: "0 10px", fontSize: "var(--fs-footnote)" }}
            onClick={() => setDirection(d.value)}
          >
            {d.label}
          </button>
        ))}
      </div>

      <div className="toolbar-spacer" />

      <div className="toolbar-group" aria-label="系统状态与操作">
        <span
          className="status-badge has-dot tabular"
          data-status={jevStatus}
          title={jevConfigured ? `JEV 已配置${quota ? `，剩余配额 ${quota}` : ""}` : "JEV 未配置，将使用降级路由"}
        >
          JEV {jevConfigured ? (quota ?? "就绪") : "未配置"}
        </span>
        <span
          className="status-badge has-dot tabular"
          data-status={cliStatus}
          title={`命令行工具在线 ${cli.online}/${cli.total}，事件流${sseConnected ? "已连接" : "未连接"}`}
        >
          CLI {cli.online}/{cli.total}
        </span>

        <button
          type="button"
          className="btn-icon"
          aria-label={`清理过期工作树，当前活动工作树 ${worktrees} 个`}
          title={`清理过期工作树（活动 ${worktrees}）`}
          disabled={cleaning}
          onClick={() => void cleanup()}
        >
          <Trash2 size={iconSize} aria-hidden />
        </button>
        <button
          type="button"
          className="btn-icon"
          aria-label={theme === "light" ? "切换到深色主题" : "切换到浅色主题"}
          title={theme === "light" ? "切换到深色主题" : "切换到浅色主题"}
          onClick={toggleTheme}
        >
          {theme === "light" ? <Moon size={iconSize} aria-hidden /> : <Sun size={iconSize} aria-hidden />}
        </button>
        <button
          type="button"
          className="btn-icon"
          aria-label={inspectorOpen ? "收起右侧检查器" : "展开右侧检查器"}
          aria-pressed={inspectorOpen}
          title={inspectorOpen ? "收起右侧检查器" : "展开右侧检查器"}
          onClick={onToggleInspector}
        >
          {inspectorOpen ? <PanelRightClose size={iconSize} aria-hidden /> : <PanelRightOpen size={iconSize} aria-hidden />}
        </button>
      </div>
    </header>
  );
}
