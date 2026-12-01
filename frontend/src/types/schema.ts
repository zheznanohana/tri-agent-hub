export type PortType = "value" | "artifact_ref" | "event_stream";

export type NodeKind =
  | "memory_read"
  | "jev_route"
  | "planner"
  | "agent_exec"
  | "code_review"
  | "human_gate"
  | "memory_write";

export type AgentName =
  | "claude"
  | "codex"
  | "codex_review"
  | "agy"
  | "tokenplan"
  | "jev"
  | "system";

export type EffortLevel = "low" | "medium" | "high" | "xhigh" | "max";
export type IsolationMode = "readonly" | "worktree";

export type AttemptStatus =
  | "pending"
  | "ready"
  | "running"
  | "succeeded"
  | "failed"
  | "timed_out"
  | "cancelling"
  | "cancelled"
  | "interrupted"
  | "skipped"
  | "blocked"
  | "waiting_gate";

export type RunStatus =
  | "queued"
  | "deciding"
  | "running"
  | "waiting_gate"
  | "succeeded"
  | "applied"
  | "rolled_back"
  | "failed"
  | "cancelled"
  | "interrupted";

export interface PromptConfig {
  template: string;
  system_hint: string;
  variables: Record<string, unknown>;
}

export interface ModelSpec {
  agent: AgentName;
  model: string | null;
  effort: EffortLevel;
  fallback_chain: string[];
}

export interface NodeInstance {
  id: string;
  kind: NodeKind;
  definition_version: string;
  title: string;
  model_spec: ModelSpec;
  prompt: PromptConfig;
  isolation: IsolationMode;
  timeout_sec: number;
  allow_auto_retry: boolean;
  max_retries: number;
  config: Record<string, unknown>;
}

export interface EdgeSpec {
  id: string;
  source_node: string;
  source_port: string;
  target_node: string;
  target_port: string;
  condition?: string | null;
}

export interface AcceptanceCheck {
  id: string;
  type: "command" | "path_guard" | "non_empty_diff" | "schema_check" | "agent_review";
  label: string;
  cmd?: string | null;
  allow_paths?: string[];
  reviewer?: string | null;
  required: boolean;
}

export interface ScopeBand {
  id: string;
  title: string;
  kind: "router_scope" | "supervised_delivery" | "review_gate" | "custom";
  from_id: string;
  to_id: string;
  node_ids: string[];
  router_enabled: boolean;
  router_engine: "jev" | "fixed" | "tokenplan";
  delegate_threshold: number;
  max_isolation: IsolationMode;
  supervisor_agent?: string | null;
  supervisor_trigger: "on_step" | "on_exit" | "on_fault";
  max_rejections: number;
  acceptance_checks: AcceptanceCheck[];
  require_human_approval: boolean;
}

export interface GraphSpec {
  id: string;
  name: string;
  description: string;
  version: string;
  schema_version: string;
  is_preset: boolean;
  nodes: NodeInstance[];
  edges: EdgeSpec[];
  scopes: ScopeBand[];
  created_at: string;
  updated_at: string;
}

export interface NodePosition {
  x: number;
  y: number;
}

export interface GraphView {
  graph_id: string;
  direction: "LR" | "TB";
  theme: "light" | "dark";
  collapsed_scopes: string[];
  positions: Record<string, NodePosition>;
}

export interface ContextSourceItem {
  source: "basic-memory" | "repo" | "artifact" | "tokenplan-search" | "manual";
  ref_id: string;
  title: string;
  snippet: string;
  byte_size: number;
  score?: number | null;
}

export interface NodeAttempt {
  id: string;
  run_id: string;
  node_id: string;
  attempt_no: number;
  status: AttemptStatus;
  agent: string;
  model: string;
  effort: string;
  fallback_used: boolean;
  fallback_from?: string | null;
  prompt_template: string;
  resolved_prompt: string;
  context_provenance: ContextSourceItem[];
  context_bytes: number;
  output_text: string;
  error_message?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
  worktree_path?: string | null;
  artifact_id?: string | null;
}

export interface ChangedFileItem {
  path: string;
  status: string;
  additions?: number;
  deletions?: number;
}

export interface ArtifactCell {
  id: string;
  run_id: string;
  node_id: string;
  attempt_id: string;
  seq: number;
  kind: "markdown" | "diff_patch" | "json_report" | "git_snapshot";
  title: string;
  summary: string;
  content_preview: string;
  content_path?: string | null;
  truncated: boolean;
  git_repo_root?: string | null;
  git_snapshot_ref?: string | null;
  commit_sha?: string | null;
  base_sha?: string | null;
  changed_files: ChangedFileItem[];
  is_milestone: boolean;
  milestone_ref?: string | null;
  created_at: string;
}

export interface JevDecision {
  model?: string;
  latency_ms?: number;
  should_delegate_prob?: number;
  should_delegate?: boolean;
  target_agent?: string;
  target_confidence?: number | null;
  target_probabilities?: Record<string, number>;
  recommended_mode?: IsolationMode;
  mode_confidence?: number | null;
  threshold_used?: number;
  fallback_used?: boolean;
  fallback_reason?: string | null;
  quota?: unknown;
  reason_zh?: string;
}

export interface Run {
  id: string;
  graph_id: string;
  graph_version: string;
  spec_hash: string;
  entry_mode: "mcp_adhoc" | "workflow_graph" | "web_dispatch" | "extended";
  title: string;
  task_text: string;
  cwd: string;
  status: RunStatus;
  active_node_id?: string | null;
  spec_snapshot: GraphSpec;
  jev_decision?: JevDecision | null;
  pre_apply_ref?: string | null;
  pre_apply_sha?: string | null;
  applied_commit_sha?: string | null;
  created_at: string;
  updated_at: string;
}

export interface LogLineEvent {
  seq: number;
  run_id: string;
  node_id?: string | null;
  attempt_id?: string | null;
  stream: "stdout" | "stderr" | "system";
  text: string;
  ts: string;
}

export interface RunDetailPayload {
  run: Run;
  attempts: NodeAttempt[];
  artifacts: ArtifactCell[];
  scope_results: Record<
    string,
    {
      status: "pending" | "passed" | "failed" | "waiting_human";
      checks: Array<{ id: string; label: string; passed: boolean; detail: string }>;
      supervisor_note?: string;
    }
  >;
  logs: LogLineEvent[];
}

export interface SystemHealthPayload {
  daemon_pid: number;
  uptime_sec: number;
  jev: { configured: boolean; model: string; last_quota?: unknown };
  binaries: Record<string, { path: string; exists: boolean }>;
  tokenplan: { available: boolean };
  model_catalog: Record<
    string,
    {
      label_zh: string;
      color_token: string;
      supports_write: boolean;
      models: Array<{ id: string; label: string }>;
      efforts: string[];
    }
  >;
  active_worktrees: number;
}
