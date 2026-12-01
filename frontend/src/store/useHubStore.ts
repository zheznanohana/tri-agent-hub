import { create } from "zustand";
import {
  api,
  connectEvents,
  notifyNative,
  type DispatchRunBody,
  type ExtendRunBody,
  type GateBody,
  type JevPreviewBody,
  type RagSearchBody,
  type RollbackBody,
  type SseEventType,
} from "../api/client";
import type {
  ArtifactCell,
  ContextSourceItem,
  GraphSpec,
  GraphView,
  JevDecision,
  LogLineEvent,
  NodeAttempt,
  Run,
  RunDetailPayload,
  SystemHealthPayload,
} from "../types/schema";

export type Theme = "light" | "dark";
export type Direction = "LR" | "TB";
export type InspectorTab = "prompt" | "decision" | "artifacts" | "memory";

const UI_KEY = "ai-hub.ui.v1";
const MAX_LOG_LINES = 2500;

interface PersistedUi {
  theme: Theme;
  direction: Direction;
}

function loadUi(): PersistedUi {
  const fallback: PersistedUi = { theme: "light", direction: "LR" };
  try {
    const raw = localStorage.getItem(UI_KEY);
    if (!raw) return fallback;
    const p = JSON.parse(raw) as Partial<PersistedUi>;
    return {
      theme: p.theme === "dark" ? "dark" : "light",
      direction: p.direction === "TB" ? "TB" : "LR",
    };
  } catch {
    return fallback;
  }
}

function saveUi(ui: PersistedUi) {
  try {
    localStorage.setItem(UI_KEY, JSON.stringify(ui));
  } catch {
    /* ignore */
  }
}

function applyThemeToDom(theme: Theme) {
  if (typeof document !== "undefined") document.documentElement.dataset.theme = theme;
}

function appendLogs(prev: LogLineEvent[] | undefined, next: LogLineEvent[]): LogLineEvent[] {
  const merged = prev ? prev.concat(next) : next.slice();
  return merged.length > MAX_LOG_LINES ? merged.slice(merged.length - MAX_LOG_LINES) : merged;
}

function upsertById<T extends { id: string }>(list: T[], item: T): T[] {
  const idx = list.findIndex((x) => x.id === item.id);
  if (idx === -1) return [...list, item];
  const copy = list.slice();
  copy[idx] = { ...copy[idx], ...item };
  return copy;
}

type ScopeResult = RunDetailPayload["scope_results"][string];

export interface HubState {
  // ui
  theme: Theme;
  direction: Direction;
  activeInspectorTab: InspectorTab;
  commandPaletteOpen: boolean;
  logDrawerOpen: boolean;

  // system
  health: SystemHealthPayload | null;
  graphs: GraphSpec[];
  views: Record<string, GraphView>;
  bootstrapped: boolean;
  error: string | null;

  // runs (normalized)
  runsById: Record<string, Run>;
  runDetailsById: Record<string, RunDetailPayload>;
  logsByRunId: Record<string, LogLineEvent[]>;

  // selection & template builder
  selectedRunId: string | null;
  selectedNodeId: string | null;
  selectedArtifactId: string | null;
  selectedScopeId: string | null;
  editingGraphId: string | null;
  draftSpec: GraphSpec | null;
  draftValidationErrors: string[];

  // sse
  lastSeq: number;
  sseConnected: boolean;

  // transient
  jevPreview: JevDecision | null;
  ragHits: ContextSourceItem[];
  pinnedContext: ContextSourceItem[];

  // actions
  pinContext: (item: ContextSourceItem) => void;
  clearPinnedContext: () => void;
  bootstrap: () => Promise<void>;
  disconnect: () => void;
  refreshRuns: () => Promise<void>;
  loadRunDetail: (runId: string) => Promise<void>;
  selectRun: (runId: string | null) => Promise<void>;
  selectNode: (nodeId: string | null) => void;
  selectArtifact: (artifactId: string | null) => void;
  selectScope: (scopeId: string | null) => void;
  setInspectorTab: (tab: InspectorTab) => void;
  setCommandPaletteOpen: (open: boolean) => void;
  toggleLogDrawer: () => void;
  setLogDrawerOpen: (open: boolean) => void;
  saveViewPositions: (graphId: string, positions: Record<string, { x: number; y: number }>, direction?: Direction) => Promise<void>;
  toggleTheme: () => void;
  setDirection: (d: Direction) => void;
  setError: (msg: string | null) => void;

  applySseEvent: (eventType: SseEventType | string, seq: number, payload: unknown) => void;

  previewJev: (body: JevPreviewBody) => Promise<JevDecision | null>;
  dispatchRun: (body: DispatchRunBody) => Promise<Run | null>;
  cancelRun: (runId: string) => Promise<void>;
  rerunNode: (runId: string, nodeId: string, body?: Parameters<typeof api.rerunNode>[2]) => Promise<void>;
  resolveGate: (runId: string, nodeId: string, body: GateBody) => Promise<void>;
  extendRun: (runId: string, body: ExtendRunBody) => Promise<void>;
  rollbackArtifact: (artifactId: string, body?: RollbackBody) => Promise<void>;
  applyArtifact: (artifactId: string) => Promise<void>;
  revertApply: (runId: string) => Promise<void>;
  searchRag: (body: RagSearchBody) => Promise<ContextSourceItem[]>;

  // template studio actions
  openTemplateEditor: (graphId?: string) => void;
  createBlankTemplate: () => void;
  closeTemplateEditor: () => void;
  updateDraftSpec: (updater: (spec: GraphSpec) => GraphSpec) => void;
  validateDraftWorkflow: () => Promise<boolean>;
  saveDraftWorkflow: () => Promise<GraphSpec | null>;
  deleteWorkflow: (graphId: string) => Promise<void>;
}

const initialUi = loadUi();
applyThemeToDom(initialUi.theme);

let disposeSse: (() => void) | null = null;

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export const useHubStore = create<HubState>()((set, get) => {
  /** Wraps an async mutation: records errors, refreshes the given run afterwards. */
  async function mutate<T>(fn: () => Promise<T>, refreshRunId?: string | null): Promise<T | null> {
    try {
      const out = await fn();
      if (refreshRunId) await get().loadRunDetail(refreshRunId);
      return out;
    } catch (e) {
      set({ error: errMsg(e) });
      return null;
    }
  }

  function runIdOfArtifact(artifactId: string): string | null {
    for (const [runId, d] of Object.entries(get().runDetailsById)) {
      if (d.artifacts.some((a) => a.id === artifactId)) return runId;
    }
    return get().selectedRunId;
  }

  function patchDetail(runId: string, fn: (d: RunDetailPayload) => RunDetailPayload) {
    const d = get().runDetailsById[runId];
    if (!d) return;
    set({ runDetailsById: { ...get().runDetailsById, [runId]: fn(d) } });
  }

  return {
    theme: initialUi.theme,
    direction: initialUi.direction,
    activeInspectorTab: "prompt",
    commandPaletteOpen: false,
    logDrawerOpen: false,

    health: null,
    graphs: [],
    views: {},
    bootstrapped: false,
    error: null,

    runsById: {},
    runDetailsById: {},
    logsByRunId: {},

    selectedRunId: null,
    selectedNodeId: null,
    selectedArtifactId: null,
    selectedScopeId: null,
    editingGraphId: null,
    draftSpec: null,
    draftValidationErrors: [],

    lastSeq: 0,
    sseConnected: false,

    jevPreview: null,
    ragHits: [],
    pinnedContext: [],

    pinContext(item) {
      set((s) => {
        if (s.pinnedContext.some((x) => x.source === item.source && x.ref_id === item.ref_id)) return s;
        return { pinnedContext: [...s.pinnedContext, item] };
      });
    },
    clearPinnedContext() {
      set({ pinnedContext: [] });
    },

    async bootstrap() {
      try {
        const [health, wf, runs] = await Promise.all([api.health(), api.listWorkflows(), api.listRuns()]);
        const runsById: Record<string, Run> = {};
        for (const r of runs.runs) runsById[r.id] = r;
        set({ health, graphs: wf.graphs, views: wf.views, runsById, bootstrapped: true, error: null });
        if (!get().selectedRunId && runs.runs.length) {
          const latest = [...runs.runs].sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0];
          void get().selectRun(latest.id);
        }
      } catch (e) {
        set({ error: errMsg(e), bootstrapped: true });
      }
      disposeSse?.();
      disposeSse = connectEvents({
        getLastSeq: () => get().lastSeq,
        onOpen: () => set({ sseConnected: true }),
        onError: () => set({ sseConnected: false }),
        onEvent: (type, seq, payload) => get().applySseEvent(type, seq, payload),
      });
    },

    disconnect() {
      disposeSse?.();
      disposeSse = null;
      set({ sseConnected: false });
    },

    async refreshRuns() {
      await mutate(async () => {
        const { runs } = await api.listRuns();
        const runsById: Record<string, Run> = {};
        for (const r of runs) runsById[r.id] = r;
        set({ runsById });
      });
    },

    async loadRunDetail(runId) {
      try {
        const detail = await api.getRun(runId);
        set((s) => ({
          runsById: { ...s.runsById, [runId]: detail.run },
          runDetailsById: { ...s.runDetailsById, [runId]: detail },
          logsByRunId: {
            ...s.logsByRunId,
            [runId]: appendLogs(undefined, detail.logs ?? []),
          },
        }));
      } catch (e) {
        set({ error: errMsg(e) });
      }
    },

    async selectRun(runId) {
      set({ selectedRunId: runId, selectedNodeId: null, selectedArtifactId: null, selectedScopeId: null });
      if (runId) await get().loadRunDetail(runId);
    },
    selectNode: (nodeId) => set({ selectedNodeId: nodeId }),
    selectArtifact: (artifactId) =>
      set({ selectedArtifactId: artifactId, ...(artifactId ? { activeInspectorTab: "artifacts" as const } : {}) }),
    selectScope: (scopeId) => set({ selectedScopeId: scopeId }),
    setInspectorTab: (tab) => set({ activeInspectorTab: tab }),
    setCommandPaletteOpen: (open) => set({ commandPaletteOpen: open }),
    toggleLogDrawer: () => set((s) => ({ logDrawerOpen: !s.logDrawerOpen })),
    setLogDrawerOpen: (open) => set({ logDrawerOpen: open }),
    async saveViewPositions(graphId, positions, direction) {
      const existing = get().views[graphId];
      const nextView: GraphView = {
        graph_id: graphId,
        direction: direction ?? existing?.direction ?? get().direction,
        theme: get().theme,
        positions: { ...(existing?.positions ?? {}), ...positions },
        collapsed_scopes: existing?.collapsed_scopes ?? [],
      };
      set((s) => ({ views: { ...s.views, [graphId]: nextView } }));
      if (!get().graphs.some((g) => g.id === graphId)) return;
      try {
        const res = (await api.saveView(graphId, {
          direction: nextView.direction,
          theme: nextView.theme,
          positions: nextView.positions,
          collapsed_scopes: nextView.collapsed_scopes,
        })) as { view?: GraphView } | null;
        if (res?.view) {
          set((s) => ({ views: { ...s.views, [graphId]: res.view! } }));
        }
      } catch {
        /* ignore non-fatal layout save errors for transient views */
      }
    },
    setError: (msg) => set({ error: msg }),

    toggleTheme() {
      const theme: Theme = get().theme === "light" ? "dark" : "light";
      applyThemeToDom(theme);
      saveUi({ theme, direction: get().direction });
      set({ theme });
    },

    setDirection(direction) {
      saveUi({ theme: get().theme, direction });
      set({ direction });
    },

    applySseEvent(eventType, seq, payload) {
      const s = get();
      if (seq && seq <= s.lastSeq && eventType !== "heartbeat") return; // duplicate on reconnect
      if (seq > s.lastSeq) set({ lastSeq: seq });
      const p = (payload ?? {}) as Record<string, unknown>;

      switch (eventType) {
        case "heartbeat":
          if (!s.sseConnected) set({ sseConnected: true });
          return;

        case "run_updated": {
          const run = (p.run ?? p) as Run;
          if (!run?.id) return;
          const prev = s.runsById[run.id];
          set((st) => ({ runsById: { ...st.runsById, [run.id]: { ...prev, ...run } } }));
          patchDetail(run.id, (d) => ({ ...d, run: { ...d.run, ...run } }));
          if (prev && prev.status !== run.status && ["succeeded", "failed", "interrupted"].includes(run.status)) {
            notifyNative(run.title || "AI Hub", `${run.status}`, run.id);
          }
          return;
        }

        case "attempt_updated": {
          const attempt = (p.attempt ?? p) as NodeAttempt;
          if (!attempt?.id || !attempt.run_id) return;
          patchDetail(attempt.run_id, (d) => ({ ...d, attempts: upsertById(d.attempts, attempt) }));
          return;
        }

        case "log_line": {
          const line = (p.line ?? p) as LogLineEvent;
          if (!line?.run_id) return;
          set((st) => ({
            logsByRunId: { ...st.logsByRunId, [line.run_id]: appendLogs(st.logsByRunId[line.run_id], [line]) },
          }));
          return;
        }

        case "artifact_created": {
          const artifact = (p.artifact ?? p) as ArtifactCell;
          if (!artifact?.id || !artifact.run_id) return;
          patchDetail(artifact.run_id, (d) => ({ ...d, artifacts: upsertById(d.artifacts, artifact) }));
          return;
        }

        case "scope_updated": {
          const runId = p.run_id as string | undefined;
          const scopeId = (p.scope_id ?? p.scope) as string | undefined;
          if (!runId || !scopeId) return;
          const result = (p.result ?? p) as ScopeResult;
          patchDetail(runId, (d) => ({ ...d, scope_results: { ...d.scope_results, [scopeId]: result } }));
          return;
        }

        case "gate_waiting": {
          const runId = p.run_id as string | undefined;
          const nodeId = p.node_id as string | undefined;
          if (!runId) return;
          const title = s.runsById[runId]?.title ?? "AI Hub";
          notifyNative(title, `等待人工审批${nodeId ? `：${nodeId}` : ""}`, runId);
          if (s.selectedRunId === runId) void get().loadRunDetail(runId);
          return;
        }

        default:
          return;
      }
    },

    async previewJev(body) {
      const decision = await mutate(() => api.previewJev(body));
      set({ jevPreview: decision });
      return decision;
    },

    async dispatchRun(body) {
      const res = await mutate(() => api.dispatchRun(body));
      if (!res) return null;
      set((st) => ({ runsById: { ...st.runsById, [res.run.id]: res.run } }));
      await get().selectRun(res.run.id);
      return res.run;
    },

    async cancelRun(runId) {
      await mutate(() => api.cancelRun(runId), runId);
    },

    async rerunNode(runId, nodeId, body) {
      await mutate(() => api.rerunNode(runId, nodeId, body), runId);
    },

    async resolveGate(runId, nodeId, body) {
      await mutate(() => api.resolveGate(runId, nodeId, body), runId);
    },

    async extendRun(runId, body) {
      await mutate(() => api.extendRun(runId, body), runId);
    },

    async rollbackArtifact(artifactId, body) {
      await mutate(() => api.rollbackArtifact(artifactId, body), runIdOfArtifact(artifactId));
    },

    async applyArtifact(artifactId) {
      await mutate(() => api.applyArtifact(artifactId), runIdOfArtifact(artifactId));
    },

    async revertApply(runId) {
      await mutate(() => api.revertApply(runId), runId);
    },

    async searchRag(body) {
      const res = await mutate(() => api.searchRag(body));
      const hits = res?.hits ?? [];
      set({ ragHits: hits });
      return hits;
    },

    openTemplateEditor(graphId) {
      const graphs = get().graphs;
      const target = (graphId ? graphs.find((g) => g.id === graphId) : undefined) ?? graphs[0];
      if (!target) {
        get().createBlankTemplate();
        return;
      }
      const cloned: GraphSpec = JSON.parse(JSON.stringify(target)) as GraphSpec;
      // Preset templates clone into an editable custom draft copy
      if (cloned.is_preset) {
        cloned.id = `wf-${Date.now().toString(36)}`;
        cloned.name = `${cloned.name} · 副本`;
        cloned.is_preset = false;
      }
      set({
        selectedRunId: null,
        editingGraphId: cloned.id,
        draftSpec: cloned,
        draftValidationErrors: [],
        selectedNodeId: cloned.nodes[0]?.id ?? null,
        selectedScopeId: cloned.scopes[0]?.id ?? null,
      });
    },

    createBlankTemplate() {
      const now = new Date().toISOString();
      const id = `wf-${Date.now().toString(36)}`;
      const blank: GraphSpec = {
        id,
        name: "新建三端协同模板",
        description: "自定义阶段、提示词、模型档位与 ScopeBand 验收区间",
        version: "1.0.0",
        schema_version: "2.0.0",
        is_preset: false,
        nodes: [
          {
            id: "n-1",
            kind: "memory_read",
            definition_version: "1.0.0",
            title: "检索共享记忆",
            model_spec: { agent: "system", model: "builtin", effort: "medium", fallback_chain: [] },
            prompt: { template: "{{task}}", system_hint: "", variables: {} },
            isolation: "readonly",
            timeout_sec: 30,
            allow_auto_retry: false,
            max_retries: 0,
            config: {},
          },
          {
            id: "n-2",
            kind: "agent_exec",
            definition_version: "1.0.0",
            title: "Codex (6.2sol) 实现",
            model_spec: { agent: "codex", model: null, effort: "high", fallback_chain: [] },
            prompt: { template: "请结合上下文完成以下任务：\n{{task}}\n\n{{context}}", system_hint: "", variables: {} },
            isolation: "worktree",
            timeout_sec: 240,
            allow_auto_retry: false,
            max_retries: 0,
            config: {},
          },
          {
            id: "n-3",
            kind: "code_review",
            definition_version: "1.0.0",
            title: "交叉审查",
            model_spec: { agent: "codex_review", model: null, effort: "xhigh", fallback_chain: [] },
            prompt: { template: "请严格审查上游变更与边缘情况。", system_hint: "", variables: {} },
            isolation: "readonly",
            timeout_sec: 180,
            allow_auto_retry: false,
            max_retries: 0,
            config: {},
          },
        ],
        edges: [
          { id: "e-1", source_node: "n-1", source_port: "out", target_node: "n-2", target_port: "in" },
          { id: "e-2", source_node: "n-2", source_port: "out", target_node: "n-3", target_port: "in" },
        ],
        scopes: [
          {
            id: "s-1",
            title: "实现与审查域",
            kind: "supervised_delivery",
            from_id: "n-2",
            to_id: "n-3",
            node_ids: ["n-2", "n-3"],
            router_enabled: false,
            router_engine: "fixed",
            delegate_threshold: 0.45,
            max_isolation: "worktree",
            supervisor_agent: "codex_review",
            supervisor_trigger: "on_exit",
            max_rejections: 2,
            acceptance_checks: [
              { id: "chk-1", type: "agent_review", label: "交叉审查通过", reviewer: "codex_review", required: true },
            ],
            require_human_approval: false,
          },
        ],
        created_at: now,
        updated_at: now,
      };
      set({
        selectedRunId: null,
        editingGraphId: id,
        draftSpec: blank,
        draftValidationErrors: [],
        selectedNodeId: "n-2",
        selectedScopeId: "s-1",
      });
    },

    closeTemplateEditor() {
      set({ editingGraphId: null, draftSpec: null, draftValidationErrors: [] });
    },

    updateDraftSpec(updater) {
      const cur = get().draftSpec;
      if (!cur) return;
      const next = updater(JSON.parse(JSON.stringify(cur)) as GraphSpec);
      next.updated_at = new Date().toISOString();
      set({ draftSpec: next, draftValidationErrors: [] });
    },

    async validateDraftWorkflow() {
      const draft = get().draftSpec;
      if (!draft) return false;
      try {
        const res = await api.validateWorkflow(draft);
        set({ draftValidationErrors: res.errors ?? [] });
        return res.valid;
      } catch (e) {
        set({ error: errMsg(e) });
        return false;
      }
    },

    async saveDraftWorkflow() {
      const draft = get().draftSpec;
      if (!draft) return null;
      try {
        const res = await api.saveWorkflow(draft);
        const list = await api.listWorkflows();
        set({
          graphs: list.graphs,
          views: list.views,
          editingGraphId: res.spec.id,
          draftSpec: res.spec,
          draftValidationErrors: [],
          error: null,
        });
        return res.spec;
      } catch (e) {
        set({ error: errMsg(e) });
        return null;
      }
    },

    async deleteWorkflow(graphId) {
      await mutate(async () => {
        await api.deleteWorkflow(graphId);
        const list = await api.listWorkflows();
        set({
          graphs: list.graphs,
          views: list.views,
          ...(get().editingGraphId === graphId ? { editingGraphId: null, draftSpec: null } : {}),
        });
      });
    },
  };
});
