import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Background,
  BackgroundVariant,
  Connection,
  Controls,
  Edge,
  Handle,
  MarkerType,
  MiniMap,
  Node,
  Position,
  ReactFlow,
  useEdgesState,
  useNodesState,
} from "@xyflow/react";
import {
  api,
  BlockDef,
  Connection as DbConnection,
  csrfHeaders,
  DbKind,
  errorMessage,
  FieldDef,
  formatTime,
  Graph,
  GraphEdge,
  GraphNode,
  metricValue,
  Preview,
  Project,
  ProjectSummary,
  readError,
  Run,
  RunSummary,
  SavedModel,
  Schema,
  TeamInfo,
  Validation,
} from "./api";
import { useAuth } from "./AuthGate";
import TeamsModal from "./TeamsModal";
import HostsModal from "./HostsModal";
import { ThemeSwitcher } from "./theme";
import CommentsModal from "./CommentsModal";
import AccountModal from "./AccountModal";
import ActivityModal from "./ActivityModal";
import MoveProjectModal from "./MoveProjectModal";

const DeleteBlockContext = createContext<(nodeId: string) => void>(() => {});

const ICON_PATHS: Record<string, ReactNode> = {
  play: <polygon points="8 5 19 12 8 19 8 5" fill="currentColor" stroke="none" />,
  save: (
    <>
      <path d="M5 3h11l3 3v15H5z" />
      <path d="M8 3v6h8V3" />
      <rect x="8" y="14" width="8" height="7" rx="0.5" />
    </>
  ),
  history: (
    <>
      <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
      <path d="M3 3v5h5" />
      <path d="M12 7v5l3 2" />
    </>
  ),
  code: (
    <>
      <path d="m8 8-4 4 4 4" />
      <path d="m16 8 4 4-4 4" />
      <path d="m13.5 5-3 14" />
    </>
  ),
  braces: (
    <>
      <path d="M8 4H6a2 2 0 0 0-2 2v3a2 2 0 0 1-2 2 2 2 0 0 1 2 2v3a2 2 0 0 0 2 2h2" />
      <path d="M16 4h2a2 2 0 0 1 2 2v3a2 2 0 0 0 2 2 2 2 0 0 0-2 2v3a2 2 0 0 1-2 2h-2" />
    </>
  ),
  database: (
    <>
      <ellipse cx="12" cy="5" rx="8" ry="3" />
      <path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5" />
      <path d="M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6" />
    </>
  ),
  plus: <path d="M12 5v14M5 12h14" />,
  copy: (
    <>
      <rect x="9" y="9" width="12" height="12" rx="2" />
      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
    </>
  ),
  upload: (
    <>
      <path d="M12 16V4" />
      <path d="m7 9 5-5 5 5" />
      <path d="M4 17v2a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-2" />
    </>
  ),
  arrowRight: (
    <>
      <path d="M5 12h14" />
      <path d="m13 6 6 6-6 6" />
    </>
  ),
  trash: (
    <>
      <path d="M4 7h16" />
      <path d="M9 7V4h6v3" />
      <path d="m6 7 1 13h10l1-13" />
      <path d="M10 11v5M14 11v5" />
    </>
  ),
  pencil: (
    <>
      <path d="M4 20h4l11-11-4-4L4 16v4z" />
      <path d="m13.5 6.5 4 4" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="7" />
      <path d="m20 20-3.5-3.5" />
    </>
  ),
  refresh: (
    <>
      <path d="M20 7v5h-5" />
      <path d="M4 17v-5h5" />
      <path d="M6.1 8.2A7 7 0 0 1 18.8 10M17.9 15.8A7 7 0 0 1 5.2 14" />
    </>
  ),
  sliders: (
    <>
      <path d="M4 7h10M18 7h2M4 17h2M10 17h10" />
      <circle cx="16" cy="7" r="2" />
      <circle cx="8" cy="17" r="2" />
    </>
  ),
  merge: (
    <>
      <circle cx="6" cy="6" r="2.2" />
      <circle cx="6" cy="18" r="2.2" />
      <circle cx="18" cy="12" r="2.2" />
      <path d="M8 7.5c5 0 5 4 8 4" />
      <path d="M8 16.5c5 0 5-4 8-4" />
    </>
  ),
  cpu: (
    <>
      <rect x="6" y="6" width="12" height="12" rx="2" />
      <rect x="9.5" y="9.5" width="5" height="5" rx="0.5" />
      <path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4" />
    </>
  ),
  flag: (
    <>
      <path d="M5 21V4" />
      <path d="M5 4h11l-2 4 2 4H5" />
    </>
  ),
  chart: (
    <>
      <rect x="4" y="10" width="4" height="10" rx="1" />
      <rect x="10" y="4" width="4" height="16" rx="1" />
      <rect x="16" y="13" width="4" height="7" rx="1" />
    </>
  ),
  workflow: (
    <>
      <rect x="3" y="3" width="6" height="6" rx="1.5" />
      <rect x="15" y="3" width="6" height="6" rx="1.5" />
      <rect x="9" y="15" width="6" height="6" rx="1.5" />
      <path d="M6 9v2a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V9" />
      <path d="M12 13v2" />
    </>
  ),
  check: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="m8 12 2.5 2.5L16 9" />
    </>
  ),
  message: (
    <>
      <path d="M21 12a8 8 0 0 1-8 8H5l-3 2 1.5-5A8 8 0 1 1 21 12z" />
      <path d="M8 11h8M8 15h5" />
    </>
  ),
  alert: (
    <>
      <path d="M12 3 2.5 20h19L12 3z" />
      <path d="M12 9v5" />
      <circle cx="12" cy="17" r="0.6" fill="currentColor" />
    </>
  ),
  close: <path d="m6 6 12 12M18 6 6 18" />,
  sparkles: (
    <>
      <path d="m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3z" />
      <path d="m19 15 .8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15z" />
    </>
  ),
  layers: (
    <>
      <path d="m12 3 9 5-9 5-9-5 9-5z" />
      <path d="m3 12 9 5 9-5" />
      <path d="m3 16 9 5 9-5" />
    </>
  ),
};

function Icon({
  name,
  size = 16,
  className = "",
}: {
  name: keyof typeof ICON_PATHS | string;
  size?: number;
  className?: string;
}) {
  return (
    <svg
      className={`icon ${className}`}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {ICON_PATHS[name] || ICON_PATHS.workflow}
    </svg>
  );
}

function LogoMark({ size = 32 }: { size?: number }) {
  return (
    <span className="logo-mark" style={{ width: size, height: size }} aria-hidden="true">
      <svg viewBox="0 0 32 32" width={size * 0.7} height={size * 0.7} fill="none">
        <path d="M9 10.5 16 7l7 3.5v9L16 23l-7-3.5z" stroke="white" strokeWidth="1.6" strokeLinejoin="round" opacity=".9" />
        <circle cx="16" cy="7" r="2.1" fill="white" />
        <circle cx="9" cy="10.5" r="1.7" fill="white" opacity=".8" />
        <circle cx="23" cy="10.5" r="1.7" fill="white" opacity=".8" />
        <circle cx="16" cy="15.2" r="2.2" fill="white" />
        <circle cx="11" cy="20" r="1.7" fill="white" opacity=".8" />
        <circle cx="21" cy="20" r="1.7" fill="white" opacity=".8" />
      </svg>
    </span>
  );
}

const CATEGORY_META: Record<string, { key: string; icon: string }> = {
  "Источники данных": { key: "sources", icon: "database" },
  "Подготовка данных": { key: "prep", icon: "sliders" },
  "Совмещение и выборка": { key: "combine", icon: "merge" },
  "Модели и оценка": { key: "model", icon: "cpu" },
  "Служебные": { key: "utility", icon: "flag" },
};

function categoryMeta(category: string) {
  return CATEGORY_META[category] || { key: "default", icon: "workflow" };
}

function plural(count: number, one: string, few: string, many: string): string {
  const mod10 = count % 10;
  const mod100 = count % 100;
  if (mod10 === 1 && mod100 !== 11) return `${count} ${one}`;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return `${count} ${few}`;
  return `${count} ${many}`;
}

function BlockNode({ id, data, selected }: any) {
  const def: BlockDef | undefined = data.def;
  const status = data.status || "";
  const onDelete = useContext(DeleteBlockContext);
  if (!def) {
    return <div className="block-node">Неизвестный блок: {data.blockType}</div>;
  }
  const cat = categoryMeta(def.category);
  const draft = Boolean(data.draft);
  return (
    <div className={`block-node cat-${cat.key} ${selected ? "selected" : ""} status-${status} ${draft ? "draft" : ""}`}>
      <div className="block-head">
        <span className="block-cat">
          <span className="cat-dot" />
          {def.category}
        </span>
        <div className="block-head-right">
          {draft && <span className="draft-badge">черновик</span>}
          {!draft && status && (
            <span className={`node-status ${status}`}>
              <span className="status-dot" />
              {statusLabel(status)}
            </span>
          )}
          <button
            type="button"
            className="block-delete"
            title="Удалить блок"
            aria-label="Удалить блок"
            onMouseDown={(e) => e.stopPropagation()}
            onClick={(e) => {
              e.stopPropagation();
              onDelete(id);
            }}
          >
            <Icon name="close" size={12} />
          </button>
        </div>
      </div>
      <div className="block-main">
        <span className="block-icon">
          <Icon name={cat.icon} size={15} />
        </span>
        <div className="block-title">{def.label}</div>
      </div>
      {data.stale && <div className="block-stale">контрольная точка устарела</div>}
      {data.error && (
        <div className="block-error" title={data.error}>
          {data.error}
        </div>
      )}
      <div className="ports">
        <div className="ports-col left">
          {def.inputs.map((p) => (
            <div className="port-row" key={p.name}>
              <Handle type="target" position={Position.Left} id={p.name} className="port-handle" />
              <span>{p.label}</span>
            </div>
          ))}
          {def.inputs.length === 0 && <span className="port-none">нет входов</span>}
        </div>
        <div className="ports-col right">
          {def.outputs.map((p) => (
            <div className="port-row" key={p.name}>
              <span>{p.label}</span>
              <Handle type="source" position={Position.Right} id={p.name} className="port-handle" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

const nodeTypes = { block: BlockNode };

function statusLabel(status: string): string {
  const map: Record<string, string> = {
    pending: "ожидает",
    queued: "в очереди",
    running: "выполняется",
    success: "готово",
    cached: "из кэша",
    failed: "ошибка",
    skipped: "пропущен",
    cancelled: "остановлен",
  };
  return map[status] || status;
}

function toFlowNode(n: GraphNode, defs: Record<string, BlockDef>) {
  const def = defs[n.type];
  const params: Record<string, any> = {};
  if (def) {
    for (const f of def.fields) params[f.key] = f.default;
  }
  Object.assign(params, n.params || {});
  return {
    id: n.id,
    type: "block",
    position: { x: n.position?.x ?? 0, y: n.position?.y ?? 0 },
    data: { blockType: n.type, def, params, draft: Boolean(n.draft) },
  };
}

function formatCell(v: unknown): string {
  if (v === null || v === undefined) return "NULL";
  if (typeof v === "number" && !Number.isInteger(v)) {
    return String(Number(v.toFixed(4)));
  }
  return String(v);
}

function columnsLabel(count: number): string {
  const mod10 = count % 10;
  const mod100 = count % 100;
  const word = mod10 === 1 && mod100 !== 11 ? "колонка" : mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14) ? "колонки" : "колонок";
  return `${count} ${word}`;
}

function edgeRowsOf(data: any) {
  return {
    rows_mode: data?.rows_mode || "all",
    row_limit: data?.row_limit ?? null,
    row_offset: data?.row_offset ?? 0,
    row_filter: data?.row_filter || "",
  };
}

function edgeLabel(data: any): string | undefined {
  const parts: string[] = [];
  if (Array.isArray(data?.columns) && data.columns.length) parts.push(columnsLabel(data.columns.length));
  const rows = edgeRowsOf(data);
  if (rows.rows_mode === "first" && rows.row_limit) parts.push(`первые ${rows.row_limit}`);
  else if (rows.rows_mode === "range" && rows.row_limit) parts.push(`${rows.row_limit} с ${rows.row_offset || 0}`);
  else if (rows.rows_mode === "filter") parts.push("фильтр строк");
  return parts.length ? parts.join(" · ") : undefined;
}

function toFlowEdge(e: GraphEdge) {
  const cols = e.columns && e.columns.length ? e.columns : null;
  const data = {
    columns: cols,
    rows_mode: e.rows_mode || "all",
    row_limit: e.row_limit ?? null,
    row_offset: e.row_offset ?? 0,
    row_filter: e.row_filter || "",
  };
  return {
    id: e.id,
    source: e.source,
    target: e.target,
    sourceHandle: e.sourceHandle,
    targetHandle: e.targetHandle,
    data,
    label: edgeLabel(data),
    labelStyle: { fill: "#aab9d8", fontSize: 10, fontWeight: 600 },
    labelBgStyle: { fill: "#0d1527", stroke: "#263655", strokeWidth: 1 },
    labelBgPadding: [6, 3] as [number, number],
    labelBgBorderRadius: 6,
    markerEnd: { type: MarkerType.ArrowClosed, color: "#6880b0", width: 16, height: 16 },
    style: { stroke: "#4c608c", strokeWidth: 1.6 },
  };
}

function toApiGraph(nodes: any[], edges: any[]): Graph {
  return {
    nodes: nodes.map((n) => ({
      id: n.id,
      type: n.data.blockType,
      params: n.data.params || {},
      position: { x: n.position.x, y: n.position.y },
      ...(n.data.draft ? { draft: true } : {}),
    })),
    edges: edges.map((e) => ({
      id: e.id,
      source: e.source,
      sourceHandle: e.sourceHandle || "out",
      target: e.target,
      targetHandle: e.targetHandle || "in",
      columns: e.data?.columns && e.data.columns.length ? e.data.columns : null,
      ...edgeRowsOf(e.data),
    })),
  };
}

function decorateNodes(nodesArg: any[], validation: Validation | null, run: Run | null) {
  const errorsByNode: Record<string, string[]> = {};
  const errorsByEdge: Record<string, string[]> = {};
  if (validation) {
    for (const e of validation.errors) {
      if (e.node_id) (errorsByNode[e.node_id] ||= []).push(e.message);
      if (e.edge_id) (errorsByEdge[e.edge_id] ||= []).push(e.message);
    }
  }
  return {
    nodes: nodesArg.map((n) => {
      const rn = n.data.draft ? undefined : run?.nodes?.[n.id];
      const runError = rn?.status === "failed" ? rn.error || "Ошибка запуска" : undefined;
      const validationError = n.data.draft ? undefined : errorsByNode[n.id]?.join("; ");
      return {
        ...n,
        data: {
          ...n.data,
          error: runError || validationError || undefined,
          validationError,
          status: rn?.status,
          stale: rn?.stale,
          schema: n.data.draft ? undefined : validation?.schemas?.[n.id],
        },
      };
    }),
  };
}

function decorateEdges(edgesArg: any[], validation: Validation | null) {
  const errorsByEdge: Record<string, string[]> = {};
  if (validation) {
    for (const e of validation.errors) {
      if (e.edge_id) (errorsByEdge[e.edge_id] ||= []).push(e.message);
    }
  }
  return edgesArg.map((e) => {
    const error = errorsByEdge[e.id]?.join("; ");
    return {
      ...e,
      className: error ? "edge-error" : undefined,
      data: { ...e.data, error },
      style: error ? { stroke: "#ef6b7a", strokeWidth: 2 } : { stroke: "#4c608c", strokeWidth: 1.6 },
      markerEnd: error
        ? { ...(e.markerEnd || {}), color: "#ef6b7a" }
        : { type: MarkerType.ArrowClosed, color: "#6880b0", width: 16, height: 16 },
      labelStyle: error
        ? { ...(e.labelStyle || {}), fill: "#ffadb6" }
        : { fill: "#aab9d8", fontSize: 10, fontWeight: 600 },
    };
  });
}

function schemaSummary(schema: Schema | undefined) {
  if (!schema) return null;
  if (Array.isArray(schema)) {
    return (
      <div className="schema-table">
        {schema.map((c) => (
          <div className="schema-row" key={c.name}>
            <span className="schema-name">{c.name}</span>
            <span className="schema-type">{c.type}</span>
          </div>
        ))}
      </div>
    );
  }
  return (
    <div className="schema-model">
      <div>
        <span className="muted">Модель:</span> {schema.model_type} ({schema.task})
      </div>
      <div>
        <span className="muted">Target:</span> {schema.target}
      </div>
      <div>
        <span className="muted">Признаки:</span> {schema.features.join(", ")}
      </div>
    </div>
  );
}

function UserChip({ compact = false }: { compact?: boolean }) {
  const { user, authRequired, logout } = useAuth();
  const [accountOpen, setAccountOpen] = useState(false);
  if (!user || !authRequired) {
    return <span className="local-status"><span className="status-dot" />Открытый режим</span>;
  }
  return (
    <>
      <span className={`user-chip ${compact ? "compact" : ""}`}>
        <span className="user-avatar" aria-hidden="true">{user.username.slice(0, 1).toUpperCase()}</span>
        <span className="user-name" title={user.username}>{user.username}</span>
        {user.role === "admin" && <span className="role-badge">admin</span>}
        <button type="button" className="ghost small" onClick={() => setAccountOpen(true)}>Аккаунт</button>
        <button type="button" className="ghost small" onClick={() => logout()}>Выйти</button>
      </span>
      {accountOpen && <AccountModal onClose={() => setAccountOpen(false)} />}
    </>
  );
}

export default function App() {
  const [blocks, setBlocks] = useState<BlockDef[]>([]);
  const [connections, setConnections] = useState<DbConnection[]>([]);
  const [dbKinds, setDbKinds] = useState<DbKind[]>([]);
  const [models, setModels] = useState<SavedModel[]>([]);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState<string | null>(() => {
    const m = window.location.hash.match(/^#project\/(.+)$/);
    return m ? decodeURIComponent(m[1]) : null;
  });
  const [loading, setLoading] = useState(true);
  const [fatal, setFatal] = useState("");
  const [teamsOpen, setTeamsOpen] = useState(false);
  const [commentsOpen, setCommentsOpen] = useState(false);
  const [hostsOpen, setHostsOpen] = useState(false);

  const loadProjects = useCallback(async () => {
    try {
      setProjects(await api<ProjectSummary[]>("/api/projects"));
      setFatal("");
    } catch (e) {
      setFatal(errorMessage(e));
      throw e;
    }
  }, []);

  const refreshBase = useCallback(async () => {
    try {
      const [b, c, m, k] = await Promise.all([
        api<BlockDef[]>("/api/blocks"),
        api<DbConnection[]>("/api/connections"),
        api<SavedModel[]>("/api/models"),
        api<DbKind[]>("/api/db-kinds"),
      ]);
      setBlocks(b);
      setConnections(c);
      setModels(m);
      setDbKinds(k);
      setFatal("");
    } catch (e) {
      setFatal(errorMessage(e));
      throw e;
    }
  }, []);

  useEffect(() => {
    (async () => {
      try {
        await Promise.all([refreshBase(), loadProjects()]);
      } catch {
        // Errors are surfaced via fatal/ProjectsPage banner.
      } finally {
        setLoading(false);
      }
    })();
  }, [refreshBase, loadProjects]);

  useEffect(() => {
    const onHash = () => {
      const m = window.location.hash.match(/^#project\/(.+)$/);
      setProjectId(m ? decodeURIComponent(m[1]) : null);
      if (!m) loadProjects().catch(() => {});
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [loadProjects]);

  const openProject = (id: string) => {
    window.location.hash = `project/${encodeURIComponent(id)}`;
    setProjectId(id);
  };
  const goHome = () => {
    window.location.hash = "";
    setProjectId(null);
    loadProjects().catch(() => {});
  };

  if (fatal && !blocks.length) {
    return (
      <div className="center-screen error-screen">
        <div className="splash-card">
          <div className="splash-icon error"><Icon name="alert" size={26} /></div>
          <h2>Нет связи с API</h2>
          <p>{fatal}</p>
        </div>
      </div>
    );
  }
  if (loading) {
    return (
      <div className="center-screen">
        <div className="splash-card">
          <LogoMark size={48} />
          <h2>ML Studio</h2>
          <p>Загрузка рабочего пространства…</p>
          <div className="splash-progress"><span /></div>
        </div>
      </div>
    );
  }
  return (
    <>
      {projectId && blocks.length ? (
        <ProjectEditor
          projectId={projectId}
          blocks={blocks}
          connections={connections}
          dbKinds={dbKinds}
          models={models}
          onBack={goHome}
          onRefreshData={refreshBase}
          onOpenTeams={() => setTeamsOpen(true)}
          onOpenHosts={() => setHostsOpen(true)}
        />
      ) : (
        <ProjectsPage
          projects={projects}
          onOpen={openProject}
          onOpenTeams={() => setTeamsOpen(true)}
          onOpenHosts={() => setHostsOpen(true)}
          onReload={async () => {
            await Promise.all([loadProjects(), refreshBase()]);
          }}
          error={fatal}
        />
      )}
      {teamsOpen && (
        <TeamsModal
          onClose={() => setTeamsOpen(false)}
          onChanged={() => {
            loadProjects().catch(() => {});
          }}
        />
      )}
      {hostsOpen && (
        <HostsModal
          onClose={() => setHostsOpen(false)}
          defaultProjectId={projectId}
        />
      )}
    </>
  );
}

function ProjectsPage({
  projects,
  onOpen,
  onOpenTeams,
  onOpenHosts,
  onReload,
  error,
}: {
  projects: ProjectSummary[];
  onOpen: (id: string) => void;
  onOpenTeams: () => void;
  onOpenHosts: () => void;
  onReload: () => Promise<void>;
  error: string;
}) {
  const { user, authRequired } = useAuth();
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [importing, setImporting] = useState(false);
  const [err, setErr] = useState(error);
  const [teams, setTeams] = useState<TeamInfo[]>([]);
  const [teamId, setTeamId] = useState("default");
  const [query, setQuery] = useState("");
  const [teamFilter, setTeamFilter] = useState("all");
  const [moveProject, setMoveProject] = useState<ProjectSummary | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api<TeamInfo[]>("/api/teams")
      .then((list) => {
        setTeams(list);
        const editable = list.filter((t) => t.my_role === "owner" || t.my_role === "editor");
        setTeamId((cur) => (editable.some((t) => t.id === cur) ? cur : editable[0]?.id || ""));
      })
      .catch(() => {});
  }, [authRequired, user?.id]);
  const editableTeams = teams.filter((t) => t.my_role === "owner" || t.my_role === "editor");
  const canCreate = !authRequired || editableTeams.length > 0;
  const projectTeams = teams.filter((t) => projects.some((p) => (p.team_id || "default") === t.id));
  const filteredProjects = projects.filter((p) => {
    if (teamFilter !== "all" && (p.team_id || "default") !== teamFilter) return false;
    const needle = query.trim().toLowerCase();
    if (!needle) return true;
    return [p.name, p.id, p.team_name || "", p.owner_username || ""]
      .some((value) => value.toLowerCase().includes(needle));
  });

  async function importProject(file: File) {
    setImporting(true);
    setErr("");
    try {
      const text = await file.text();
      let payload: unknown;
      try {
        payload = JSON.parse(text);
      } catch (e) {
        setErr("Некорректный JSON: " + errorMessage(e));
        return;
      }
      const importParams = teamId ? `?team_id=${encodeURIComponent(teamId)}` : "";
      const res = await api<{ project: Project; validation: Validation; connections_added: number }>(
        `/api/projects/import${importParams}`,
        {
          method: "POST",
          body: JSON.stringify(payload),
        }
      );
      await onReload();
      onOpen(res.project.id);
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setImporting(false);
    }
  }

  async function createProject() {
    const title = name.trim() || "Новый проект";
    setBusy(true);
    setErr("");
    try {
      const res = await api<{ project: Project }>("/api/projects", {
        method: "POST",
        body: JSON.stringify({ name: title, team_id: teamId || undefined }),
      });
      await onReload();
      onOpen(res.project.id);
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function duplicateProject(id: string, title: string) {
    try {
      await api(`/api/projects/${id}/duplicate`, {
        method: "POST",
        body: JSON.stringify({ name: `${title} (копия)` }),
      });
      await onReload();
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  async function removeProject(id: string, title: string) {
    if (!window.confirm(`Удалить проект «${title}»?`)) return;
    try {
      await api(`/api/projects/${id}`, { method: "DELETE" });
      await onReload();
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  return (
    <div className="projects-page">
      <div className="projects-aurora" aria-hidden="true" />
      <div className="projects-shell">
        <header className="landing-nav">
          <div className="brand">
            <LogoMark size={36} />
            <div className="brand-copy">
              <span className="brand-name">ML Studio</span>
              <span className="brand-tag">pipeline workspace</span>
            </div>
          </div>
          <div className="landing-nav-meta">
            <button className="ghost small" onClick={onOpenTeams}>
              Команды
            </button>
            <button className="ghost small" onClick={onOpenHosts}>
              Машины
            </button>
            <ThemeSwitcher />
            <UserChip />
          </div>
        </header>

        <section className="hero">
          <div className="hero-copy">
            <div className="eyebrow"><Icon name="sparkles" size={14} /> Визуальный конструктор ML-пайплайнов</div>
            <h1>
              От SQL-запроса
              <br />
              до модели <span>на одном холсте</span>
            </h1>
            <p className="hero-lead">
              Собирайте пайплайны из готовых блоков, запускайте с кэшем и контрольными точками
              и выгружайте читаемый Python-скрипт.
            </p>
            <div className="hero-features">
              <span><Icon name="database" size={14} /> SQLite · DuckDB · PostgreSQL · MySQL · SQL Server · Oracle · ClickHouse · Snowflake</span>
              <span><Icon name="cpu" size={14} /> scikit-learn</span>
              <span><Icon name="play" size={14} /> Кэш и checkpoints</span>
              <span><Icon name="code" size={14} /> Экспорт Python</span>
            </div>
          </div>

          <div className="create-card">
            <div className="create-card-head">
              <div className="create-icon"><Icon name="plus" size={20} /></div>
              <div>
                <h2>Новый проект</h2>
                <p>Начните с чистого холста или импортируйте готовый граф.</p>
              </div>
            </div>
            {editableTeams.length > 1 && (
              <label className="field create-team-field">
                <span className="field-label">Команда</span>
                <select value={teamId} onChange={(e) => setTeamId(e.target.value)}>
                  {editableTeams.map((t) => (
                    <option key={t.id} value={t.id}>{t.name}</option>
                  ))}
                </select>
              </label>
            )}
            <label className="create-label" htmlFor="project-name">Название проекта</label>
            <input
              id="project-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Например, Churn Prediction"
              onKeyDown={(e) => {
                if (e.key === "Enter") createProject();
              }}
            />
            <button className="primary create-submit" onClick={createProject} disabled={busy || importing || !canCreate}>
              <Icon name="plus" size={16} />
              {busy ? "Создание…" : "Создать проект"}
            </button>
            <div className="create-divider"><span>или</span></div>
            <input
              ref={fileRef}
              type="file"
              accept=".json,application/json"
              hidden
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) importProject(file);
              }}
            />
            {!canCreate && (
              <p className="create-hint">Ваша роль — наблюдатель. Создание и импорт проектов недоступны.</p>
            )}
            <button
              type="button"
              className="import-button"
              onClick={() => fileRef.current?.click()}
              disabled={busy || importing || !canCreate}
            >
              <Icon name="upload" size={16} />
              {importing ? "Импорт…" : "Импорт JSON"}
            </button>
            <p className="create-hint">Файлы, кэш и артефакты остаются на этом компьютере.</p>
          </div>
        </section>

        <section className="projects-section">
          <div className="section-heading">
            <div>
              <span className="section-kicker">Рабочее пространство</span>
              <h2>Проекты <span className="count-badge">{projects.length}</span></h2>
            </div>
            <button
              className="ghost small"
              onClick={() => {
                onReload().catch(() => {});
              }}
            >
              <Icon name="refresh" size={14} />
              Обновить
            </button>
          </div>
          {(err || error) && (
            <div className="banner error">
              <span><Icon name="alert" size={15} /> {err || error}</span>
            </div>
          )}
          {projects.length > 0 && (
            <div className="projects-toolbar">
              <div className="projects-search">
                <Icon name="search" size={14} />
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Поиск по названию, id, владельцу…"
                  aria-label="Поиск проектов"
                />
              </div>
              {projectTeams.length > 1 && (
                <div className="team-filter" role="group" aria-label="Фильтр по команде">
                  <button
                    type="button"
                    className={teamFilter === "all" ? "active" : ""}
                    onClick={() => setTeamFilter("all")}
                  >
                    Все команды
                  </button>
                  {projectTeams.map((t) => (
                    <button
                      key={t.id}
                      type="button"
                      className={teamFilter === t.id ? "active" : ""}
                      onClick={() => setTeamFilter(t.id)}
                    >
                      {t.name}
                    </button>
                  ))}
                </div>
              )}
              {(query.trim() || teamFilter !== "all") && (
                <span className="muted small">Найдено: {filteredProjects.length} из {projects.length}</span>
              )}
            </div>
          )}
          {projects.length === 0 && (
            <div className="empty-projects">
              <div className="empty-projects-icon"><Icon name="workflow" size={26} /></div>
              <h3>Проектов пока нет</h3>
              <p className="muted">Создайте проект и добавьте первый SQL-источник.</p>
            </div>
          )}
          {projects.length > 0 && filteredProjects.length === 0 && (
            <div className="empty-projects compact-empty">
              <h3>Ничего не найдено</h3>
              <p className="muted">Измените запрос или выберите другую команду.</p>
            </div>
          )}
          <div className="project-grid">
            {filteredProjects.map((p) => (
              <article className="project-card" key={p.id}>
                <div className="project-card-head">
                  <div className="project-icon"><Icon name="workflow" size={19} /></div>
                  <div className="project-card-title">
                    <h3>{p.name}</h3>
                    <span className="project-id">{p.id}</span>
                  </div>
                  {p.id === "demo" && <span className="pill demo-pill">Демо</span>}
                </div>
                <div className="project-meta-row">
                  {p.team_name && <span className="project-meta-pill">{p.team_name}</span>}
                  {p.owner_username && <span className="muted small">владелец: {p.owner_username}</span>}
                  {p.my_role && p.my_role !== "owner" && (
                    <span className={`role-badge role-${p.my_role}`}>
                      {p.my_role === "editor" ? "редактор" : "наблюдатель"}
                    </span>
                  )}
                </div>
                <div className="project-stats">
                  <span><strong>{plural(p.node_count, "блок", "блока", "блоков")}</strong></span>
                  <span><strong>{plural(p.edge_count, "связь", "связи", "связей")}</strong></span>
                  <span className="project-updated"><Icon name="history" size={13} /> {formatTime(p.updated_at)}</span>
                </div>
                <div className="project-card-actions">
                  <button className="primary" onClick={() => onOpen(p.id)}>
                    Открыть
                    <Icon name="arrowRight" size={15} />
                  </button>
                  {p.my_role !== "viewer" && (
                    <button
                      className="ghost icon-button"
                      title="Дублировать проект"
                      aria-label={`Дублировать проект ${p.name}`}
                      onClick={() => duplicateProject(p.id, p.name)}
                    >
                      <Icon name="copy" size={16} />
                    </button>
                  )}
                  {p.my_role === "owner" && editableTeams.some((t) => t.id !== (p.team_id || "default")) && (
                    <button
                      className="ghost small"
                      title="Перенести проект в другую команду"
                      onClick={() => setMoveProject(p)}
                    >
                      В команду
                    </button>
                  )}
                  {p.my_role === "owner" && (
                    <button
                      className="ghost icon-button delete-project"
                      title="Удалить проект"
                      aria-label={`Удалить проект ${p.name}`}
                      onClick={() => removeProject(p.id, p.name)}
                    >
                      <Icon name="trash" size={16} />
                    </button>
                  )}
                </div>
              </article>
            ))}
          </div>
        </section>

        <footer className="landing-footer">
          <span>ML Studio</span>
          <span>Локальный запуск · Python 3.11+</span>
        </footer>
      </div>
      {moveProject && (
        <MoveProjectModal
          project={moveProject}
          teams={teams}
          onClose={() => setMoveProject(null)}
          onDone={async () => {
            await onReload();
          }}
        />
      )}
    </div>
  );
}

function ProjectEditor({
  projectId,
  blocks,
  connections,
  dbKinds,
  models,
  onBack,
  onRefreshData,
  onOpenTeams,
  onOpenHosts,
}: {
  projectId: string;
  blocks: BlockDef[];
  connections: DbConnection[];
  dbKinds: DbKind[];
  models: SavedModel[];
  onBack: () => void;
  onRefreshData: () => Promise<void>;
  onOpenTeams: () => void;
  onOpenHosts: () => void;
}) {
  const { user: currentUser } = useAuth();
  const defs = useMemo(() => Object.fromEntries(blocks.map((b) => [b.type, b])), [blocks]);
  const [project, setProject] = useState<Project | null>(null);
  const projectTeam = project?.team_id || "default";
  const projectConnections = useMemo(
    () => connections.filter((c) => !c.team_id || c.team_id === projectTeam),
    [connections, projectTeam]
  );
  const projectModels = useMemo(
    () => models.filter((m) => !m.team_id || m.team_id === projectTeam),
    [models, projectTeam]
  );
  const [nodes, setNodes, onNodesChange] = useNodesState<any>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<any>([]);
  const [validation, setValidation] = useState<Validation | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [running, setRunning] = useState(false);
  const [refreshSources, setRefreshSources] = useState(false);
  const [history, setHistory] = useState<RunSummary[]>([]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [exportCode, setExportCode] = useState("");
  const [connectionsOpen, setConnectionsOpen] = useState(false);
  const [modelsOpen, setModelsOpen] = useState(false);
  const [collapsedCats, setCollapsedCats] = useState<Record<string, boolean>>({});
  const [paletteSearch, setPaletteSearch] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [renameValue, setRenameValue] = useState("");
  const [renameBusy, setRenameBusy] = useState(false);
  const [exportJsonBusy, setExportJsonBusy] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [loadingProject, setLoadingProject] = useState(true);
  const [exportCopyStatus, setExportCopyStatus] = useState("");
  const [exportFailed, setExportFailed] = useState(false);
  const pollRef = useRef<number | null>(null);
  const startingRef = useRef(false);
  const saveSeqRef = useRef(0);
  const saveChainRef = useRef<Promise<any>>(Promise.resolve());
  const graphRevRef = useRef(0);
  const runRef = useRef<Run | null>(null);
  const validationRef = useRef<Validation | null>(null);
  const projectVersionRef = useRef<number>(1);

  const selectedNode = nodes.find((n) => n.id === selectedNodeId) || null;
  const selectedEdge = edges.find((e) => e.id === selectedEdgeId) || null;
  const myRole = project?.my_role || "owner";
  const [editorBlocked, setEditorBlocked] = useState("");
  const [commentsOpen, setCommentsOpen] = useState(false);
  const [activityOpen, setActivityOpen] = useState(false);
  const readOnly = myRole === "viewer" || Boolean(editorBlocked);
  const readOnlyReason = myRole === "viewer" ? "Ваша роль — наблюдатель: изменения и запуск недоступны." : editorBlocked;

  const loadHistory = useCallback(async () => {
    try {
      const h = await api<RunSummary[]>(`/api/projects/${projectId}/runs`);
      setHistory(h);
      return h;
    } catch {
      return [];
    }
  }, [projectId]);

  const refreshValidation = useCallback(async () => {
    try {
      const res = await api<{ project: Project; validation: Validation }>(`/api/projects/${projectId}`);
      setProject(res.project);
      validationRef.current = res.validation;
      setValidation(res.validation);
      setNodes((ns: any[]) => decorateNodes(ns, res.validation, runRef.current).nodes);
      setEdges((es: any[]) => decorateEdges(es, res.validation));
    } catch (e) {
      setError(errorMessage(e));
      throw e;
    }
  }, [projectId, setNodes, setEdges]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoadingProject(true);
      setError("");
      setNotice("");
      setRunning(false);
      setPreview(null);
      setPreviewError("");
      setHistory([]);
      setHistoryOpen(false);
      setExportOpen(false);
      setExportCode("");
      setExportCopyStatus("");
      setExportFailed(false);
      setConnectionsOpen(false);
      try {
        const res = await api<{ project: Project; validation: Validation }>(`/api/projects/${projectId}`);
        if (cancelled) return;
        setProject(res.project);
        projectVersionRef.current = res.project.version ?? 1;
        validationRef.current = res.validation;
        setValidation(res.validation);
        const flowNodes = res.project.graph.nodes.map((n) => toFlowNode(n, defs));
        const flowEdges = res.project.graph.edges.map(toFlowEdge);
        const dec = decorateNodes(flowNodes, res.validation, null);
        setNodes(dec.nodes);
        setEdges(decorateEdges(flowEdges, res.validation));
        setSelectedNodeId(null);
        setSelectedEdgeId(null);
        setDirty(false);
        runRef.current = null;
        setRun(null);
        setActiveRunId(null);
        const runs = await loadHistory();
        if (!cancelled) {
          const active = runs.find((r) => ["queued", "running"].includes(r.status));
          const latest = active || runs.find((r) => r.status === "success");
          if (latest) {
            try {
              const full = await api<Run>(`/api/runs/${latest.id}`);
              if (!cancelled) {
                setActiveRunId(full.id);
                runRef.current = full;
                setRun(full);
                setRunning(active ? true : ["queued", "running"].includes(full.status));
                const dec2 = decorateNodes(flowNodes, res.validation, full);
                setNodes(dec2.nodes);
                setEdges(decorateEdges(flowEdges, res.validation));
                const evaluated = Object.entries(full.nodes || {}).find(
                  ([nid, rn]: [string, any]) =>
                    rn?.status === "success" &&
                    rn?.metrics &&
                    Object.keys(rn.metrics).length > 0 &&
                    flowNodes.some((n) => n.id === nid)
                );
                if (evaluated) setSelectedNodeId(evaluated[0]);
              }
            } catch {
              if (!cancelled && active) {
                // Server still has an active run: keep polling so UI lock matches backend.
                setActiveRunId(active.id);
                setRunning(true);
              }
            }
          }
        }
      } catch (e) {
        if (!cancelled) setError(errorMessage(e));
      } finally {
        if (!cancelled) setLoadingProject(false);
      }
    })();
    return () => {
      cancelled = true;
      if (pollRef.current) window.clearTimeout(pollRef.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, blocks.length]);

  useEffect(() => {
    if (!project || project.my_role === "viewer") {
      setEditorBlocked("");
      return;
    }
    let stopped = false;
    const acquire = async () => {
      try {
        const res = await api<{ lock: { user_id: string; username: string } }>(
          `/api/projects/${projectId}/lock`,
          { method: "POST" }
        );
        if (!stopped) {
          if (res.lock && currentUser && res.lock.user_id !== currentUser.id) {
            setEditorBlocked(`Проект сейчас редактирует ${res.lock.username}`);
          } else {
            setEditorBlocked("");
          }
        }
      } catch (e) {
        if (!stopped && /редактирует/.test(errorMessage(e))) {
          setEditorBlocked(errorMessage(e));
        }
      }
    };
    acquire();
    const timer = window.setInterval(acquire, 30000);
    return () => {
      stopped = true;
      window.clearInterval(timer);
      api(`/api/projects/${projectId}/lock`, { method: "DELETE" }).catch(() => {});
    };
  }, [projectId, project?.id, project?.my_role, currentUser?.id]);

  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  const saveWith = useCallback(
    async (nodesArg: any[], edgesArg: any[], quiet = false): Promise<Validation | null> => {
      if (readOnly) {
        if (!quiet) setNotice("Режим только просмотра: сохранение недоступно");
        return null;
      }
      const seq = ++saveSeqRef.current;
      const rev = graphRevRef.current;
      const graph = toApiGraph(nodesArg, edgesArg);
      const version = projectVersionRef.current;
      const task = saveChainRef.current.then(async () => {
        try {
          const res = await api<{ project: Project; validation: Validation }>(
            `/api/projects/${projectId}/graph?version=${version}`,
            {
              method: "PUT",
              body: JSON.stringify(graph),
            }
          );
          projectVersionRef.current = res.project.version ?? version + 1;
          if (seq !== saveSeqRef.current) {
            // A newer save is queued or finished: never overwrite fresher local state.
            return res.validation;
          }
          setProject(res.project);
          validationRef.current = res.validation;
          setValidation(res.validation);
          if (rev !== graphRevRef.current) {
            // Local edits happened while this save was in flight: keep them, stay dirty.
            setDirty(true);
            return res.validation;
          }
          const dec = decorateNodes(nodesArg, res.validation, runRef.current);
          setNodes(dec.nodes);
          setEdges(decorateEdges(edgesArg, res.validation));
          setDirty(false);
          setError("");
          if (!quiet) setNotice(res.validation.ok ? "Сохранено" : "Сохранено, но есть ошибки проверки");
          return res.validation;
        } catch (e) {
          if (seq === saveSeqRef.current && rev === graphRevRef.current) {
            setError(errorMessage(e));
          }
          return null;
        }
      });
      saveChainRef.current = task.then(() => undefined, () => undefined);
      return task;
    },
    [projectId, setEdges, setNodes, readOnly]
  );

  const saveGraph = useCallback(async (quiet = true) => {
    if (readOnly) {
      setNotice(readOnlyReason || "Режим только просмотра");
      return null;
    }
    return saveWith(nodes, edges, quiet);
  }, [saveWith, nodes, edges, readOnly, readOnlyReason]);

  const handleRunUpdate = useCallback(
    (r: Run) => {
      runRef.current = r;
      setRun(r);
      setNodes((ns: any[]) =>
        ns.map((n) => {
          const rn = n.data.draft ? undefined : r.nodes?.[n.id];
          const runError = rn?.status === "failed" ? rn.error || "Ошибка запуска" : undefined;
          return {
            ...n,
            data: {
              ...n.data,
              status: rn?.status,
              stale: rn?.stale,
              error: runError || n.data.validationError || undefined,
            },
          };
        })
      );
    },
    [setNodes]
  );

  useEffect(() => {
    if (!activeRunId) return;
    if (run && run.id === activeRunId && !["queued", "running"].includes(run.status)) {
      setRunning(false);
      return;
    }
    let stopped = false;
    let timer: number | undefined;
    const tick = async () => {
      if (stopped) return;
      try {
        const r = await api<Run>(`/api/runs/${activeRunId}`);
        if (stopped) return;
        handleRunUpdate(r);
        if (["queued", "running"].includes(r.status)) {
          timer = window.setTimeout(tick, 600);
        } else {
          setRunning(false);
          loadHistory();
          if (r.status === "success") onRefreshData().catch(() => {});
          if (r.status === "failed") setError(`Запуск не удался: ${r.error || "ошибка"}`);
        }
      } catch (e) {
        if (!stopped) {
          // Keep run lock active and retry: server run may still be executing.
          setError(errorMessage(e));
          timer = window.setTimeout(tick, 2000);
        }
      }
    };
    timer = window.setTimeout(tick, 350);
    return () => {
      stopped = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [activeRunId, run?.status, run?.id, handleRunUpdate, loadHistory, onRefreshData]);

  useEffect(() => {
    if (!selectedNodeId) {
      setPreview(null);
      setPreviewError("");
      setPreviewLoading(false);
      return;
    }
    let cancelled = false;
    setPreviewLoading(true);
    setPreviewError("");
    const params = new URLSearchParams({ limit: "50" });
    if (activeRunId) params.set("run_id", activeRunId);
    api<Preview>(`/api/projects/${projectId}/nodes/${selectedNodeId}/preview?${params.toString()}`)
      .then((p) => {
        if (!cancelled) setPreview(p);
      })
      .catch((e) => {
        if (!cancelled) {
          setPreview(null);
          setPreviewError(errorMessage(e));
        }
      })
      .finally(() => {
        if (!cancelled) setPreviewLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [
    projectId,
    selectedNodeId,
    activeRunId,
    run?.status,
    run?.finished_at,
    run?.id,
    selectedNodeId ? run?.nodes?.[selectedNodeId]?.status : undefined,
  ]);

  const startRun = useCallback(
    async (targetNodeId?: string, refreshCheckpoints?: string[]) => {
      if (readOnly) {
        setNotice(readOnlyReason || "Режим только просмотра");
        return;
      }
      if (running || startingRef.current) return;
      startingRef.current = true;
      setError("");
      setNotice("");
      try {
        const saved = await saveWith(nodes, edges, true);
        if (!saved) return;
        await saveChainRef.current;
        const current = validationRef.current ?? saved;
        if (!current.ok) {
          setNotice("Запуск отменён: исправьте ошибки проверки графа");
          return;
        }
        const res = await api<{ run_id: string }>(`/api/projects/${projectId}/run`, {
          method: "POST",
          body: JSON.stringify({
            target_node_id: targetNodeId ?? null,
            refresh_sources: refreshSources,
            refresh_checkpoints: refreshCheckpoints || [],
          }),
        });
        setNodes((ns: any[]) =>
          ns.map((n) => ({
            ...n,
            data: { ...n.data, status: undefined, error: n.data.validationError || undefined, stale: false },
          }))
        );
        runRef.current = null;
        setRun(null);
        setRunning(true);
        setActiveRunId(res.run_id);
      } catch (e) {
        setRunning(false);
        setError(errorMessage(e));
      } finally {
        startingRef.current = false;
      }
    },
    [running, saveWith, nodes, edges, projectId, refreshSources, setNodes, readOnly, readOnlyReason]
  );

  const cancelRun = useCallback(async () => {
    if (!activeRunId) return;
    try {
      await api(`/api/runs/${activeRunId}/cancel`, { method: "POST" });
      setRunning(false);
      const r = await api<Run>(`/api/runs/${activeRunId}`);
      handleRunUpdate(r);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [activeRunId, handleRunUpdate]);

  const addBlock = (def: BlockDef) => {
    if (readOnly) {
      setNotice(readOnlyReason || "Режим только просмотра");
      return;
    }
    const id = `${def.type}_${Math.random().toString(36).slice(2, 7)}`;
    const params: Record<string, any> = {};
    for (const f of def.fields) params[f.key] = f.default;
    const idx = nodes.length;
    const position = { x: 80 + (idx % 4) * 260, y: 80 + Math.floor(idx / 4) * 170 };
    const newNode = { id, type: "block", position, data: { blockType: def.type, def, params, draft: true } };
    const next = [...nodes, newNode];
    graphRevRef.current += 1;
    setNodes(next);
    setSelectedNodeId(id);
    setSelectedEdgeId(null);
    setDirty(true);
    saveWith(next, edges, true);
  };

  const toggleDraft = useCallback(
    (nodeId: string) => {
      if (readOnly) {
        setNotice(readOnlyReason || "Режим только просмотра");
        return;
      }
      const next = nodes.map((n: any) =>
        n.id === nodeId ? { ...n, data: { ...n.data, draft: !n.data.draft } } : n
      );
      graphRevRef.current += 1;
      setNodes(next);
      setDirty(true);
      saveWith(next, edges, true);
    },
    [nodes, edges, saveWith, setNodes, readOnly, readOnlyReason]
  );

  const onConnect = (conn: Connection) => {
    if (readOnly) {
      setNotice(readOnlyReason || "Режим только просмотра");
      return;
    }
    if (!conn.source || !conn.target || !conn.sourceHandle || !conn.targetHandle) return;
    const id = `e_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
    const newEdge = {
      id,
      source: conn.source,
      target: conn.target,
      sourceHandle: conn.sourceHandle,
      targetHandle: conn.targetHandle,
      data: { columns: null },
      markerEnd: { type: MarkerType.ArrowClosed, color: "#7f8fb5" },
    };
    const nextEdges = [...edges, newEdge];
    graphRevRef.current += 1;
    setEdges(nextEdges);
    setDirty(true);
    saveWith(nodes, nextEdges, true);
  };

  const isValidConnection = (conn: any) => {
    const src = nodes.find((n) => n.id === conn.source);
    const dst = nodes.find((n) => n.id === conn.target);
    if (!src || !dst || src.id === dst.id) return false;
    const sp = src.data.def?.outputs?.find((p: any) => p.name === conn.sourceHandle);
    const tp = dst.data.def?.inputs?.find((p: any) => p.name === conn.targetHandle);
    if (!sp || !tp || sp.type !== tp.type) return false;
    return !edges.some(
      (e: any) =>
        e.target === conn.target &&
        (e.targetHandle || "in") === (conn.targetHandle || "in") &&
        e.id !== conn.edgeId
    );
  };

  const onDelete = ({ nodes: deletedNodes = [], edges: deletedEdges = [] }: any) => {
    if (readOnly) {
      setNotice(readOnlyReason || "Режим только просмотра");
      return;
    }
    if (running) {
      setNotice("Идёт запуск: дождитесь завершения или остановите его, чтобы изменить граф");
      return;
    }
    const nodeIds = new Set(deletedNodes.map((n: any) => n.id));
    const edgeIds = new Set(deletedEdges.map((e: any) => e.id));
    const nextNodes = nodes.filter((n: any) => !nodeIds.has(n.id));
    const nextEdges = edges.filter(
      (e: any) => !edgeIds.has(e.id) && !nodeIds.has(e.source) && !nodeIds.has(e.target)
    );
    graphRevRef.current += 1;
    setNodes(nextNodes);
    setEdges(nextEdges);
    if (selectedNodeId && nodeIds.has(selectedNodeId)) setSelectedNodeId(null);
    const removedEdgeIds = new Set(edgeIds);
    for (const e of edges) if (nodeIds.has(e.source) || nodeIds.has(e.target)) removedEdgeIds.add(e.id);
    if (selectedEdgeId && removedEdgeIds.has(selectedEdgeId)) setSelectedEdgeId(null);
    setDirty(true);
    saveWith(nextNodes, nextEdges, true);
  };

  const deleteNodeById = useCallback(
    (nodeId: string) => {
      if (running) {
        setNotice("Идёт запуск: дождитесь завершения или остановите его, чтобы удалить блок");
        return;
      }
      const node = nodes.find((n: any) => n.id === nodeId);
      if (!node) return;
      onDelete({ nodes: [node], edges: [] });
    },
    [nodes, running, onDelete]
  );

  const updateParam = (key: string, value: any) => {
    if (readOnly) {
      setNotice(readOnlyReason || "Режим только просмотра");
      return;
    }
    if (!selectedNodeId) return;
    graphRevRef.current += 1;
    setNodes((ns: any[]) =>
      ns.map((n) =>
        n.id === selectedNodeId
          ? { ...n, data: { ...n.data, params: { ...n.data.params, [key]: value } } }
          : n
      )
    );
    setDirty(true);
  };

  const updateEdgeData = (edge: any, patch: Record<string, any>) => {
    if (readOnly) {
      setNotice(readOnlyReason || "Режим только просмотра");
      return;
    }
    const nextEdges = edges.map((e) => {
      if (e.id !== edge.id) return e;
      const data = { ...e.data, ...patch };
      if (patch.columns !== undefined) {
        data.columns = patch.columns && patch.columns.length ? patch.columns : null;
      }
      return { ...e, data, label: edgeLabel(data) };
    });
    graphRevRef.current += 1;
    setEdges(nextEdges);
    setDirty(true);
    saveWith(nodes, nextEdges, true);
  };

  const deleteEdgeById = useCallback(
    (edgeId: string) => {
      if (running) {
        setNotice("Идёт запуск: дождитесь завершения или остановите его, чтобы удалить связь");
        return;
      }
      const edge = edges.find((e: any) => e.id === edgeId);
      if (!edge) return;
      setSelectedEdgeId(null);
      onDelete({ nodes: [], edges: [edge] });
    },
    [edges, running, onDelete]
  );

  const openExport = async () => {
    setExportOpen(true);
    setExportCode("Загрузка…");
    setExportCopyStatus("");
    setExportFailed(false);
    const saved = readOnly ? null : await saveWith(nodes, edges, true);
    if (saved) await saveChainRef.current;
    const current = readOnly ? validationRef.current : saved ? validationRef.current ?? saved : null;
    if (!current || !current.ok) {
      const details = current
        ? current.errors.map((e) => e.message).join("\n# ")
        : "не удалось сохранить граф";
      setExportFailed(true);
      setExportCode("# Экспорт невозможен: исправьте ошибки проверки графа.\n# " + details);
      return;
    }
    try {
      const res = await fetch(`/api/projects/${projectId}/export`);
      if (!res.ok) throw new Error(await readError(res));
      setExportCode(await res.text());
    } catch (e) {
      setExportFailed(true);
      setExportCode("# Ошибка экспорта: " + errorMessage(e));
    }
  };

  const exportJson = async () => {
    if (exportJsonBusy) return;
    setExportJsonBusy(true);
    setError("");
    setNotice("");
    try {
      const saved = readOnly ? null : await saveWith(nodes, edges, true);
      if (!readOnly && !saved) return;
      if (saved) await saveChainRef.current;
      const current = readOnly ? validationRef.current : validationRef.current ?? saved;
      if (current && !current.ok) {
        setError("Экспорт JSON невозможен: " + current.errors.map((e) => e.message).join("; "));
        return;
      }
      const res = await fetch(`/api/projects/${projectId}/export/json`);
      if (!res.ok) throw new Error(await readError(res));
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `mlstudio_project_${projectId}.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch (e) {
      setError("Ошибка экспорта JSON: " + errorMessage(e));
    } finally {
      setExportJsonBusy(false);
    }
  };

  const startRename = () => {
    setRenameValue(project?.name || "");
    setRenaming(true);
  };

  const cancelRename = () => {
    setRenaming(false);
    setRenameValue("");
  };

  const submitRename = async () => {
    if (readOnly) {
      setNotice(readOnlyReason || "Режим только просмотра");
      return;
    }
    const nextName = renameValue.trim();
    if (!nextName) {
      setError("Название проекта не может быть пустым");
      return;
    }
    if (nextName === project?.name) {
      cancelRename();
      return;
    }
    setRenameBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ project: Project }>(`/api/projects/${projectId}`, {
        method: "PATCH",
        body: JSON.stringify({ name: nextName }),
      });
      setProject((prev) => (prev ? { ...prev, ...res.project } : res.project));
      projectVersionRef.current = res.project.version ?? projectVersionRef.current + 1;
      setRenaming(false);
      setRenameValue("");
      setNotice("Проект переименован");
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setRenameBusy(false);
    }
  };

  const closeModal = () => {
    setHistoryOpen(false);
    setExportOpen(false);
    setConnectionsOpen(false);
    setModelsOpen(false);
  };

  const paletteQuery = paletteSearch.trim().toLowerCase();
  const searching = paletteQuery.length > 0;
  const grouped = useMemo(() => {
    const g: Record<string, BlockDef[]> = {};
    for (const b of blocks) {
      if (searching) {
        const hay = `${b.label} ${b.description} ${b.category}`.toLowerCase();
        if (!hay.includes(paletteQuery)) continue;
      }
      (g[b.category] ||= []).push(b);
    }
    return g;
  }, [blocks, paletteQuery, searching]);

  if (loadingProject) {
    return <div className="center-screen">Загрузка проекта…</div>;
  }

  const selectedDef: BlockDef | undefined = selectedNode?.data?.def;

  return (
    <div className="editor-page">
      <header className="topbar">
        <div className="topbar-left">
          <button
            className="ghost back-button"
            onClick={() => {
              if (dirty && !window.confirm("Есть несохранённые изменения. Выйти без сохранения?")) return;
              onBack();
            }}
          >
            <Icon name="arrowRight" size={15} className="icon-back" />
            Проекты
          </button>
          <span className="topbar-divider" />
          <LogoMark size={28} />
          <div className="project-title">
            {renaming ? (
              <form
                className="rename-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  submitRename();
                }}
              >
                <input
                  autoFocus
                  value={renameValue}
                  onChange={(e) => setRenameValue(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") cancelRename();
                  }}
                  aria-label="Новое название проекта"
                  disabled={renameBusy}
                />
                <button type="submit" className="small primary" disabled={renameBusy || !renameValue.trim()}>
                  OK
                </button>
                <button type="button" className="small ghost" onClick={cancelRename} disabled={renameBusy}>
                  ×
                </button>
              </form>
            ) : (
              <>
                <strong>{project?.name || "Проект"}</strong>
                <button
                  type="button"
                  className="ghost icon-button"
                  title="Переименовать проект"
                  aria-label="Переименовать проект"
                  onClick={startRename}
                  disabled={!project || readOnly}
                >
                  <Icon name="pencil" size={14} />
                </button>
              </>
            )}
            {project?.team_name && <span className="project-meta-pill">{project.team_name}</span>}
            {project?.owner_username && <span className="project-owner muted small">{project.owner_username}</span>}
            {project?.my_role && project.my_role !== "owner" && (
              <span className={`role-badge role-${project.my_role}`}>
                {project.my_role === "editor" ? "редактор" : "наблюдатель"}
              </span>
            )}
            {dirty && <span className="dirty-badge">не сохранено</span>}
          </div>
        </div>
        <div className="top-actions">
          <label className="check-label refresh-toggle" title="Заново выполнить SQL-источники и зависящие от них узлы">
            <input
              type="checkbox"
              checked={refreshSources}
              onChange={(e) => setRefreshSources(e.target.checked)}
            />
            Перечитать источники
          </label>
          <button onClick={() => saveGraph(false)} disabled={running || readOnly}>
            <Icon name="save" size={14} />
            Сохранить{dirty ? " *" : ""}
          </button>
          <button className="primary run-button" onClick={() => startRun()} disabled={running || readOnly}>
            <Icon name="play" size={14} />
            {running ? "Выполняется…" : "Запустить"}
          </button>
          {running && (
            <button className="danger" onClick={cancelRun}>
              Стоп
            </button>
          )}
          <span className="topbar-divider" />
          <button
            onClick={() => {
              setHistoryOpen(true);
              loadHistory();
            }}
          >
            <Icon name="history" size={14} />
            История
          </button>
          <button onClick={() => setCommentsOpen(true)} disabled={!project}>
            <Icon name="message" size={14} />
            Обсуждение
          </button>
          <button onClick={() => setActivityOpen(true)} disabled={!project}>
            Активность
          </button>
          <button onClick={openExport}>
            <Icon name="code" size={14} />
            Экспорт Python
          </button>
          <button onClick={exportJson} disabled={exportJsonBusy}>
            <Icon name="braces" size={14} />
            {exportJsonBusy ? "Экспорт…" : "Экспорт JSON"}
          </button>
          <button
            onClick={() => {
              setModelsOpen(true);
              onRefreshData().catch(() => {});
            }}
          >
            <Icon name="cpu" size={14} />
            Модели и API
          </button>
          <button onClick={() => setConnectionsOpen(true)}>
            <Icon name="database" size={14} />
            Подключения
          </button>
          <button onClick={onOpenTeams}>
            Команды
          </button>
          <button onClick={onOpenHosts}>
            Машины
          </button>
          <ThemeSwitcher compact />
          <UserChip compact />
        </div>
      </header>

      {(error || notice) && (
        <div className={`banner ${error ? "error" : "info"}`}>
          <span className="banner-content">
            <Icon name={error ? "alert" : "check"} size={15} />
            {error || notice}
          </span>
          <button className="banner-close" onClick={() => { setError(""); setNotice(""); }}>
            <Icon name="close" size={14} />
          </button>
        </div>
      )}
      {readOnly && (
        <div className="banner warn readonly-banner">
          <span className="banner-content">
            <Icon name="alert" size={15} />
            {readOnlyReason || "Режим только просмотра"}
          </span>
        </div>
      )}

      {commentsOpen && project && (
        <CommentsModal
          projectId={projectId}
          projectName={project.name}
          currentUserId={currentUser?.id}
          canModerate={myRole === "owner"}
          onClose={() => setCommentsOpen(false)}
        />
      )}

      {activityOpen && project && (
        <ActivityModal
          projectId={projectId}
          projectName={project.name}
          onClose={() => setActivityOpen(false)}
        />
      )}

      <div className={`workspace ${readOnly ? "workspace-readonly" : ""}`}>
        <aside className="palette">
          <div className="palette-head">
            <div className="palette-title">Библиотека блоков</div>
            <span className="pill outline-pill">{blocks.length} блоков</span>
          </div>
          <div className="palette-subtitle">Нажмите на блок, чтобы добавить его на холст</div>

          <div className="palette-search">
            <Icon name="search" size={14} />
            <input
              type="search"
              value={paletteSearch}
              onChange={(e) => setPaletteSearch(e.target.value)}
              placeholder="Поиск блоков…"
              aria-label="Поиск блоков"
            />
          </div>
          {searching && Object.keys(grouped).length === 0 && (
            <div className="palette-empty muted">Ничего не найдено</div>
          )}
          {Object.entries(grouped).map(([category, list]) => {
            const collapsed = !searching && !!collapsedCats[category];
            const cat = categoryMeta(category);
            return (
              <section className={`palette-group cat-${cat.key} ${collapsed ? "collapsed" : ""}`} key={category}>
                <button
                  type="button"
                  className="palette-cat"
                  aria-expanded={!collapsed}
                  onClick={() => {
                    if (!searching) {
                      setCollapsedCats((prev) => ({ ...prev, [category]: !prev[category] }));
                    }
                  }}
                >
                  <span className="palette-cat-icon"><Icon name={cat.icon} size={13} /></span>
                  <span className="palette-cat-label">{category}</span>
                  <span className="palette-count">{list.length}</span>
                  <span className="palette-caret">{collapsed ? "▸" : "▾"}</span>
                </button>
                {!collapsed && (
                  <div className="palette-list">
                    {list.map((b) => (
                      <button className="palette-item" key={b.type} title={b.description} onClick={() => addBlock(b)}>
                        <span>{b.label}</span>
                        <span className="palette-plus"><Icon name="plus" size={13} /></span>
                      </button>
                    ))}
                  </div>
                )}
              </section>
            );
          })}
        </aside>

        <main className="center-col">
          <div className="canvas-wrap">
            <div className="canvas-meta">
              <span className={`canvas-validity ${validation ? (validation.ok ? "ok" : "bad") : ""}`}>
                <Icon name={validation?.ok ? "check" : "alert"} size={14} />
                {validation ? (validation.ok ? "Граф валиден" : "Есть ошибки") : "Проверка…"}
              </span>
              <span className="canvas-meta-sep" />
              <span>{plural(nodes.length, "блок", "блока", "блоков")}</span>
              <span className="canvas-meta-sep" />
              <span>{plural(edges.length, "связь", "связи", "связей")}</span>
              {nodes.some((n: any) => n.data?.draft) && (
                <>
                  <span className="canvas-meta-sep" />
                  <span className="muted">{nodes.filter((n: any) => n.data?.draft).length} черн.</span>
                </>
              )}
            </div>
            <DeleteBlockContext.Provider value={deleteNodeById}>
              <ReactFlow
                nodes={nodes}
                edges={edges}
                onNodesChange={(changes) => {
                  if (changes.some((c: any) => c.type === "position" || c.type === "remove" || c.type === "replace")) {
                    graphRevRef.current += 1;
                  }
                  onNodesChange(changes);
                }}
                onEdgesChange={(changes) => {
                  if (changes.some((c: any) => c.type === "remove" || c.type === "replace")) {
                    graphRevRef.current += 1;
                  }
                  onEdgesChange(changes);
                }}
                onBeforeDelete={async () => {
                  if (running) {
                    setNotice("Идёт запуск: дождитесь завершения или остановите его, чтобы изменить граф");
                    return false;
                  }
                  return true;
                }}
                onConnect={onConnect}
                onNodeClick={(_e, node) => {
                  setSelectedNodeId(node.id);
                  setSelectedEdgeId(null);
                }}
                onEdgeClick={(_e, edge) => {
                  setSelectedEdgeId(edge.id);
                  setSelectedNodeId(null);
                }}
                onEdgeDoubleClick={(_e, edge) => deleteEdgeById(edge.id)}
                onPaneClick={() => {
                  setSelectedNodeId(null);
                  setSelectedEdgeId(null);
                }}
                onDelete={onDelete}
                onNodeDragStop={() => {
                  graphRevRef.current += 1;
                  setDirty(true);
                }}
                isValidConnection={isValidConnection}
                nodeTypes={nodeTypes}
                fitView
                fitViewOptions={{ padding: 0.08, maxZoom: 1 }}
                minZoom={0.2}
                maxZoom={1.8}
                deleteKeyCode={["Backspace", "Delete"]}
                connectionLineStyle={{ stroke: "#6e9eff", strokeWidth: 1.8 }}
                proOptions={{ hideAttribution: true }}
              >
                <Background variant={BackgroundVariant.Dots} gap={22} size={1.3} color="#2b3a5a" />
                <Controls />
                <MiniMap pannable zoomable nodeColor="#3d507a" nodeStrokeColor="#5f78ad" maskColor="rgba(8,12,23,0.72)" />
              </ReactFlow>
            </DeleteBlockContext.Provider>
          </div>
          <ResultPanel
            projectId={projectId}
            preview={preview}
            previewLoading={previewLoading}
            previewError={previewError}
            selectedNode={selectedNode}
            selectedDef={selectedDef}
            run={run}
            onOpenHistory={() => {
              setHistoryOpen(true);
              loadHistory();
            }}
          />
        </main>

        <aside className="inspector">
          {selectedNode && selectedDef ? (
            <NodeInspector
              node={selectedNode}
              def={selectedDef}
              validation={validation}
              connections={projectConnections}
              models={projectModels}
              onParam={updateParam}
              onToggleDraft={() => toggleDraft(selectedNode.id)}
              onRunToNode={() => startRun(selectedNode.id)}
              onRefreshCheckpoint={() => startRun(selectedNode.id, [selectedNode.id])}
              onDelete={() => deleteNodeById(selectedNode.id)}
              running={running}
            />
          ) : selectedEdge ? (
            <EdgeInspector
              edge={selectedEdge}
              nodes={nodes}
              validation={validation}
              onColumns={(cols) => updateEdgeData(selectedEdge, { columns: cols })}
              onRows={(patch) => updateEdgeData(selectedEdge, patch)}
              onDelete={() => deleteEdgeById(selectedEdge.id)}
            />
          ) : (
            <div className="inspector-empty">
              <div className="inspector-empty-icon"><Icon name="workflow" size={24} /></div>
              <h3>Инспектор</h3>
              <p className="muted">Выберите блок или связь на холсте, чтобы настроить параметры.</p>
              <div className="hint-list">
                <div><span>1</span> Выберите блок</div>
                <div><span>2</span> Настройте параметры или колонки на связи</div>
                <div><span>3</span> Запустите граф и смотрите метрики</div>
              </div>
              <p className="muted small">
                Соединяйте блоки за порты. Удалить блок можно крестиком, кнопкой в инспекторе или клавишей Delete.
              </p>
            </div>
          )}

          <div className={`validation-box ${validation ? (validation.ok ? "ok" : "bad") : ""}`}>
            <div className="section-title">Проверка графа</div>
            {validation?.ok && (
              <div className="ok-text"><Icon name="check" size={15} /> Граф валиден</div>
            )}
            {validation && !validation.ok && (
              <div className="error-list">
                {validation.errors.map((e, i) => (
                  <div className="error-item" key={i}>
                    <Icon name="alert" size={14} />
                    <span>
                      {e.message}
                      {e.node_id && <span className="muted"> · {e.node_id}</span>}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </aside>
      </div>

      {historyOpen && (
        <div className="modal-backdrop" onClick={closeModal}>
          <div className="modal wide" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <div>
                <h3>История запусков и метрики</h3>
                <p className="modal-subtitle">Сравнивайте запуски и открывайте результаты прошлых вычислений.</p>
              </div>
              <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={closeModal}>
                <Icon name="close" size={16} />
              </button>
            </div>
            <HistoryTable
              history={history}
              activeRunId={activeRunId}
              busy={running}
              onReload={loadHistory}
              onDelete={async (id) => {
                if (!window.confirm("Удалить запуск из истории? Сохранённые модели и кэш останутся.")) return;
                try {
                  await api(`/api/runs/${id}`, { method: "DELETE" });
                  if (activeRunId === id) {
                    setActiveRunId(null);
                    setRun(null);
                    setPreview(null);
                  }
                  await loadHistory();
                } catch (e) {
                  setError(errorMessage(e));
                }
              }}
              onSelect={async (id) => {
                if (running) return;
                try {
                  const r = await api<Run>(`/api/runs/${id}`);
                  setActiveRunId(id);
                  handleRunUpdate(r);
                  setRunning(["queued", "running"].includes(r.status));
                  setHistoryOpen(false);
                } catch (e) {
                  setError(errorMessage(e));
                }
              }}
            />
          </div>
        </div>
      )}

      {exportOpen && (
        <div className="modal-backdrop" onClick={closeModal}>
          <div className="modal wide" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <div>
                <h3>Экспорт Python</h3>
                <p className="modal-subtitle">Тот же код, который выполняет runtime. Запускается без ML Studio.</p>
              </div>
              <div className="modal-actions">
                {exportCopyStatus && <span className="muted small">{exportCopyStatus}</span>}
                <button
                  disabled={exportCode === "Загрузка…" || exportFailed}
                  onClick={async () => {
                    try {
                      if (!navigator.clipboard?.writeText) throw new Error("буфер обмена недоступен");
                      await navigator.clipboard.writeText(exportCode);
                      setExportCopyStatus("Код скопирован");
                    } catch (e) {
                      setExportCopyStatus("Не удалось скопировать: " + errorMessage(e));
                    }
                  }}
                >
                  <Icon name="layers" size={14} />
                  Копировать
                </button>
                <button
                  className="primary"
                  disabled={exportCode === "Загрузка…" || exportFailed}
                  onClick={() => {
                    const blob = new Blob([exportCode], { type: "text/x-python" });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement("a");
                    a.href = url;
                    a.download = `ml_pipeline_${projectId}.py`;
                    a.click();
                    setTimeout(() => URL.revokeObjectURL(url), 0);
                  }}
                >
                  Скачать .py
                </button>
                <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={closeModal}>
                  <Icon name="close" size={16} />
                </button>
              </div>
            </div>
            <pre className="code-block">{exportCode}</pre>
          </div>
        </div>
      )}

      {connectionsOpen && (
        <ConnectionsModal
          connections={connections}
          dbKinds={dbKinds}
          onClose={closeModal}
          onRefresh={async () => {
            await onRefreshData();
            await refreshValidation();
          }}
        />
      )}

      {modelsOpen && (
        <ModelsModal
          models={models}
          onClose={closeModal}
          onRefresh={onRefreshData}
        />
      )}
    </div>
  );
}

function NodeInspector({
  node,
  def,
  validation,
  connections,
  models,
  onParam,
  onToggleDraft,
  onRunToNode,
  onRefreshCheckpoint,
  onDelete,
  running,
}: {
  node: any;
  def: BlockDef;
  validation: Validation | null;
  connections: DbConnection[];
  models: SavedModel[];
  onParam: (key: string, value: any) => void;
  onToggleDraft: () => void;
  onRunToNode: () => void;
  onRefreshCheckpoint: () => void;
  onDelete: () => void;
  running: boolean;
}) {
  const schemaByPort = validation?.schemas?.[node.id] || {};
  const cat = categoryMeta(def.category);
  return (
    <div className="inspector-content">
      <div className="inspector-head">
        <div className="inspector-heading">
          <span className={`inspector-block-icon cat-${cat.key}`}>
            <Icon name={cat.icon} size={18} />
          </span>
          <div>
            <h3>{def.label}</h3>
            <p className="muted small">{def.description}</p>
          </div>
        </div>
        <button
          type="button"
          className="ghost small inspector-delete"
          title="Удалить выбранный блок (Delete)"
          onClick={onDelete}
          disabled={running}
        >
          <Icon name="trash" size={14} />
          Удалить
        </button>
      </div>
      <div className="node-id muted small">ID · {node.id}</div>
      {node.data.draft ? (
        <div className="box draft-box">
          <div><strong>Черновик.</strong> Блок хранится на холсте, но не проверяется, не участвует в запуске и не попадает в экспорт.</div>
          <button type="button" className="small primary" onClick={onToggleDraft} disabled={running}>
            Включить в запуск
          </button>
        </div>
      ) : (
        <button type="button" className="ghost small draft-toggle" onClick={onToggleDraft} disabled={running}>
          Перевести в черновики
        </button>
      )}
      {!node.data.draft && node.data.error && <div className="box error">{node.data.error}</div>}
      {!node.data.draft && node.data.stale && (
        <div className="box warn">Контрольная точка устарела: вход изменился, но пока используется закреплённый снимок.</div>
      )}

      <div className="section-title">Параметры</div>
      {def.fields.length === 0 && <div className="muted small">У блока нет параметров.</div>}
      {def.fields.map((f) => (
        <FieldInput
          key={`${node.id}:${f.key}`}
          field={f}
          value={node.data.params[f.key]}
          connections={connections}
          models={models}
          onChange={(v) => onParam(f.key, v)}
        />
      ))}

      {!node.data.draft && (
        <div className="run-to-node">
          <button className="primary small" onClick={onRunToNode} disabled={running}>
            Запустить до этого узла
          </button>
          {def.type === "checkpoint" && (
            <button className="small" onClick={onRefreshCheckpoint} disabled={running}>
              Пересчитать контрольную точку
            </button>
          )}
        </div>
      )}
      <div className="muted small">Блок также можно удалить клавишей Delete или Backspace на холсте.</div>

      <div className="section-title">Выходные схемы</div>
      {def.outputs.map((p) => (
        <div className="schema-block" key={p.name}>
          <div className="schema-port">{p.label}</div>
          {schemaByPort[p.name] ? schemaSummary(schemaByPort[p.name]) : <div className="muted small">Нет схемы</div>}
        </div>
      ))}
    </div>
  );
}

function FieldInput({
  field,
  value,
  connections,
  models,
  onChange,
}: {
  field: FieldDef;
  value: any;
  connections: DbConnection[];
  models: SavedModel[];
  onChange: (v: any) => void;
}) {
  return (
    <label className="field">
      <span className="field-label">{field.label}</span>
      {field.type === "textarea" || field.type === "json" ? (
        <textarea
          className={field.type === "json" ? "mono" : ""}
          rows={field.type === "json" ? 3 : 4}
          value={value ?? ""}
          placeholder={field.placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : field.type === "select" ? (
        <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
          {(field.options || []).map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      ) : field.type === "connection" ? (
        <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
          <option value="">— выберите подключение —</option>
          {connections.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name} ({c.kind})
            </option>
          ))}
        </select>
      ) : field.type === "model" ? (
        <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
          <option value="">— выберите модель —</option>
          {models.map((m) => (
            <option key={m.id} value={m.id}>
              {m.id} · {m.name}
            </option>
          ))}
        </select>
      ) : field.type === "model_types" ? (
        <div className="multi-options">
          {(field.options || []).map((o) => {
            const selected = String(value ?? "")
              .split(",")
              .map((x) => x.trim())
              .filter(Boolean);
            const active = selected.includes(o.value);
            return (
              <button
                key={o.value}
                type="button"
                className={`multi-option${active ? " active" : ""}`}
                onClick={() => {
                  const next = active
                    ? selected.filter((x) => x !== o.value)
                    : [...selected, o.value];
                  onChange(next.join(","));
                }}
              >
                {o.label}
              </button>
            );
          })}
        </div>
      ) : field.type === "number" ? (
        <NumberField value={value} placeholder={field.placeholder} onChange={onChange} />
      ) : (
        <input
          type="text"
          value={value ?? ""}
          placeholder={field.placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </label>
  );
}

function NumberField({
  value,
  placeholder,
  onChange,
}: {
  value: any;
  placeholder?: string;
  onChange: (v: number) => void;
}) {
  const [text, setText] = useState(value === undefined || value === null ? "" : String(value));
  useEffect(() => {
    setText((prev) => {
      if (prev !== "" && Number(prev) === Number(value)) return prev;
      return value === undefined || value === null ? "" : String(value);
    });
  }, [value]);
  return (
    <input
      type="number"
      step="any"
      value={text}
      placeholder={placeholder}
      onChange={(e) => {
        const raw = e.target.value;
        setText(raw);
        if (raw.trim() === "") return;
        const num = Number(raw);
        if (Number.isFinite(num)) onChange(num);
      }}
      onBlur={() => {
        const raw = text.trim();
        if (raw === "") {
          setText(value === undefined || value === null ? "" : String(value));
          return;
        }
        const num = Number(raw);
        if (Number.isFinite(num)) onChange(num);
        else setText(value === undefined || value === null ? "" : String(value));
      }}
    />
  );
}

function EdgeInspector({
  edge,
  nodes,
  validation,
  onColumns,
  onRows,
  onDelete,
}: {
  edge: any;
  nodes: any[];
  validation: Validation | null;
  onColumns: (cols: string[] | null) => void;
  onRows: (patch: Record<string, any>) => void;
  onDelete: () => void;
}) {
  const srcNode = nodes.find((n) => n.id === edge.source);
  const dstNode = nodes.find((n) => n.id === edge.target);
  const srcHandle = edge.sourceHandle || "out";
  const rawSchema = validation?.schemas?.[edge.source]?.[srcHandle];
  const srcPortType = srcNode?.data?.def?.outputs?.find((p: any) => p.name === srcHandle)?.type;
  const isTable = srcPortType ? srcPortType === "table" : Array.isArray(rawSchema);
  const allCols: { name: string; type: string }[] = Array.isArray(rawSchema) ? (rawSchema as any) : [];
  const stored = edge.data?.columns;
  const isAll = !stored || stored.length === 0;
  const current: string[] = isAll ? allCols.map((c) => c.name) : stored;
  const knownSelected = allCols.filter((c) => current.includes(c.name)).map((c) => c.name);
  const checkedCount = isAll ? allCols.length : knownSelected.length;
  const rows = edgeRowsOf(edge.data);
  const [filterDraft, setFilterDraft] = useState(rows.row_filter || "");
  const [offsetDraft, setOffsetDraft] = useState(rows.row_offset ?? 0);
  const onRowsRef = useRef(onRows);
  onRowsRef.current = onRows;
  const filterTimerRef = useRef<number | null>(null);

  useEffect(() => {
    setFilterDraft(rows.row_filter || "");
    setOffsetDraft(rows.row_offset ?? 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [edge.id, rows.rows_mode]);

  useEffect(() => {
    if (rows.rows_mode !== "filter") return;
    if (filterDraft === (rows.row_filter || "")) return;
    const timer = window.setTimeout(() => {
      filterTimerRef.current = null;
      onRowsRef.current({ row_filter: filterDraft });
    }, 500);
    filterTimerRef.current = timer;
    return () => {
      window.clearTimeout(timer);
      if (filterTimerRef.current === timer) filterTimerRef.current = null;
    };
  }, [filterDraft, rows.rows_mode, rows.row_filter, edge.id]);

  const commitFilter = () => {
    if (filterTimerRef.current !== null) {
      window.clearTimeout(filterTimerRef.current);
      filterTimerRef.current = null;
    }
    if (filterDraft !== (rows.row_filter || "")) onRowsRef.current({ row_filter: filterDraft });
  };

  const toggle = (name: string) => {
    const base = isAll ? allCols.map((c) => c.name) : knownSelected;
    const checked = base.includes(name);
    const next = checked
      ? base.filter((c) => c !== name)
      : allCols.map((c) => c.name).filter((c) => base.includes(c) || c === name);
    if (allCols.length > 0 && next.length === 0) return;
    if (next.length === allCols.length) onColumns(null);
    else onColumns(next);
  };

  return (
    <div className="inspector-content">
      <div className="inspector-head">
        <div>
          <h3>Связь</h3>
          <p className="muted small">
            {srcNode?.data?.def?.label || edge.source} → {dstNode?.data?.def?.label || edge.target}
          </p>
        </div>
        <button
          type="button"
          className="danger small inspector-delete"
          title="Удалить выбранную связь (Delete)"
          onClick={onDelete}
        >
          Удалить связь
        </button>
      </div>
      <div className="muted small">
        {edge.sourceHandle} → {edge.targetHandle}
      </div>
      <div className="hint-row">
        <span>Удалить связь можно двойным нажатием по ней на холсте или клавишей Delete.</span>
      </div>
      {edge.data?.error && <div className="box error">{edge.data.error}</div>}
      {isTable && (
        <>
          <div className="section-title">Строки, которые идут дальше</div>
          <div className="form-grid edge-rows-grid">
            <label className="field">
              <span className="field-label">Режим выбора строк</span>
              <select
                value={rows.rows_mode}
                onChange={(e) => {
                  const mode = e.target.value;
                  setFilterDraft("");
                  setOffsetDraft(0);
                  if (mode === "all") {
                    onRows({ rows_mode: mode, row_limit: null, row_offset: 0, row_filter: "" });
                  } else if (mode === "filter") {
                    onRows({ rows_mode: mode, row_limit: null, row_offset: 0, row_filter: "" });
                  } else if (mode === "first") {
                    onRows({ rows_mode: mode, row_limit: rows.row_limit || 100, row_offset: 0, row_filter: "" });
                  } else {
                    onRows({ rows_mode: mode, row_limit: rows.row_limit || 100, row_offset: 0, row_filter: "" });
                  }
                }}
              >
                <option value="all">Все строки</option>
                <option value="first">Первые N строк</option>
                <option value="range">Диапазон: N строк со смещением</option>
                <option value="filter">Фильтр SQL-условием</option>
              </select>
            </label>
            {(rows.rows_mode === "first" || rows.rows_mode === "range") && (
              <label className="field">
                <span className="field-label">Сколько строк</span>
                <input
                  type="number"
                  min={1}
                  value={rows.row_limit ?? ""}
                  onChange={(e) =>
                    onRows({ row_limit: e.target.value === "" ? null : Number(e.target.value) })
                  }
                  placeholder="100"
                />
              </label>
            )}
            {rows.rows_mode === "range" && (
              <label className="field">
                <span className="field-label">Смещение (пропустить строк)</span>
                <input
                  type="number"
                  min={0}
                  value={offsetDraft}
                  onChange={(e) => {
                    const value = Number(e.target.value || 0);
                    setOffsetDraft(value);
                    onRows({ row_offset: value });
                  }}
                />
              </label>
            )}
            {rows.rows_mode === "filter" && (
              <label className="field span-2">
                <span className="field-label">SQL-условие WHERE (DuckDB)</span>
                <input
                  value={filterDraft}
                  onChange={(e) => setFilterDraft(e.target.value)}
                  onBlur={commitFilter}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") commitFilter();
                  }}
                  placeholder="amount > 100 AND region = 'North'"
                />
              </label>
            )}
          </div>
          {rows.rows_mode === "filter" && (
            <div className="muted small edge-script-hint">
              Можно использовать функции DuckDB: <code>amount &gt; 100</code>, <code>lower(region) = 'north'</code>, <code>amount BETWEEN 10 AND 50</code>.
            </div>
          )}
        </>
      )}
      <div className="section-title">Колонки, которые идут дальше</div>
      {isTable && allCols.length > 0 ? (
        <>
          <div className="edge-columns">
            {allCols.map((c) => (
              <label className="check-row" key={c.name}>
                <input
                  type="checkbox"
                  checked={current.includes(c.name)}
                  disabled={current.includes(c.name) && checkedCount <= 1}
                  onChange={() => toggle(c.name)}
                />
                <span>{c.name}</span>
                <span className="schema-type">{c.type}</span>
              </label>
            ))}
          </div>
          <button className="small" onClick={() => onColumns(null)} disabled={isAll}>
            Все колонки
          </button>
        </>
      ) : isTable ? (
        <div className="muted small">Схема источника пока недоступна: исправьте ошибки в блоке-источнике.</div>
      ) : (
        <div className="muted small">Для порта модели выбор колонок не применяется.</div>
      )}
    </div>
  );
}

function ResultPanel({
  projectId,
  preview,
  previewLoading,
  previewError,
  selectedNode,
  selectedDef,
  run,
  onOpenHistory,
}: {
  projectId: string;
  preview: Preview | null;
  previewLoading: boolean;
  previewError: string;
  selectedNode: any;
  selectedDef?: BlockDef;
  run: Run | null;
  onOpenHistory: () => void;
}) {
  const metrics = preview?.metrics || (selectedNode && run?.nodes?.[selectedNode.id]?.metrics) || null;
  const nodeRun = selectedNode ? run?.nodes?.[selectedNode.id] : null;
  return (
    <section className="result-panel">
      <div className="result-head">
        <div className="result-title">
          <span className="result-icon"><Icon name="chart" size={15} /></span>
          <span className="result-heading-text">
            Результат{selectedDef ? `: ${selectedDef.label}` : ""}
          </span>
          {preview?.run_id && <span className="result-run meta-chip">{preview.run_id}</span>}
          {preview?.stale && <span className="badge warn">checkpoint устарел</span>}
          {nodeRun?.status && <span className={`node-status ${nodeRun.status}`}>{statusLabel(nodeRun.status)}</span>}
        </div>
        <button className="ghost small" onClick={onOpenHistory}>
          <Icon name="history" size={14} />
          История
        </button>
      </div>
      {!selectedNode && (
        <div className="result-empty result-empty-rich">
          <div className="result-empty-icon"><Icon name="chart" size={22} /></div>
          <div>
            <strong>Здесь появится результат</strong>
            <span>Выберите блок, чтобы увидеть метрики, схему и первые строки данных.</span>
          </div>
        </div>
      )}
      {selectedNode && previewLoading && (
        <div className="result-empty muted result-loading"><span className="spinner" /> Загрузка результата…</div>
      )}
      {selectedNode && !previewLoading && previewError && (
        <div className={nodeRun?.status === "failed" ? "result-empty error-text" : "result-empty muted"}>
          {nodeRun?.status === "failed"
            ? nodeRun.error || "Ошибка выполнения узла"
            : nodeRun?.status === "running" || nodeRun?.status === "pending"
            ? "Узел ещё выполняется…"
            : previewError.includes("Нет результатов") || previewError.includes("нет результата")
            ? "Результата пока нет. Запустите граф или этот узел."
            : previewError}
        </div>
      )}
      {selectedNode && !previewLoading && !previewError && preview && (
        <div className="result-body">
          {metrics && (
            <div className="metrics-row">
              {Object.entries(metrics).map(([k, v]) => (
                <div className="metric-card" key={k}>
                  <div className="metric-name">{k}</div>
                  <div className="metric-value">{metricValue(v)}</div>
                </div>
              ))}
            </div>
          )}
          {preview.kind === "table" && preview.columns && (
            <div className="preview-wrap">
              <div className="preview-meta">
                <span className="meta-chip"><Icon name="layers" size={12} /> {plural(preview.total_rows, "строка", "строки", "строк")}</span>
                <span className="meta-chip">показаны первые {preview.rows?.length || 0}</span>
                <span className="meta-chip">порт {preview.port}</span>
                <a
                  className="ghost-link small"
                  href={`/api/projects/${projectId}/nodes/${selectedNode.id}/preview.csv${
                    preview.run_id ? `?run_id=${encodeURIComponent(preview.run_id)}` : ""
                  }`}
                  download
                >
                  Скачать CSV
                </a>
              </div>
              <div className="table-scroll">
                <table className="preview-table">
                  <thead>
                    <tr>
                      {preview.columns.map((c) => (
                        <th key={c.name} title={c.type}>
                          {c.name}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {(preview.rows || []).map((row, i) => (
                      <tr key={i}>
                        {row.map((v, j) => (
                          <td key={j} className={v === null || v === undefined ? "cell-null" : ""}>
                            {formatCell(v)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {(preview.summary || []).length > 0 && (
                <details className="preview-summary">
                  <summary>Профиль колонок</summary>
                  <div className="table-scroll">
                    <table className="preview-table">
                      <thead>
                        <tr>
                          <th>Колонка</th>
                          <th>Тип</th>
                          <th>Уникальных</th>
                          <th>Пропуски</th>
                          <th>Мин</th>
                          <th>Макс</th>
                          <th>Среднее</th>
                        </tr>
                      </thead>
                      <tbody>
                        {(preview.summary || []).map((s, i) => (
                          <tr key={String(s.column_name ?? i)}>
                            <td>{formatCell(s.column_name)}</td>
                            <td>{formatCell(s.column_type)}</td>
                            <td>{formatCell(s.approx_unique)}</td>
                            <td>{s.null_percentage === null || s.null_percentage === undefined ? "—" : `${Number(s.null_percentage).toFixed(1)}%`}</td>
                            <td>{formatCell(s.min)}</td>
                            <td>{formatCell(s.max)}</td>
                            <td>{s.avg === null || s.avg === undefined ? "—" : formatCell(Number(s.avg))}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </details>
              )}
            </div>
          )}
          {preview.kind === "model" && (
            <div className="model-preview">
              <div className="model-preview-title"><span className="block-icon"><Icon name="cpu" size={15} /></span> Обученная модель</div>
              {preview.meta && (
                <div className="kv">
                  <div><span className="muted">Тип:</span> {preview.meta.model_type}</div>
                  <div><span className="muted">Задача:</span> {preview.meta.task}</div>
                  <div><span className="muted">Target:</span> {preview.meta.target}</div>
                  <div><span className="muted">Признаки:</span> {(preview.meta.features || []).join(", ")}</div>
                </div>
              )}
            </div>
          )}
          {preview.kind === "none" && <div className="muted">У узла нет табличного результата.</div>}
        </div>
      )}
    </section>
  );
}

function UnionMetrics(history: RunSummary[]): Record<string, (h: RunSummary) => number | undefined> {
  const keys = new Set<string>();
  for (const h of history) {
    for (const m of Object.values(h.metrics || {})) for (const k of Object.keys(m)) keys.add(k);
  }
  const out: Record<string, (h: RunSummary) => number | undefined> = {};
  for (const k of keys) {
    out[k] = (h: RunSummary) => {
      for (const m of Object.values(h.metrics || {})) {
        if (m[k] !== undefined) return m[k];
      }
      return undefined;
    };
  }
  return out;
}

function HistoryTable({
  history,
  activeRunId,
  busy,
  onReload,
  onSelect,
  onDelete,
}: {
  history: RunSummary[];
  activeRunId: string | null;
  busy: boolean;
  onReload: () => Promise<any>;
  onSelect: (id: string) => void;
  onDelete: (id: string) => void;
}) {
  const getters = useMemo(() => UnionMetrics(history), [history]);
  const metricKeys = Object.keys(getters);
  return (
    <div className="history-wrap">
      <div className="modal-toolbar">
        <button className="small" onClick={() => onReload()}>Обновить</button>
        <span className="muted small">
          {busy
            ? "Идёт выполнение запуска: выбор другого запуска станет доступен после его завершения или отмены."
            : "Клик по строке откроет результаты запуска на холсте."}
        </span>
      </div>
      {history.length === 0 && <div className="muted result-empty">Запусков ещё нет.</div>}
      {history.length > 0 && (
        <div className="table-scroll history-scroll">
          <table className="preview-table history-table">
            <thead>
              <tr>
                <th>Запуск</th>
                <th>Статус</th>
                <th>Цель</th>
                {metricKeys.map((k) => (
                  <th key={k}>{k}</th>
                ))}
                <th />
              </tr>
            </thead>
            <tbody>
              {history.map((h) => (
                <tr
                  key={h.id}
                  className={`${h.id === activeRunId ? "active-row" : ""} ${busy ? "disabled-row" : ""}`}
                  onClick={() => {
                    if (!busy) onSelect(h.id);
                  }}
                >
                  <td title={h.id}>{formatTime(h.created_at)}</td>
                  <td>
                    <span className={`node-status ${h.status}`}>{statusLabel(h.status)}</span>
                  </td>
                  <td>{h.target_node_id || "весь граф"}</td>
                  {metricKeys.map((k) => {
                    const v = getters[k](h);
                    return <td key={k}>{v === undefined ? "—" : metricValue(v)}</td>;
                  })}
                  <td>
                    <div className="history-actions">
                      <a
                        className="ghost-link small"
                        href={`/api/runs/${h.id}/script`}
                        download
                        title="Скачать Python-скрипт запуска"
                        onClick={(e) => e.stopPropagation()}
                      >
                        Скрипт
                      </a>
                      <a
                        className="ghost-link small"
                        href={`/api/runs/${h.id}/log`}
                        target="_blank"
                        rel="noreferrer"
                        title="Открыть лог worker-процесса"
                        onClick={(e) => e.stopPropagation()}
                      >
                        Лог
                      </a>
                      <button
                        type="button"
                        className="ghost danger-text small"
                        disabled={busy}
                        title="Удалить запуск из истории"
                        aria-label="Удалить запуск из истории"
                        onClick={(e) => {
                          e.stopPropagation();
                          onDelete(h.id);
                        }}
                      >
                        Удалить
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {history.some((h) => h.error) && (
        <div className="history-errors">
          {history.filter((h) => h.error).slice(0, 5).map((h) => (
            <div key={h.id} className="error-item">
              {formatTime(h.created_at)}: {h.error}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

type PredictionHistoryEntry = {
  time: string;
  request: string;
  response: string;
  summary: string;
};

const PREDICTION_HISTORY_LIMIT = 5;
const PREDICTION_HISTORY = new Map<string, PredictionHistoryEntry[]>();

function ModelsModal({
  models,
  onClose,
  onRefresh,
}: {
  models: SavedModel[];
  onClose: () => void;
  onRefresh: () => Promise<void>;
}) {
  const [selectedId, setSelectedId] = useState<string>(models[0]?.id || "");
  const [bodyText, setBodyText] = useState("");
  const [result, setResult] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [copyStatus, setCopyStatus] = useState("");
  const [historyEntries, setHistoryEntries] = useState<PredictionHistoryEntry[]>([]);
  const [query, setQuery] = useState("");
  const [batchText, setBatchText] = useState("");
  const [batchName, setBatchName] = useState("");
  const [batchErr, setBatchErr] = useState("");
  const [batchBusy, setBatchBusy] = useState(false);

  const needle = query.trim().toLowerCase();
  const visible = needle
    ? models.filter((m) =>
        [m.name, m.id, m.model_type, m.task, m.description || "", ...(m.tags || [])]
          .join(" ")
          .toLowerCase()
          .includes(needle)
      )
    : models;
  const selected = visible.find((m) => m.id === selectedId) || visible[0] || null;

  useEffect(() => {
    if (models.length && !models.some((m) => m.id === selectedId)) {
      setSelectedId(models[0].id);
    }
  }, [models, selectedId]);

  useEffect(() => {
    if (!selected) {
      setBodyText("");
      return;
    }
    const record: Record<string, number> = {};
    for (const feature of selected.features || []) record[feature] = 0;
    setBodyText(JSON.stringify({ records: [record] }, null, 2));
    setResult("");
    setErr("");
    setCopyStatus("");
    setBatchText("");
    setBatchName("");
    setBatchErr("");
    setHistoryEntries([...(PREDICTION_HISTORY.get(selected.id) || [])]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected?.id]);

  async function patchModel(body: Record<string, unknown>) {
    if (!selected) return;
    setErr("");
    try {
      await api(`/api/models/${selected.id}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      });
      await onRefresh();
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  async function editDescription() {
    if (!selected) return;
    const next = window.prompt("Описание модели", selected.description || "");
    if (next === null) return;
    await patchModel({ description: next });
  }

  async function editTags() {
    if (!selected) return;
    const next = window.prompt("Теги через запятую", (selected.tags || []).join(", "));
    if (next === null) return;
    const tags = next
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);
    await patchModel({ tags });
  }

  async function renameSelected() {
    if (!selected) return;
    const next = window.prompt("Новое имя модели", selected.name);
    if (next === null) return;
    const name = next.trim();
    if (!name) {
      setErr("Имя модели не может быть пустым");
      return;
    }
    setErr("");
    try {
      await patchModel({ name });
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  async function duplicateSelected() {
    if (!selected) return;
    setErr("");
    try {
      const res = await api<{ model: { id: string; name: string } }>(
        `/api/models/${selected.id}/duplicate`,
        { method: "POST" }
      );
      await onRefresh();
      if (res?.model?.id) {
        setQuery("");
        setSelectedId(res.model.id);
      }
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  async function deleteSelected() {
    if (!selected) return;
    if (!window.confirm(`Удалить модель «${selected.name}»? Артефакт модели будет удалён без возможности восстановления.`)) return;
    setErr("");
    try {
      await api(`/api/models/${selected.id}`, { method: "DELETE" });
      await onRefresh();
      setResult("");
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  const endpoint = selected
    ? `${window.location.origin}/api/models/${selected.id}/predict`
    : "";
  const curl = selected
    ? `curl -X POST '${endpoint}' \\\n  -H 'Content-Type: application/json' \\\n  -d '${bodyText.replace(/\n/g, " ")}'`
    : "";
  const pythonCode = selected
    ? `import json
import requests

payload = json.loads(${JSON.stringify(bodyText)})
response = requests.post(${JSON.stringify(endpoint)}, json=payload, timeout=30)
response.raise_for_status()
print(response.json())`
    : "";
  const jsCode = selected
    ? `const res = await fetch(${JSON.stringify(endpoint)}, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(${bodyText.trim()}),
});
console.log(await res.json());`
    : "";

  async function testBatch(file: File) {
    if (!selected) return;
    setBatchBusy(true);
    setBatchErr("");
    setBatchText("");
    setBatchName(file.name);
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await fetch(endpoint + "/csv", { method: "POST", body: form, headers: csrfHeaders() });
      const text = await res.text();
      if (!res.ok) {
        let message = text || `HTTP ${res.status}`;
        try {
          const parsed = JSON.parse(text);
          message = typeof parsed?.detail === "string" ? parsed.detail : parsed?.detail?.message || message;
        } catch {
          // keep raw text
        }
        throw new Error(message);
      }
      setBatchText(text);
    } catch (e) {
      setBatchErr(errorMessage(e));
    } finally {
      setBatchBusy(false);
    }
  }

  function downloadBatch() {
    if (!batchText) return;
    const blob = new Blob([batchText], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = (batchName.replace(/\.[^.]+$/, "") || "predictions") + "_predictions.csv";
    a.click();
    URL.revokeObjectURL(url);
  }

  async function copyText(text: string, label: string) {
    try {
      if (!navigator.clipboard?.writeText) throw new Error("буфер обмена недоступен");
      await navigator.clipboard.writeText(text);
      setCopyStatus(label + " скопирован");
    } catch (e) {
      setCopyStatus("Не удалось скопировать: " + errorMessage(e));
    }
  }

  async function testApi() {
    if (!selected) return;
    setBusy(true);
    setErr("");
    setResult("");
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...csrfHeaders() },
        body: bodyText,
      });
      if (!res.ok) throw new Error(await readError(res));
      const data = await res.json();
      const text = JSON.stringify(data, null, 2);
      setResult(text);
      const predictions = Array.isArray(data?.predictions) ? data.predictions : [];
      const preview = predictions.slice(0, 3).map(String).join(", ");
      const summary = predictions.length
        ? `${predictions.length} предсказ.: ${preview}${predictions.length > 3 ? "…" : ""}`
        : "ответ получен";
      const entry: PredictionHistoryEntry = {
        time: new Date().toISOString(),
        request: bodyText,
        response: text,
        summary,
      };
      const next = [entry, ...(PREDICTION_HISTORY.get(selected.id) || [])].slice(
        0,
        PREDICTION_HISTORY_LIMIT
      );
      PREDICTION_HISTORY.set(selected.id, next);
      setHistoryEntries(next);
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal wide" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>Модели и API</h3>
            <p className="modal-subtitle">
              Сохранённые модели из истории запусков и готовый REST-эндпоинт для инференса.
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>
            <Icon name="close" size={16} />
          </button>
        </div>
        {!models.length ? (
          <div className="muted">
            Моделей пока нет. Запустите граф с блоком «Обучение модели», «Метамодель» или «Дообучение модели».
          </div>
        ) : (
          <div className="models-layout">
            <div className="models-list">
              <input
                className="models-search"
                type="search"
                placeholder="Поиск по имени, тегу, типу…"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <a
                className="ghost-link small"
                href="/api/models/export/json"
                download="mlstudio_models.json"
              >
                Экспорт метаданных JSON
              </a>
              {visible.length === 0 && <div className="muted small">Модели не найдены</div>}
              {visible.map((m) => (
                <button
                  key={m.id}
                  type="button"
                  className={`model-row${selected?.id === m.id ? " active" : ""}`}
                  onClick={() => setSelectedId(m.id)}
                >
                  <strong>{m.name}</strong>
                  <span className="muted small">{m.id}</span>
                  <span className="model-row-meta">
                    {m.task === "classification" ? "классификация" : "регрессия"} · {m.created_at?.slice(0, 16).replace("T", " ")}
                  </span>
                  {(m.tags || []).length > 0 && (
                    <span className="model-row-tags">
                      {(m.tags || []).map((t) => (
                        <span className="tag-chip" key={t}>{t}</span>
                      ))}
                    </span>
                  )}
                </button>
              ))}
            </div>
            {selected && (
              <div className="model-detail">
                <div className="model-detail-head">
                  <div>
                    <strong>{selected.name}</strong>
                    <div className="muted small">
                      {selected.id} · {selected.model_type} · {selected.task}
                    </div>
                  </div>
                  <div className="model-detail-actions">
                    <span className="meta-chip">
                      v{selected.version ?? 1}
                      {selected.parent_model_id ? ` · от ${selected.parent_model_id}` : ""} · → {selected.target}
                      {selected.team_name ? ` · команда ${selected.team_name}` : ""}
                    </span>
                    <a
                      className="ghost-link small"
                      href={`/api/models/${selected.id}/download`}
                      download
                      title="Скачать артефакт .joblib"
                    >
                      Скачать
                    </a>
                    <button type="button" className="ghost small" onClick={renameSelected}>
                      Переименовать
                    </button>
                    <button type="button" className="ghost small" onClick={editDescription}>
                      Описание
                    </button>
                    <button type="button" className="ghost small" onClick={editTags}>
                      Теги
                    </button>
                    <button type="button" className="ghost small" onClick={duplicateSelected}>
                      Дублировать
                    </button>
                    <button type="button" className="ghost danger-text small" onClick={deleteSelected}>
                      Удалить
                    </button>
                  </div>
                </div>
                {selected.description && (
                  <div className="model-description">{selected.description}</div>
                )}
                {(selected.tags || []).length > 0 && (
                  <div className="model-features">
                    <span className="muted small">Теги:</span>
                    {(selected.tags || []).map((t) => (
                      <span className="tag-chip" key={t}>{t}</span>
                    ))}
                  </div>
                )}
                <div className="model-features">
                  <span className="muted small">Признаки:</span>
                  {(selected.features || []).map((f) => (
                    <span className="feature-chip" key={f}>{f}</span>
                  ))}
                </div>
                {((selected.seed !== undefined && selected.seed !== null) ||
                  Object.keys(selected.hyperparams || {}).length > 0) && (
                  <div className="model-features">
                    <span className="muted small">Обучение:</span>
                    {selected.seed !== undefined && selected.seed !== null && (
                      <span className="feature-chip">seed: {String(selected.seed)}</span>
                    )}
                    {Object.entries(selected.hyperparams || {}).map(([key, value]) => (
                      <span className="feature-chip" key={key}>
                        {key}: {typeof value === "object" ? JSON.stringify(value) : String(value)}
                      </span>
                    ))}
                  </div>
                )}
                {Object.keys(selected.metrics || {}).length > 0 && (
                  <div className="model-importance">
                    <div className="muted small">Метрики оценки</div>
                    <div className="model-row-tags">
                      {Object.entries(selected.metrics || {}).map(([key, value]) => (
                        <span className="tag-chip" key={key}>
                          {key}: {value === null || value === undefined ? "—" : Number(value).toFixed(4)}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
                {Object.keys(selected.oof_metrics || {}).length > 0 && (
                  <div className="model-importance">
                    <div className="muted small">OOF-метрики ансамбля</div>
                    <div className="model-row-tags">
                      {Object.entries(selected.oof_metrics || {}).map(([key, value]) => (
                        <span className="tag-chip" key={key}>
                          {key}: {value === null || value === undefined ? "—" : Number(value).toFixed(4)}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
                {(selected.feature_importance || []).length > 0 && (
                  <div className="model-importance">
                    <div className="muted small">Важность признаков</div>
                    {(selected.feature_importance || []).map((item) => (
                      <div className="importance-row" key={item.feature}>
                        <span className="importance-name">{item.feature}</span>
                        <span className="importance-bar">
                          <span
                            className="importance-fill"
                            style={{ width: `${Math.max(2, Math.min(100, item.importance * 100))}%` }}
                          />
                        </span>
                        <span className="importance-value">{item.importance.toFixed(3)}</span>
                      </div>
                    ))}
                  </div>
                )}
                <div className="api-endpoint">
                  <code>POST {endpoint}</code>
                  <button
                    type="button"
                    className="ghost small"
                    onClick={() => copyText(endpoint, "Endpoint")}
                  >
                    Копировать URL
                  </button>
                </div>
                <div className="muted small">
                  Тело запроса: один объект-признак, список объектов или{' '}
                  <code>{'{"records": [...]}'}</code>. Ответ содержит <code>predictions</code>
                  {selected.task === "classification" ? ', probabilities и classes' : ''}.
                </div>
                <div className="api-endpoint">
                  <code>POST {endpoint}/csv</code>
                  <button
                    type="button"
                    className="ghost small"
                    onClick={() => copyText(endpoint + "/csv", "CSV endpoint")}
                  >
                    Копировать CSV URL
                  </button>
                </div>
                <div className="muted small">
                  Пакетный CSV или JSONL: отправьте файл в поле <code>file</code> (multipart) или
                  текстом с <code>Content-Type: text/csv</code> / <code>application/x-ndjson</code>.
                  В ответе — исходные колонки, <code>prediction</code>
                  {selected.task === "classification" ? ' и <code>proba_&lt;класс&gt;</code>' : ''}.
                </div>
                <label className="field">
                  <span className="field-label">Тело запроса (JSON)</span>
                  <textarea
                    className="mono"
                    rows={5}
                    value={bodyText}
                    onChange={(e) => setBodyText(e.target.value)}
                  />
                </label>
                <div className="modal-actions model-actions-row">
                  {copyStatus && <span className="muted small">{copyStatus}</span>}
                  <button type="button" className="small" onClick={() => copyText(curl, "curl")}>
                    Копировать curl
                  </button>
                  <button type="button" className="primary small" onClick={testApi} disabled={busy}>
                    {busy ? "Проверка…" : "Проверить API"}
                  </button>
                </div>
                {err && <div className="box error">{err}</div>}
                {result && <pre className="code-block model-api-result">{result}</pre>}
                {historyEntries.length > 0 && (
                  <div className="prediction-history">
                    <div className="section-title">Последние предсказания (в памяти)</div>
                    {historyEntries.map((h, idx) => (
                      <button
                        type="button"
                        key={`${h.time}-${idx}`}
                        className="prediction-history-row"
                        title="Показать этот запрос и ответ"
                        onClick={() => {
                          setBodyText(h.request);
                          setResult(h.response);
                        }}
                      >
                        <span className="muted small">{formatTime(h.time)}</span>
                        <span>{h.summary}</span>
                      </button>
                    ))}
                  </div>
                )}
                <div className="model-batch">
                  <div className="section-title">Пакетный инференс файлом</div>
                  <div className="muted small">
                    Загрузите CSV или JSONL (до 5 МБ и 10000 строк) — ответ можно скачать как CSV.
                  </div>
                  <div className="modal-actions">
                    <label className="ghost-link small model-upload">
                      {batchBusy ? "Обработка…" : "Выбрать CSV / JSONL"}
                      <input
                        type="file"
                        accept=".csv,.jsonl,.ndjson,text/csv,application/x-ndjson"
                        disabled={batchBusy}
                        onChange={(e) => {
                          const file = e.target.files?.[0];
                          e.target.value = "";
                          if (file) void testBatch(file);
                        }}
                      />
                    </label>
                    {batchText && (
                      <button type="button" className="ghost small" onClick={downloadBatch}>
                        Скачать CSV
                      </button>
                    )}
                  </div>
                  {batchErr && <div className="box error">{batchErr}</div>}
                  {batchText && <pre className="code-block model-api-result">{batchText}</pre>}
                </div>
                <details className="model-curl">
                  <summary>Пример curl</summary>
                  <div className="code-example">
                    <button type="button" className="ghost small" onClick={() => copyText(curl, "curl")}>
                      Копировать
                    </button>
                    <pre className="code-block">{curl}</pre>
                  </div>
                </details>
                <details className="model-curl">
                  <summary>Пример Python (requests)</summary>
                  <div className="code-example">
                    <button type="button" className="ghost small" onClick={() => copyText(pythonCode, "Python-пример")}>
                      Копировать
                    </button>
                    <pre className="code-block">{pythonCode}</pre>
                  </div>
                </details>
                <details className="model-curl">
                  <summary>Пример JavaScript (fetch)</summary>
                  <div className="code-example">
                    <button type="button" className="ghost small" onClick={() => copyText(jsCode, "JS-пример")}>
                      Копировать
                    </button>
                    <pre className="code-block">{jsCode}</pre>
                  </div>
                </details>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function ConnectionsModal({
  connections,
  dbKinds,
  onClose,
  onRefresh,
}: {
  connections: DbConnection[];
  dbKinds: DbKind[];
  onClose: () => void;
  onRefresh: () => Promise<void>;
}) {
  const kinds: DbKind[] = dbKinds.length
    ? dbKinds
    : [
        { kind: "sqlite", label: "SQLite", file: true, default_port: null, aliases: [] },
        { kind: "postgres", label: "PostgreSQL", file: false, default_port: 5432, aliases: [] },
        { kind: "mysql", label: "MySQL", file: false, default_port: 3306, aliases: [] },
      ];
  const [name, setName] = useState("");
  const [kind, setKind] = useState("sqlite");
  const [database, setDatabase] = useState("");
  const [host, setHost] = useState("");
  const [port, setPort] = useState("");
  const [username, setUsername] = useState("");
  const [passwordEnv, setPasswordEnv] = useState("");
  const [options, setOptions] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [editingId, setEditingId] = useState("");
  const [teams, setTeams] = useState<TeamInfo[]>([]);
  const [teamId, setTeamId] = useState("");
  const [testResults, setTestResults] = useState<Record<string, { ok: boolean; message: string }>>({});
  const kindInfo = kinds.find((k) => k.kind === kind);
  const isFile = !!kindInfo?.file;
  const editableTeams = teams.filter((t) => t.my_role === "owner" || t.my_role === "editor");

  useEffect(() => {
    let alive = true;
    api<TeamInfo[]>("/api/teams")
      .then((list) => {
        if (!alive) return;
        setTeams(list);
        const preferred = list.find((t) => t.my_role === "owner" || t.my_role === "editor") || list[0];
        setTeamId((prev) => (prev && list.some((t) => t.id === prev) ? prev : preferred?.id || "default"));
      })
      .catch(() => {
        if (alive) setTeams([]);
      });
    return () => {
      alive = false;
    };
  }, []);

  function resetForm() {
    setEditingId("");
    setName("");
    setDatabase("");
    setHost("");
    setPort("");
    setUsername("");
    setPasswordEnv("");
    setOptions("");
    const preferred = teams.find((t) => t.my_role === "owner" || t.my_role === "editor") || teams[0];
    if (preferred) setTeamId(preferred.id);
  }

  function startEdit(c: DbConnection) {
    setErr("");
    setEditingId(c.id);
    setName(c.name || "");
    setKind(c.kind || "sqlite");
    setDatabase(c.database || "");
    setHost(c.host || "");
    setPort(c.port === null || c.port === undefined ? "" : String(c.port));
    setUsername(c.username || "");
    setPasswordEnv(c.password_env || "");
    setOptions(c.options || "");
    setTeamId(c.team_id || "default");
  }

  async function add() {
    setErr("");
    setBusy(true);
    try {
      const payload = {
        name,
        kind,
        database,
        host: isFile ? null : host || null,
        port: isFile || !port ? null : Number(port),
        username: isFile ? null : username || null,
        password_env: isFile ? null : passwordEnv || null,
        options: isFile ? null : options.trim() || null,
        team_id: teamId || null,
      };
      await api(editingId ? `/api/connections/${editingId}` : "/api/connections", {
        method: editingId ? "PUT" : "POST",
        body: JSON.stringify(payload),
      });
      await onRefresh();
      resetForm();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function testConnection(id: string) {
    try {
      const res = await api<{ ok: boolean; message: string }>(`/api/connections/${id}/test`, {
        method: "POST",
      });
      setTestResults((prev) => ({ ...prev, [id]: res }));
    } catch (e) {
      setTestResults((prev) => ({ ...prev, [id]: { ok: false, message: errorMessage(e) } }));
    }
  }

  async function remove(id: string, label: string) {
    if (!window.confirm(`Удалить подключение «${label}»?`)) return;
    try {
      await api(`/api/connections/${id}`, { method: "DELETE" });
      await onRefresh();
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>Подключения к базам данных</h3>
            <p className="modal-subtitle">
              SQLite, DuckDB, PostgreSQL/Redshift, MySQL/MariaDB, SQL Server, Oracle, ClickHouse и Snowflake. Пароль читается из переменной окружения.
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>
            <Icon name="close" size={16} />
          </button>
        </div>
        <div className="connections-list">
          {connections.map((c) => (
            <div className="connection-row" key={c.id}>
              <div>
                <strong>{c.name}</strong>
                <div className="muted small">
                  {c.kind} · {c.database}
                  {c.host ? ` · ${c.host}${c.port ? ":" + c.port : ""}` : ""}
                  {c.password_env ? ` · пароль из $${c.password_env}` : ""}
                  {c.options ? ` · параметры: ${c.options}` : ""}
                  {c.team_name ? ` · команда ${c.team_name}` : ""}
                  {c.my_role === "viewer" ? " · только чтение" : ""}
                </div>
                {testResults[c.id] && (
                  <div className={`connection-test ${testResults[c.id].ok ? "ok" : "err"}`}>
                    {testResults[c.id].message}
                  </div>
                )}
              </div>
              <div className="connection-actions">
                {(c.kind === "sqlite" || c.kind === "duckdb") && (
                  <button className="ghost small" onClick={() => testConnection(c.id)}>
                    Проверить
                  </button>
                )}
                <button className="ghost small" onClick={() => startEdit(c)}>
                  Изменить
                </button>
                <button className="ghost danger-text small" onClick={() => remove(c.id, c.name)}>
                  Удалить
                </button>
              </div>
            </div>
          ))}
        </div>
        <div className="section-title">{editingId ? "Изменение подключения" : "Новое подключение"}</div>
        {err && <div className="box error">{err}</div>}
        <div className="form-grid">
          <label className="field">
            <span className="field-label">Название</span>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Prod PostgreSQL" />
          </label>
          <label className="field">
            <span className="field-label">Тип</span>
            <select value={kind} onChange={(e) => { setKind(e.target.value); setPort(""); }}>
              {kinds.map((k) => (
                <option value={k.kind} key={k.kind}>{k.label}</option>
              ))}
            </select>
          </label>
          <label className="field span-2">
            <span className="field-label">Команда</span>
            <select value={teamId} onChange={(e) => setTeamId(e.target.value)}>
              {teams.map((t) => (
                <option key={t.id} value={t.id} disabled={t.my_role !== "owner" && t.my_role !== "editor"}>
                  {t.name}
                  {t.my_role === "viewer" ? " (только чтение)" : ""}
                </option>
              ))}
              {!teams.length && <option value={teamId || "default"}>{teamId || "default"}</option>}
            </select>
          </label>
          <label className="field span-2">
            <span className="field-label">{isFile ? `Путь к файлу ${kindInfo?.label || kind}` : "База данных / service name"}</span>
            <input value={database} onChange={(e) => setDatabase(e.target.value)} placeholder={kind === "sqlite" ? "/path/to/db.sqlite" : kind === "duckdb" ? "/path/to/db.duckdb" : "database_name"} />
          </label>
          {!isFile && (
            <>
              <label className="field">
                <span className="field-label">Host</span>
                <input value={host} onChange={(e) => setHost(e.target.value)} placeholder="localhost" />
              </label>
              <label className="field">
                <span className="field-label">Port</span>
                <input type="number" value={port} onChange={(e) => setPort(e.target.value)} placeholder={kindInfo?.default_port ? String(kindInfo.default_port) : ""} />
              </label>
              <label className="field">
                <span className="field-label">Пользователь</span>
                <input value={username} onChange={(e) => setUsername(e.target.value)} />
              </label>
              <label className="field">
                <span className="field-label">Переменная окружения с паролем</span>
                <input value={passwordEnv} onChange={(e) => setPasswordEnv(e.target.value)} placeholder="MLSTUDIO_DB_PASSWORD" />
              </label>
              <label className="field span-2">
                <span className="field-label">Доп. параметры подключения (JSON, необязательно)</span>
                <input
                  value={options}
                  onChange={(e) => setOptions(e.target.value)}
                  placeholder={kind === "snowflake" ? '{"warehouse": "WH", "role": "ANALYST"}' : kind === "oracle" ? '{"service_name": "ORCLPDB1"}' : '{"sslmode": "require"}'}
                />
              </label>
            </>
          )}
        </div>
        <div className="modal-actions" style={{ marginTop: 12 }}>
          {editingId && (
            <button className="ghost" onClick={resetForm} disabled={busy}>
              Отмена
            </button>
          )}
          <button className="primary" onClick={add} disabled={busy || (!!teams.length && !editableTeams.some((t) => t.id === teamId))}>
            {editingId ? "Сохранить изменения" : "Добавить подключение"}
          </button>
        </div>
      </div>
    </div>
  );
}
