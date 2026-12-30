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
  team_id?: string;
  team_name?: string | null;
  created_at: string;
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
    throw new Error(await readError(res));
  }
  return (await res.json()) as T;
}

export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export function formatTime(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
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
