export type PortDef = { name: string; label: string; type: "table" | "model" };
export type FieldOption = { value: string; label: string };
export type FieldDef = {
  key: string;
  label: string;
  type: string;
  default: any;
  placeholder?: string;
  help?: string;
  options?: FieldOption[];
};
export type BlockDef = {
  type: string;
  label: string;
  category: string;
  description: string;
  inputs: PortDef[];
  outputs: PortDef[];
  fields: FieldDef[];
  version: number;
};
export type Column = { name: string; type: string };
export type ModelInfo = {
  kind: "model";
  task: string;
  target: string;
  features: string[];
  model_type: string;
  target_type: string;
};
export type Schema = Column[] | ModelInfo;
export type ValidationError = { node_id?: string; edge_id?: string; message: string };
export type Validation = {
  ok: boolean;
  errors: ValidationError[];
  schemas: Record<string, Record<string, Schema>>;
  order: string[];
  params: Record<string, any>;
  draft_nodes?: string[];
};
export type GraphNode = {
  id: string;
  type: string;
  params: Record<string, any>;
  position: { x: number; y: number };
  draft?: boolean;
};
export type GraphEdge = {
  id: string;
  source: string;
  sourceHandle: string;
  target: string;
  targetHandle: string;
  columns?: string[] | null;
  rows_mode?: string;
  row_limit?: number | null;
  row_offset?: number;
  row_filter?: string;
};
export type DbKind = {
  kind: string;
  label: string;
  file: boolean;
  default_port: number | null;
  aliases: string[];
};
export type Graph = { nodes: GraphNode[]; edges: GraphEdge[] };
export type ProjectLock = {
  project_id: string;
  user_id: string;
  username: string;
  acquired_at: string;
  expires_at: string;
};
export type Project = {
  id: string;
  name: string;
  graph: Graph;
  created_at: string;
  updated_at: string;
  team_id?: string;
  team_name?: string | null;
  owner_id?: string | null;
  owner_username?: string | null;
  version?: number;
  my_role?: string;
  lock?: ProjectLock | null;
};
export type ProjectSummary = {
  id: string;
  name: string;
  node_count: number;
  edge_count: number;
  created_at: string;
  updated_at: string;
  team_id?: string;
  team_name?: string | null;
  owner_id?: string | null;
  owner_username?: string | null;
  version?: number;
  my_role?: string;
};
export type RunNode = {
  node_id: string;
  status: string;
  fingerprint?: string | null;
  outputs?: Record<string, string> | null;
  metrics?: Record<string, number> | null;
  error?: string | null;
  duration_ms?: number | null;
  stale?: boolean;
};
export type Run = {
  id: string;
  project_id: string;
  status: string;
  target_node_id?: string | null;
  refresh_sources: boolean;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  error?: string | null;
  nodes: Record<string, RunNode>;
  metrics: Record<string, Record<string, number>>;
};
export type RunSummary = {
  id: string;
  project_id: string;
  status: string;
  target_node_id?: string | null;
  refresh_sources: boolean;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  error?: string | null;
  metrics: Record<string, Record<string, number>>;
};
export type Connection = {
  id: string;
  name: string;
  kind: string;
  host?: string | null;
  port?: number | null;
  database?: string | null;
  username?: string | null;
  password_env?: string | null;
  options?: string | null;
  team_id?: string;
  team_name?: string | null;
  my_role?: string;
};
export type SavedModel = {
  id: string;
  name: string;
  project_id?: string | null;
  node_id?: string | null;
  run_id?: string | null;
  model_type: string;
  task: string;
  target: string;
  features: string[];
  description?: string;
  tags?: string[];
  feature_importance?: { feature: string; importance: number }[];
  oof_metrics?: Record<string, number | null>;
  metrics?: Record<string, number | null>;
  seed?: number | string | null;
  hyperparams?: Record<string, unknown>;
  version?: number;
  parent_model_id?: string | null;
  stage?: string;
  archived_at?: string | null;
  team_id?: string;
  team_name?: string | null;
  my_role?: string;
  created_at: string;
};
export type ModelEvaluationCurve = {
  label: string;
  auc: number | null;
  points: [number, number][];
};
export type ModelEvaluationPerClass = {
  label: string;
  precision: number;
  recall: number;
  f1: number;
  support: number;
};
export type ModelEvaluationRegressionPoint = {
  actual: number;
  predicted: number;
  residual: number;
};
export type ModelEvaluation = {
  version: number;
  task: "classification" | "regression";
  n_samples: number;
  metrics: Record<string, number | null>;
  classes: string[];
  confusion_matrix: { labels: string[]; matrix: number[][] } | null;
  per_class: ModelEvaluationPerClass[];
  roc_curves: ModelEvaluationCurve[];
  pr_curves: ModelEvaluationCurve[];
  regression: { points: ModelEvaluationRegressionPoint[] } | null;
  feature_importance: { feature: string; importance: number }[];
};
export type MaintenanceResult = {
  dry_run: boolean;
  runs_deleted: number;
  run_ids: string[];
  cache_dirs_deleted: number;
  cache_files_deleted: number;
  cache_bytes_freed: number;
  logs_truncated: number;
  log_bytes_freed: number;
  bytes_freed: number;
};
export type HostRun = {
  id: string;
  host_id: string;
  project_id?: string | null;
  user_id?: string | null;
  filename?: string | null;
  status: string;
  timeout_seconds?: number | null;
  stdout?: string | null;
  stderr?: string | null;
  exit_code?: number | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
};
export type TeamInvite = {
  id: string;
  team_id: string;
  role: string;
  created_by?: string | null;
  created_at: string;
  expires_at?: string | null;
  used_at?: string | null;
  revoked_at?: string | null;
  token?: string;
};
export type InviteInfo = {
  team_id: string;
  team_name?: string | null;
  role: string;
  expires_at?: string | null;
  valid: boolean;
  used: boolean;
  revoked: boolean;
  expired: boolean;
};
export type ExperimentModel = {
  id: string;
  name: string;
  model_type: string;
  task: string;
  stage?: string;
  version?: number;
  run_id?: string | null;
  hyperparams?: Record<string, unknown>;
  description?: string;
  tags?: string[];
  parent_model_id?: string | null;
  team_id?: string;
  team_name?: string | null;
  created_at: string;
};
export type ExperimentRun = {
  id: string;
  status: string;
  target_node_id?: string | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  duration_seconds?: number | null;
  error?: string | null;
  metrics: Record<string, Record<string, number>>;
  overall_metrics: Record<string, number>;
  models: ExperimentModel[];
  parameters: Record<string, unknown>;
  node_parameters: Record<string, Record<string, unknown>>;
};
export type ExperimentsResponse = {
  project_id: string;
  project_name: string;
  team_id: string;
  team_name?: string | null;
  experiments: ExperimentRun[];
  runs: ExperimentRun[];
};
export type DashboardProject = {
  id: string;
  name: string;
  team_id?: string;
  team_name?: string | null;
  owner_username?: string | null;
  version?: number;
  created_at: string;
  updated_at: string;
  my_role?: string;
  last_run?: {
    id: string;
    status: string;
    created_at?: string;
    started_at?: string | null;
    finished_at?: string | null;
    error?: string | null;
  } | null;
  latest_run_id?: string | null;
  last_run_status?: string | null;
  last_run_finished_at?: string | null;
};
export type DashboardRun = {
  id: string;
  project_id: string;
  project_name: string;
  team_id?: string;
  team_name?: string | null;
  status: string;
  target_node_id?: string | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  error?: string | null;
};
export type DashboardModel = {
  id: string;
  name: string;
  project_id?: string | null;
  project_name?: string | null;
  team_id?: string;
  team_name?: string | null;
  node_id?: string | null;
  run_id?: string | null;
  model_type: string;
  task: string;
  target: string;
  features: string[];
  created_at: string;
  version?: number;
  stage?: string | null;
};
export type DashboardData = {
  recent_projects: DashboardProject[];
  recent_runs: DashboardRun[];
  recent_models: DashboardModel[];
};
export type LineageItem = {
  id: string;
  name: string;
  version: number;
  stage: string;
  parent_model_id?: string | null;
  created_at: string;
  model_type: string;
  task: string;
  team_id?: string;
};
export type ModelLineage = {
  model: LineageItem;
  root: LineageItem;
  ancestors: LineageItem[];
  children: LineageItem[];
  descendants: LineageItem[];
};
export type ServiceTokenInfo = {
  id: string;
  team_id: string;
  model_id?: string | null;
  name: string;
  created_by?: string | null;
  created_at: string;
  expires_at?: string | null;
  revoked_at?: string | null;
  last_used_at?: string | null;
};
export type Preview = {
  kind: "table" | "model" | "none";
  run_id?: string;
  port?: string;
  columns?: Column[];
  rows?: any[][];
  total_rows?: number;
  limit?: number;
  summary?: Record<string, unknown>[];
  metrics?: Record<string, number> | null;
  stale?: boolean;
  meta?: any;
};
export type DatasetInfo = {
  id: string;
  name?: string | null;
  team_id?: string;
  team_name?: string | null;
  format: string;
  size_bytes: number;
  rows: number;
  columns: Column[];
  created_by?: string | null;
  created_at: string;
  my_role?: string;
};
export type DatasetPreview = DatasetInfo & {
  kind: "table";
  total_rows: number;
  limit: number;
  rows: any[][];
};
export type DatasetFromRunPayload = {
  project_id: string;
  run_id: string;
  node_id: string;
  name?: string;
  team_id?: string;
};
export type ProjectImportResult = {
  project: Project;
  validation: Validation;
  connections_added: number;
  warnings?: string[];
};

export type Schedule = {
  id: string;
  project_id: string;
  cron: string;
  timezone: string;
  target_node_id?: string | null;
  refresh_sources: boolean;
  enabled: boolean;
  created_by?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  next_run_at?: string | null;
  last_run_id?: string | null;
  my_role?: string;
};
export type SchedulesResponse = {
  project_id: string;
  schedules: Schedule[];
  scheduler_alive: boolean;
  last_seen_at?: string | null;
  pid?: number | null;
  stopped_at?: string | null;
  stale_after_seconds?: number | null;
  warning?: string | null;
};
export type SchedulePayload = {
  cron: string;
  timezone: string;
  target_node_id?: string | null;
  refresh_sources?: boolean;
  enabled?: boolean;
};
export type SchedulePatch = {
  cron?: string;
  timezone?: string;
  target_node_id?: string | null;
  refresh_sources?: boolean;
  enabled?: boolean;
};
export type ScheduleRunNode = {
  status?: string;
  error?: string | null;
  duration_ms?: number | null;
};
export type ScheduleRun = {
  id: string;
  project_id: string;
  schedule_id?: string | null;
  status: string;
  target_node_id?: string | null;
  refresh_sources?: boolean;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  error?: string | null;
  nodes?: Record<string, ScheduleRunNode>;
};

export type BatchJobErrorItem = {
  row?: number | null;
  feature?: string | null;
  message?: string | null;
  [key: string]: unknown;
};
export type BatchJob = {
  id: string;
  name?: string | null;
  output_name?: string | null;
  team_id: string;
  team_name?: string | null;
  model_id: string;
  dataset_id: string;
  schedule_id?: string | null;
  cron?: string | null;
  timezone: string;
  enabled: boolean;
  next_run_at?: string | null;
  last_run_at?: string | null;
  status: string;
  rows_processed: number;
  error_count: number;
  errors: BatchJobErrorItem[];
  duration_ms?: number | null;
  result_dataset_id?: string | null;
  target_connection_id?: string | null;
  target_table?: string | null;
  error?: string | null;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  my_role?: string;
};
export type BatchJobRun = {
  id: string;
  run_id?: string;
  job_id: string;
  status: string;
  rows_processed: number;
  error_count: number;
  errors: BatchJobErrorItem[];
  duration_ms?: number | null;
  result_dataset_id?: string | null;
  target_connection_id?: string | null;
  target_table?: string | null;
  error?: string | null;
  triggered_by?: string | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
};
export type BatchJobCreatePayload = {
  model_id: string;
  dataset_id: string;
  target_connection_id?: string | null;
  target_table?: string | null;
  cron?: string | null;
  timezone?: string | null;
  enabled?: boolean;
  output_name?: string | null;
};
export type BatchJobPatch = {
  output_name?: string | null;
  cron?: string | null;
  timezone?: string;
  enabled?: boolean;
  target_connection_id?: string | null;
  target_table?: string | null;
};

import { getLocale, hasKey, tGlobal } from "./i18n";

function extractErrorCode(data: any): string | undefined {
  const candidates = [
    data?.code,
    data?.error && typeof data.error === "object" ? data.error.code : undefined,
    data?.detail && typeof data.detail === "object" ? data.detail.code : undefined,
    data?.detail && typeof data.detail === "object" && data.detail.error && typeof data.detail.error === "object"
      ? data.detail.error.code
      : undefined,
  ];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
  }
  return undefined;
}

function errorCodeMessage(code: string | undefined): string | null {
  if (!code) return null;
  const variants = [code, code.toUpperCase()];
  for (const variant of variants) {
    const key = `error.${variant}`;
    if (hasKey(key)) return tGlobal(key);
  }
  return null;
}

export class ApiError extends Error {
  status: number;
  code?: string;
  detail?: string;

  constructor(message: string, status: number, code?: string, detail?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

function detailMessage(detail: unknown): string | null {
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object") {
    const data = detail as Record<string, unknown>;
    const base = typeof data.message === "string" ? data.message : JSON.stringify(detail);
    if (Array.isArray(data.errors) && data.errors.length) {
      const parts = data.errors.map((e) =>
        typeof e === "string" ? e : e && typeof e === "object" && "message" in e ? String((e as any).message) : JSON.stringify(e)
      );
      return `${base}: ${parts.join("; ")}`;
    }
    return base;
  }
  return null;
}

export function errorFromText(text: string, status: number): string {
  try {
    const data = JSON.parse(text);
    const coded = errorCodeMessage(extractErrorCode(data));
    if (coded) return coded;
    const fromDetail = detailMessage(data?.detail);
    if (fromDetail) return fromDetail;
    if (typeof data?.message === "string") return data.message;
  } catch {
    // not JSON
  }
  return text || `HTTP ${status}`;
}

export async function readError(res: Response): Promise<string> {
  let text = "";
  try {
    text = await res.text();
  } catch {
    // ignore
  }
  return errorFromText(text, res.status);
}

export type AuthUser = {
  id: string;
  username: string;
  role: string;
  disabled?: boolean;
  created_at?: string | null;
  last_login_at?: string | null;
};
export type AuthStatus = { auth_required: boolean; setup_required: boolean };

let csrfToken = "";
export function setCsrfToken(token: string) {
  csrfToken = token || "";
}
export function csrfHeaders(): Record<string, string> {
  return csrfToken ? { "X-CSRF-Token": csrfToken } : {};
}

export async function api<T>(url: string, options: RequestInit = {}): Promise<T> {
  const method = (options.method || "GET").toUpperCase();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((options.headers as Record<string, string>) || {}),
  };
  if (csrfToken && !["GET", "HEAD", "OPTIONS"].includes(method)) {
    headers["X-CSRF-Token"] = csrfToken;
  }
  const res = await fetch(url, {
    ...options,
    credentials: "same-origin",
    headers,
  });
  if (!res.ok) {
    if (res.status === 401 && !url.startsWith("/api/auth/")) {
      window.dispatchEvent(new CustomEvent("mlstudio-unauthorized"));
    }
    let text = "";
    try {
      text = await res.text();
    } catch {
      // ignore
    }
    let code: string | undefined;
    try {
      code = extractErrorCode(JSON.parse(text));
    } catch {
      // not JSON
    }
    throw new ApiError(errorFromText(text, res.status), res.status, code);
  }
  return (await res.json()) as T;
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    const coded = errorCodeMessage(err.code);
    if (coded) return coded;
  }
  return err instanceof Error ? err.message : String(err);
}

export function formatTime(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(getLocale(), { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function metricValue(v: number): string {
  if (Math.abs(v) >= 1000) return v.toFixed(2);
  return Number(v.toFixed(4)).toString();
}

export type TeamInfo = {
  id: string;
  name: string;
  created_at: string;
  member_count?: number;
  project_count?: number;
  my_role?: string;
};
export type TeamMember = {
  team_id: string;
  user_id: string;
  role: string;
  created_at: string;
  username: string;
  global_role: string;
  disabled: boolean;
};
export type DirectoryUser = {
  id: string;
  username: string;
  role: string;
  disabled: boolean;
};
export type AuditEvent = {
  id: number;
  actor?: string | null;
  action: string;
  target?: string | null;
  detail?: string | null;
  ip?: string | null;
  created_at: string;
};

export type HostInfo = {
  id: string;
  name: string;
  host: string;
  port: number;
  username: string;
  identity_file?: string | null;
  remote_dir: string;
  description?: string;
  team_id?: string;
  team_name?: string | null;
  my_role?: string;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
};
export type RemoteRunResult = {
  host_id: string;
  project_id: string;
  script: string;
  exit_code: number;
  stdout: string;
  stderr: string;
  duration_seconds: number;
};

export type ProjectComment = {
  id: number;
  project_id: string;
  user_id?: string | null;
  author: string;
  text: string;
  created_at: string;
};

export async function getModelEvaluation(modelId: string): Promise<ModelEvaluation> {
  return api<ModelEvaluation>(`/api/models/${encodeURIComponent(modelId)}/evaluation`);
}

export async function listDatasets(teamId?: string): Promise<DatasetInfo[]> {
  const query = teamId ? `?team_id=${encodeURIComponent(teamId)}` : "";
  return api<DatasetInfo[]>(`/api/datasets${query}`);
}

export async function previewDataset(datasetId: string, limit = 50): Promise<DatasetPreview> {
  return api<DatasetPreview>(
    `/api/datasets/${encodeURIComponent(datasetId)}/preview?limit=${limit}`
  );
}

export async function deleteDataset(datasetId: string): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>(`/api/datasets/${encodeURIComponent(datasetId)}`, {
    method: "DELETE",
  });
}

export async function saveDatasetFromRun(payload: DatasetFromRunPayload): Promise<DatasetInfo> {
  return api<DatasetInfo>("/api/datasets/from-run", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function uploadDataset(
  file: File,
  options: { name?: string; teamId?: string } = {}
): Promise<DatasetInfo> {
  const form = new FormData();
  form.append("file", file);
  if (options.name && options.name.trim()) form.append("name", options.name.trim());
  if (options.teamId) form.append("team_id", options.teamId);
  const res = await fetch("/api/datasets", {
    method: "POST",
    credentials: "same-origin",
    headers: csrfHeaders(),
    body: form,
  });
  if (!res.ok) {
    if (res.status === 401) window.dispatchEvent(new CustomEvent("mlstudio-unauthorized"));
    let text = "";
    try {
      text = await res.text();
    } catch {
      // ignore
    }
    let code: string | undefined;
    try {
      code = extractErrorCode(JSON.parse(text));
    } catch {
      // not JSON
    }
    throw new ApiError(errorFromText(text, res.status), res.status, code);
  }
  return (await res.json()) as DatasetInfo;
}

export async function listSchedules(projectId: string): Promise<SchedulesResponse> {
  return api<SchedulesResponse>(`/api/projects/${encodeURIComponent(projectId)}/schedules`);
}

export async function createSchedule(projectId: string, payload: SchedulePayload): Promise<Schedule> {
  return api<Schedule>(`/api/projects/${encodeURIComponent(projectId)}/schedules`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateSchedule(scheduleId: string, payload: SchedulePatch): Promise<Schedule> {
  return api<Schedule>(`/api/schedules/${encodeURIComponent(scheduleId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteSchedule(scheduleId: string): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>(`/api/schedules/${encodeURIComponent(scheduleId)}`, {
    method: "DELETE",
  });
}

export async function runScheduleNow(scheduleId: string): Promise<Run> {
  return api<Run>(`/api/schedules/${encodeURIComponent(scheduleId)}/run`, {
    method: "POST",
  });
}

export async function listScheduleRuns(scheduleId: string, limit = 50): Promise<ScheduleRun[]> {
  return api<ScheduleRun[]>(
    `/api/schedules/${encodeURIComponent(scheduleId)}/runs?limit=${encodeURIComponent(String(limit))}`
  );
}

export async function listBatchJobs(): Promise<BatchJob[]> {
  return api<BatchJob[]>("/api/batch-jobs");
}

export async function createBatchJob(payload: BatchJobCreatePayload): Promise<BatchJob> {
  return api<BatchJob>("/api/batch-jobs", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateBatchJob(jobId: string, payload: BatchJobPatch): Promise<BatchJob> {
  return api<BatchJob>(`/api/batch-jobs/${encodeURIComponent(jobId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteBatchJob(jobId: string): Promise<{ ok: boolean }> {
  return api<{ ok: boolean }>(`/api/batch-jobs/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
  });
}

export async function runBatchJobNow(jobId: string): Promise<BatchJobRun> {
  return api<BatchJobRun>(`/api/batch-jobs/${encodeURIComponent(jobId)}/run`, {
    method: "POST",
  });
}

export async function listBatchJobRuns(jobId: string, limit = 50): Promise<BatchJobRun[]> {
  return api<BatchJobRun[]>(
    `/api/batch-jobs/${encodeURIComponent(jobId)}/runs?limit=${encodeURIComponent(String(limit))}`
  );
}
