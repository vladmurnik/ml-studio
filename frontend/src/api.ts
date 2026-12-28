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
};
export type GraphNode = {
  id: string;
  type: string;
  params: Record<string, any>;
  position: { x: number; y: number };
};
export type GraphEdge = {
  id: string;
  source: string;
  sourceHandle: string;
  target: string;
  targetHandle: string;
  columns?: string[] | null;
};
export type Graph = { nodes: GraphNode[]; edges: GraphEdge[] };
export type Project = {
  id: string;
  name: string;
  graph: Graph;
  created_at: string;
  updated_at: string;
};
export type ProjectSummary = {
  id: string;
  name: string;
  node_count: number;
  edge_count: number;
  created_at: string;
  updated_at: string;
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
  metrics?: Record<string, number> | null;
  stale?: boolean;
  meta?: any;
};

export async function api<T>(url: string, options: RequestInit = {}): Promise<T> {
  const res = await fetch(url, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  if (!res.ok) {
    let message = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") message = data.detail;
      else if (data.detail) message = JSON.stringify(data.detail);
      else if (data.message) message = data.message;
    } catch {
      try {
        message = (await res.text()) || message;
      } catch {
        // ignore
      }
    }
    throw new Error(message);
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
