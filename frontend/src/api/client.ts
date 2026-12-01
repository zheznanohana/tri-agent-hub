import type {
  ArtifactCell,
  ChangedFileItem,
  ContextSourceItem,
  EffortLevel,
  GraphSpec,
  GraphView,
  IsolationMode,
  JevDecision,
  NodePosition,
  Run,
  RunDetailPayload,
  SystemHealthPayload,
} from "../types/schema";

// ---------- token ----------

const TOKEN_KEY = "ai-hub.token";

export function getToken(): string {
  const fromUrl = new URLSearchParams(window.location.search).get("token");
  if (fromUrl) {
    try {
      localStorage.setItem(TOKEN_KEY, fromUrl);
    } catch {
      /* storage unavailable */
    }
    return fromUrl;
  }
  try {
    return localStorage.getItem(TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

// ---------- core request ----------

export class ApiError extends Error {
  status: number;
  body?: unknown;
  constructor(status: number, message: string, body?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { "X-AI-Hub-Token": getToken() };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(path, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data: unknown = undefined;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!res.ok) {
    const detail =
      (data && typeof data === "object" && ("detail" in data || "error" in data)
        ? String((data as Record<string, unknown>).detail ?? (data as Record<string, unknown>).error)
        : typeof data === "string"
          ? data
          : "") || res.statusText;
    throw new ApiError(res.status, detail, data);
  }
  return data as T;
}

const get = <T>(p: string) => request<T>("GET", p);
const post = <T>(p: string, b?: unknown) => request<T>("POST", p, b ?? {});
const put = <T>(p: string, b?: unknown) => request<T>("PUT", p, b ?? {});
const del = <T>(p: string) => request<T>("DELETE", p);
const enc = encodeURIComponent;

// ---------- request bodies ----------

export interface JevPreviewBody {
  task: string;
  context?: string;
  cwd?: string;
  threshold?: number;
}

export interface DispatchRunBody {
  graph_id?: string;
  task_text: string;
  cwd: string;
  entry_mode?: Run["entry_mode"];
  override_agent?: string;
  override_mode?: IsolationMode;
  model?: string;
  effort?: EffortLevel | string;
  context_items?: ContextSourceItem[];
}

export interface RerunNodeBody {
  prompt_override?: string;
  model?: string;
  effort?: EffortLevel | string;
  agent?: string;
}

export interface GateBody {
  action: "approve" | "reject";
  comment?: string;
}

export interface ExtendRunBody {
  from_artifact_id: string;
  kind?: string;
  title: string;
  agent: string;
  model?: string;
  effort?: EffortLevel | string;
  isolation?: IsolationMode;
  prompt: string;
}

export interface RollbackBody {
  prompt?: string;
  agent?: string;
}

export interface SaveViewBody {
  direction: GraphView["direction"];
  theme: GraphView["theme"];
  positions: Record<string, NodePosition>;
  collapsed_scopes: string[];
}

export interface RagSearchBody {
  query: string;
  cwd?: string;
  sources?: ContextSourceItem["source"][];
  top_k?: number;
}

export interface MemoryNoteBody {
  title: string;
  folder?: string;
  content: string;
  tags?: string[];
}

export interface ArtifactDiffPayload {
  diff_text: string;
  truncated: boolean;
  files: ChangedFileItem[];
}

export interface ValidatePayload {
  valid: boolean;
  errors: string[];
  spec_hash: string;
}

// ---------- API ----------

export const api = {
  health: () => get<SystemHealthPayload>("/api/health"),

  listWorkflows: () =>
    get<{ graphs: GraphSpec[]; views: Record<string, GraphView> }>("/api/workflows"),
  saveWorkflow: (spec: GraphSpec, view?: GraphView) =>
    post<{ spec: GraphSpec; view: GraphView }>("/api/workflows", { spec, view }),
  deleteWorkflow: (graphId: string) => del<{ deleted: string }>(`/api/workflows/${enc(graphId)}`),
  validateWorkflow: (spec: GraphSpec) => post<ValidatePayload>("/api/workflows/validate", { spec }),
  saveView: (graphId: string, body: SaveViewBody) =>
    put<unknown>(`/api/workflows/${enc(graphId)}/view`, body),

  previewJev: (body: JevPreviewBody) => post<JevDecision>("/api/jev/preview", body),

  listRuns: () => get<{ runs: Run[] }>("/api/runs"),
  dispatchRun: (body: DispatchRunBody) => post<{ run: Run }>("/api/runs", body),
  getRun: (runId: string) => get<RunDetailPayload>(`/api/runs/${enc(runId)}`),
  cancelRun: (runId: string) => post<unknown>(`/api/runs/${enc(runId)}/cancel`),
  rerunNode: (runId: string, nodeId: string, body: RerunNodeBody = {}) =>
    post<unknown>(`/api/runs/${enc(runId)}/nodes/${enc(nodeId)}/rerun`, body),
  resolveGate: (runId: string, nodeId: string, body: GateBody) =>
    post<unknown>(`/api/runs/${enc(runId)}/gates/${enc(nodeId)}`, body),
  extendRun: (runId: string, body: ExtendRunBody) =>
    post<unknown>(`/api/runs/${enc(runId)}/extend`, body),
  saveRunAsWorkflow: (runId: string, name: string, description?: string) =>
    post<unknown>(`/api/runs/${enc(runId)}/save-as-workflow`, { name, description }),
  exportMarkdown: (runId: string) =>
    get<{ markdown: string }>(`/api/runs/${enc(runId)}/export-markdown`),
  revertApply: (runId: string) => post<unknown>(`/api/runs/${enc(runId)}/revert-apply`),

  artifactDiff: (artifactId: string) =>
    get<ArtifactDiffPayload>(`/api/artifacts/${enc(artifactId)}/diff`),
  snapshotArtifact: (artifactId: string) =>
    post<unknown>(`/api/artifacts/${enc(artifactId)}/snapshot`),
  rollbackArtifact: (artifactId: string, body: RollbackBody = {}) =>
    post<unknown>(`/api/artifacts/${enc(artifactId)}/rollback`, body),
  applyArtifact: (artifactId: string) => post<unknown>(`/api/artifacts/${enc(artifactId)}/apply`),

  cleanupWorktrees: () => post<unknown>("/api/worktrees/cleanup"),

  searchRag: (body: RagSearchBody) => post<{ hits: ContextSourceItem[] }>("/api/search/rag", body),
  writeMemoryNote: (body: MemoryNoteBody) => post<unknown>("/api/memory/notes", body),
};

// ---------- SSE ----------

export type SseEventType =
  | "run_updated"
  | "attempt_updated"
  | "log_line"
  | "artifact_created"
  | "scope_updated"
  | "gate_waiting"
  | "heartbeat";

export const SSE_EVENT_TYPES: SseEventType[] = [
  "run_updated",
  "attempt_updated",
  "log_line",
  "artifact_created",
  "scope_updated",
  "gate_waiting",
  "heartbeat",
];

export interface SseHandlers {
  onEvent: (type: SseEventType, seq: number, payload: unknown) => void;
  onOpen?: () => void;
  onError?: () => void;
  getLastSeq: () => number;
}

/** Opens /api/events with auto-reconnect resuming from last_seq. Returns a disposer. */
export function connectEvents(h: SseHandlers): () => void {
  let es: EventSource | null = null;
  let closed = false;
  let retry: ReturnType<typeof setTimeout> | null = null;
  let backoff = 1000;

  const open = () => {
    if (closed) return;
    const url = `/api/events?token=${enc(getToken())}&last_seq=${h.getLastSeq()}`;
    es = new EventSource(url);
    es.onopen = () => {
      backoff = 1000;
      h.onOpen?.();
    };
    es.onerror = () => {
      h.onError?.();
      es?.close();
      es = null;
      if (!closed) {
        retry = setTimeout(open, backoff);
        backoff = Math.min(backoff * 2, 15000);
      }
    };
    for (const type of SSE_EVENT_TYPES) {
      es.addEventListener(type, (ev) => {
        const msg = ev as MessageEvent<string>;
        let data: Record<string, unknown> = {};
        try {
          data = msg.data ? JSON.parse(msg.data) : {};
        } catch {
          return;
        }
        const seq = Number(data.seq ?? msg.lastEventId ?? 0) || 0;
        const payload = "payload" in data ? data.payload : data;
        h.onEvent(type, seq, payload);
      });
    }
  };

  open();
  return () => {
    closed = true;
    if (retry) clearTimeout(retry);
    es?.close();
  };
}

// ---------- native WKWebView bridge ----------

interface AiHubMessageHandler {
  postMessage: (msg: unknown) => void;
}

declare global {
  interface Window {
    webkit?: { messageHandlers?: { aiHub?: AiHubMessageHandler } };
    __aiHubNativeCallback?: (callbackId: string, result: unknown) => void;
  }
}

const pending = new Map<string, (result: unknown) => void>();

function nativeHandler(): AiHubMessageHandler | undefined {
  return window.webkit?.messageHandlers?.aiHub;
}

if (typeof window !== "undefined" && !window.__aiHubNativeCallback) {
  window.__aiHubNativeCallback = (callbackId, result) => {
    const resolve = pending.get(callbackId);
    if (resolve) {
      pending.delete(callbackId);
      resolve(result);
    }
  };
}

export function hasNativeBridge(): boolean {
  return !!nativeHandler();
}

/**
 * Asks the native shell to show a directory picker. Native side must call
 * `window.__aiHubNativeCallback(callbackId, path | null)`.
 * Returns null when no bridge exists (UI should fall back to a text input).
 */
export function pickDirectoryNative(timeoutMs = 5 * 60 * 1000): Promise<string | null> {
  const handler = nativeHandler();
  if (!handler) return Promise.resolve(null);
  const callbackId = `pick-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  return new Promise<string | null>((resolve) => {
    const timer = setTimeout(() => {
      pending.delete(callbackId);
      resolve(null);
    }, timeoutMs);
    pending.set(callbackId, (result) => {
      clearTimeout(timer);
      resolve(typeof result === "string" && result ? result : null);
    });
    try {
      handler.postMessage({ type: "pickDirectory", callbackId });
    } catch {
      clearTimeout(timer);
      pending.delete(callbackId);
      resolve(null);
    }
  });
}

/** Fire-and-forget native notification; falls back to the Web Notification API. */
export function notifyNative(title: string, body: string, runId?: string): void {
  const handler = nativeHandler();
  if (handler) {
    try {
      handler.postMessage({ type: "notify", title, body, runId: runId ?? null });
      return;
    } catch {
      /* fall through */
    }
  }
  if (typeof Notification !== "undefined" && Notification.permission === "granted") {
    try {
      new Notification(title, { body, tag: runId });
    } catch {
      /* ignore */
    }
  }
}

export type { ArtifactCell };
