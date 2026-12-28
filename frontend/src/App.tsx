import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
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
  Validation,
} from "./api";

const DeleteBlockContext = createContext<(nodeId: string) => void>(() => {});

function BlockNode({ id, data, selected }: any) {
  const def: BlockDef | undefined = data.def;
  const status = data.status || "";
  const onDelete = useContext(DeleteBlockContext);
  if (!def) {
    return <div className="block-node">Неизвестный блок: {data.blockType}</div>;
  }
  return (
    <div className={`block-node ${selected ? "selected" : ""} status-${status}`}>
      <div className="block-head">
        <span className="block-cat">{def.category}</span>
        <div className="block-head-right">
          {status && <span className={`node-status ${status}`}>{statusLabel(status)}</span>}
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
            ×
          </button>
        </div>
      </div>
      <div className="block-title">{def.label}</div>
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
    data: { blockType: n.type, def, params },
  };
}

function columnsLabel(count: number): string {
  const mod10 = count % 10;
  const mod100 = count % 100;
  const word = mod10 === 1 && mod100 !== 11 ? "колонка" : mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14) ? "колонки" : "колонок";
  return `${count} ${word}`;
}

function toFlowEdge(e: GraphEdge) {
  const cols = e.columns && e.columns.length ? e.columns : null;
  return {
    id: e.id,
    source: e.source,
    target: e.target,
    sourceHandle: e.sourceHandle,
    targetHandle: e.targetHandle,
    data: { columns: cols },
    label: cols ? columnsLabel(cols.length) : undefined,
    markerEnd: { type: MarkerType.ArrowClosed, color: "#7f8fb5" },
  };
}

function toApiGraph(nodes: any[], edges: any[]): Graph {
  return {
    nodes: nodes.map((n) => ({
      id: n.id,
      type: n.data.blockType,
      params: n.data.params || {},
      position: { x: n.position.x, y: n.position.y },
    })),
    edges: edges.map((e) => ({
      id: e.id,
      source: e.source,
      sourceHandle: e.sourceHandle || "out",
      target: e.target,
      targetHandle: e.targetHandle || "in",
      columns: e.data?.columns && e.data.columns.length ? e.data.columns : null,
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
      const rn = run?.nodes?.[n.id];
      const runError = rn?.status === "failed" ? rn.error || "Ошибка запуска" : undefined;
      const validationError = errorsByNode[n.id]?.join("; ");
      return {
        ...n,
        data: {
          ...n.data,
          error: runError || validationError || undefined,
          validationError,
          status: rn?.status,
          stale: rn?.stale,
          schema: validation?.schemas?.[n.id],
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
  return edgesArg.map((e) => ({
    ...e,
    data: { ...e.data, error: errorsByEdge[e.id]?.join("; ") },
    style: errorsByEdge[e.id] ? { stroke: "#ef6b6b", strokeWidth: 2 } : undefined,
    labelStyle: errorsByEdge[e.id] ? { fill: "#ef9a9a" } : { fill: "#aab6d3" },
  }));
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

export default function App() {
  const [blocks, setBlocks] = useState<BlockDef[]>([]);
  const [connections, setConnections] = useState<DbConnection[]>([]);
  const [models, setModels] = useState<SavedModel[]>([]);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState<string | null>(() => {
    const m = window.location.hash.match(/^#project\/(.+)$/);
    return m ? decodeURIComponent(m[1]) : null;
  });
  const [loading, setLoading] = useState(true);
  const [fatal, setFatal] = useState("");

  const loadProjects = useCallback(async () => {
    try {
      setProjects(await api<ProjectSummary[]>("/api/projects"));
    } catch (e) {
      setFatal(errorMessage(e));
    }
  }, []);

  const refreshBase = useCallback(async () => {
    try {
      const [b, c, m] = await Promise.all([
        api<BlockDef[]>("/api/blocks"),
        api<DbConnection[]>("/api/connections"),
        api<SavedModel[]>("/api/models"),
      ]);
      setBlocks(b);
      setConnections(c);
      setModels(m);
    } catch (e) {
      setFatal(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    (async () => {
      await Promise.all([refreshBase(), loadProjects()]);
      setLoading(false);
    })();
  }, [refreshBase, loadProjects]);

  useEffect(() => {
    const onHash = () => {
      const m = window.location.hash.match(/^#project\/(.+)$/);
      setProjectId(m ? decodeURIComponent(m[1]) : null);
      if (!m) loadProjects();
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
    loadProjects();
  };

  if (fatal && !blocks.length) {
    return <div className="center-screen error-screen">Ошибка подключения к API: {fatal}</div>;
  }
  if (loading) {
    return <div className="center-screen">Загрузка ML Studio…</div>;
  }
  if (projectId && blocks.length) {
    return (
      <ProjectEditor
        projectId={projectId}
        blocks={blocks}
        connections={connections}
        models={models}
        onBack={goHome}
        onRefreshData={refreshBase}
      />
    );
  }
  return (
    <ProjectsPage
      projects={projects}
      onOpen={openProject}
      onReload={loadProjects}
      error={fatal}
    />
  );
}

function ProjectsPage({
  projects,
  onOpen,
  onReload,
  error,
}: {
  projects: ProjectSummary[];
  onOpen: (id: string) => void;
  onReload: () => Promise<void>;
  error: string;
}) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [importing, setImporting] = useState(false);
  const [err, setErr] = useState(error);
  const fileRef = useRef<HTMLInputElement>(null);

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
      const res = await api<{ project: Project; validation: Validation; connections_added: number }>(
        "/api/projects/import",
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
        body: JSON.stringify({ name: title }),
      });
      await onReload();
      onOpen(res.project.id);
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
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
      <header className="projects-header">
        <div>
          <h1>ML Studio</h1>
          <p className="muted">Визуальные ML-пайплайны из SQL в Python. Локально, без облака.</p>
        </div>
        <div className="new-project">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Название проекта"
            onKeyDown={(e) => {
              if (e.key === "Enter") createProject();
            }}
          />
          <button className="primary" onClick={createProject} disabled={busy || importing}>
            Создать проект
          </button>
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
          <button type="button" onClick={() => fileRef.current?.click()} disabled={busy || importing}>
            {importing ? "Импорт…" : "Импорт JSON"}
          </button>
        </div>
      </header>
      {(err || error) && <div className="banner error">{err || error}</div>}
      {projects.length === 0 && (
        <div className="empty-projects">
          <h3>Проектов пока нет</h3>
          <p className="muted">Создайте проект и добавьте первый SQL-источник.</p>
        </div>
      )}
      <div className="project-grid">
        {projects.map((p) => (
          <div className="project-card" key={p.id}>
            <div className="project-card-head">
              <h3>{p.name}</h3>
              <span className="pill">{p.node_count} блоков</span>
            </div>
            <p className="muted">
              {p.edge_count} связей · изменён {formatTime(p.updated_at)}
            </p>
            <div className="project-card-actions">
              <button className="primary" onClick={() => onOpen(p.id)}>
                Открыть
              </button>
              <button className="ghost danger-text" onClick={() => removeProject(p.id, p.name)}>
                Удалить
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function ProjectEditor({
  projectId,
  blocks,
  connections,
  models,
  onBack,
  onRefreshData,
}: {
  projectId: string;
  blocks: BlockDef[];
  connections: DbConnection[];
  models: SavedModel[];
  onBack: () => void;
  onRefreshData: () => Promise<void>;
}) {
  const defs = useMemo(() => Object.fromEntries(blocks.map((b) => [b.type, b])), [blocks]);
  const [project, setProject] = useState<Project | null>(null);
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

  const selectedNode = nodes.find((n) => n.id === selectedNodeId) || null;
  const selectedEdge = edges.find((e) => e.id === selectedEdgeId) || null;

  const loadHistory = useCallback(async () => {
    try {
      const h = await api<RunSummary[]>(`/api/projects/${projectId}/runs`);
      setHistory(h);
      return h;
    } catch {
      return [];
    }
  }, [projectId]);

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
        setValidation(res.validation);
        const flowNodes = res.project.graph.nodes.map((n) => toFlowNode(n, defs));
        const flowEdges = res.project.graph.edges.map(toFlowEdge);
        const dec = decorateNodes(flowNodes, res.validation, null);
        setNodes(dec.nodes);
        setEdges(decorateEdges(flowEdges, res.validation));
        setSelectedNodeId(null);
        setSelectedEdgeId(null);
        setDirty(false);
        setRun(null);
        setActiveRunId(null);
        const runs = await loadHistory();
        if (!cancelled) {
          const latest = runs.find((r) => r.status === "success");
          if (latest) {
            try {
              const full = await api<Run>(`/api/runs/${latest.id}`);
              if (!cancelled) {
                setActiveRunId(full.id);
                setRun(full);
                const dec2 = decorateNodes(flowNodes, res.validation, full);
                setNodes(dec2.nodes);
                setEdges(decorateEdges(flowEdges, res.validation));
              }
            } catch {
              // ignore old run load errors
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
      try {
        const graph = toApiGraph(nodesArg, edgesArg);
        const res = await api<{ project: Project; validation: Validation }>(`/api/projects/${projectId}/graph`, {
          method: "PUT",
          body: JSON.stringify(graph),
        });
        setProject(res.project);
        setValidation(res.validation);
        const dec = decorateNodes(nodesArg, res.validation, run);
        setNodes(dec.nodes);
        setEdges(decorateEdges(edgesArg, res.validation));
        setDirty(false);
        setError("");
        if (!quiet) setNotice(res.validation.ok ? "Сохранено" : "Сохранено, но есть ошибки проверки");
        return res.validation;
      } catch (e) {
        setError(errorMessage(e));
        return null;
      }
    },
    [projectId, run, setEdges, setNodes]
  );

  const saveGraph = useCallback(async (quiet = true) => {
    return saveWith(nodes, edges, quiet);
  }, [saveWith, nodes, edges]);

  const handleRunUpdate = useCallback(
    (r: Run) => {
      setRun(r);
      setNodes((ns: any[]) =>
        ns.map((n) => {
          const rn = r.nodes?.[n.id];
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
          if (r.status === "success") onRefreshData();
          if (r.status === "failed") setError(`Запуск не удался: ${r.error || "ошибка"}`);
        }
      } catch (e) {
        if (!stopped) {
          setRunning(false);
          setError(errorMessage(e));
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
  }, [projectId, selectedNodeId, activeRunId, run?.status, run?.finished_at, run?.id]);

  const startRun = useCallback(
    async (targetNodeId?: string, refreshCheckpoints?: string[]) => {
      if (running || startingRef.current) return;
      startingRef.current = true;
      setError("");
      setNotice("");
      try {
        const saved = await saveWith(nodes, edges, true);
        if (!saved) return;
        if (!saved.ok) {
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
    [running, saveWith, nodes, edges, projectId, refreshSources, setNodes]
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
    const id = `${def.type}_${Math.random().toString(36).slice(2, 7)}`;
    const params: Record<string, any> = {};
    for (const f of def.fields) params[f.key] = f.default;
    const idx = nodes.length;
    const position = { x: 80 + (idx % 4) * 260, y: 80 + Math.floor(idx / 4) * 170 };
    const newNode = { id, type: "block", position, data: { blockType: def.type, def, params } };
    const next = [...nodes, newNode];
    setNodes(next);
    setSelectedNodeId(id);
    setSelectedEdgeId(null);
    setDirty(true);
    saveWith(next, edges, true);
  };

  const onConnect = (conn: Connection) => {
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
    return !!sp && !!tp && sp.type === tp.type;
  };

  const onDelete = ({ nodes: deletedNodes = [], edges: deletedEdges = [] }: any) => {
    const nodeIds = new Set(deletedNodes.map((n: any) => n.id));
    const edgeIds = new Set(deletedEdges.map((e: any) => e.id));
    const nextNodes = nodes.filter((n: any) => !nodeIds.has(n.id));
    const nextEdges = edges.filter(
      (e: any) => !edgeIds.has(e.id) && !nodeIds.has(e.source) && !nodeIds.has(e.target)
    );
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
    if (!selectedNodeId) return;
    setNodes((ns: any[]) =>
      ns.map((n) =>
        n.id === selectedNodeId
          ? { ...n, data: { ...n.data, params: { ...n.data.params, [key]: value } } }
          : n
      )
    );
    setDirty(true);
  };

  const updateEdgeColumns = (edge: any, nextColumns: string[] | null) => {
    const cols = nextColumns && nextColumns.length ? nextColumns : null;
    const nextEdges = edges.map((e) =>
      e.id === edge.id
        ? {
            ...e,
            data: { ...e.data, columns: cols },
            label: cols ? columnsLabel(cols.length) : undefined,
          }
        : e
    );
    setEdges(nextEdges);
    setDirty(true);
    saveWith(nodes, nextEdges, true);
  };

  const openExport = async () => {
    setExportOpen(true);
    setExportCode("Загрузка…");
    setExportCopyStatus("");
    setExportFailed(false);
    const saved = await saveWith(nodes, edges, true);
    if (!saved || !saved.ok) {
      const details = saved
        ? saved.errors.map((e) => e.message).join("\n# ")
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
      const saved = await saveWith(nodes, edges, true);
      if (!saved) return;
      if (!saved.ok) {
        setError("Экспорт JSON невозможен: " + saved.errors.map((e) => e.message).join("; "));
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
        <button
          className="ghost"
          onClick={() => {
            if (dirty && !window.confirm("Есть несохранённые изменения. Выйти без сохранения?")) return;
            onBack();
          }}
        >
          ← Проекты
        </button>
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
                disabled={!project}
              >
                ✎
              </button>
            </>
          )}
          {dirty && <span className="dirty-badge">не сохранено</span>}
        </div>
        <div className="top-actions">
          <label className="check-label" title="Заново выполнить SQL-источники и зависящие от них узлы">
            <input
              type="checkbox"
              checked={refreshSources}
              onChange={(e) => setRefreshSources(e.target.checked)}
            />
            Перечитать источники
          </label>
          <button onClick={() => saveGraph(false)} disabled={running}>
            Сохранить{dirty ? " *" : ""}
          </button>
          <button className="primary" onClick={() => startRun()} disabled={running}>
            {running ? "Выполняется…" : "Запустить"}
          </button>
          {running && (
            <button className="danger" onClick={cancelRun}>
              Стоп
            </button>
          )}
          <button
            onClick={() => {
              setHistoryOpen(true);
              loadHistory();
            }}
          >
            История
          </button>
          <button onClick={openExport}>Экспорт Python</button>
          <button onClick={exportJson} disabled={exportJsonBusy}>
            {exportJsonBusy ? "Экспорт…" : "Экспорт JSON"}
          </button>
          <button onClick={() => setConnectionsOpen(true)}>Подключения</button>
        </div>
      </header>

      {(error || notice) && (
        <div className={`banner ${error ? "error" : "info"}`}>
          <span>{error || notice}</span>
          <button className="banner-close" onClick={() => { setError(""); setNotice(""); }}>
            ×
          </button>
        </div>
      )}

      <div className="workspace">
        <aside className="palette">
          <div className="palette-title">Библиотека блоков</div>
          <div className="palette-subtitle">Нажмите на блок, чтобы добавить его на холст</div>
          <div className="palette-search">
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
            return (
              <section className={`palette-group ${collapsed ? "collapsed" : ""}`} key={category}>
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
                  <span className="palette-caret">{collapsed ? "▸" : "▾"}</span>
                  <span className="palette-cat-label">{category}</span>
                  <span className="palette-count">{list.length}</span>
                </button>
                {!collapsed && (
                  <div className="palette-list">
                    {list.map((b) => (
                      <button className="palette-item" key={b.type} title={b.description} onClick={() => addBlock(b)}>
                        <span>{b.label}</span>
                        <span className="palette-plus">+</span>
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
            <DeleteBlockContext.Provider value={deleteNodeById}>
              <ReactFlow
                nodes={nodes}
                edges={edges}
                onNodesChange={onNodesChange}
                onEdgesChange={onEdgesChange}
                onConnect={onConnect}
                onNodeClick={(_e, node) => {
                  setSelectedNodeId(node.id);
                  setSelectedEdgeId(null);
                }}
                onEdgeClick={(_e, edge) => {
                  setSelectedEdgeId(edge.id);
                  setSelectedNodeId(null);
                }}
                onPaneClick={() => {
                  setSelectedNodeId(null);
                  setSelectedEdgeId(null);
                }}
                onDelete={onDelete}
                onNodeDragStop={() => setDirty(true)}
                isValidConnection={isValidConnection}
                nodeTypes={nodeTypes}
                fitView
                fitViewOptions={{ padding: 0.2 }}
                minZoom={0.2}
                maxZoom={1.8}
                deleteKeyCode={["Backspace", "Delete"]}
                proOptions={{ hideAttribution: true }}
              >
                <Background variant={BackgroundVariant.Dots} gap={18} size={1} color="#27324f" />
                <Controls />
                <MiniMap pannable zoomable nodeColor="#3b4a72" maskColor="rgba(9,13,24,0.65)" />
              </ReactFlow>
            </DeleteBlockContext.Provider>
          </div>
          <ResultPanel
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
              connections={connections}
              models={models}
              onParam={updateParam}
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
              onColumns={(cols) => updateEdgeColumns(selectedEdge, cols)}
              onDelete={() => onDelete({ nodes: [], edges: [selectedEdge] })}
            />
          ) : (
            <div className="inspector-empty">
              <h3>Инспектор</h3>
              <p className="muted">Выберите блок или связь на холсте, чтобы настроить параметры.</p>
              <p className="muted">
                Соединяйте блоки за порты. После сохранения на связи таблицы появится выбор колонок.
              </p>
              <p className="muted">
                Удалить блок можно крестиком в его заголовке, кнопкой в инспекторе или клавишей Delete.
              </p>
            </div>
          )}

          <div className="validation-box">
            <div className="section-title">Проверка графа</div>
            {validation?.ok && <div className="ok-text">Граф валиден</div>}
            {validation && !validation.ok && (
              <div className="error-list">
                {validation.errors.map((e, i) => (
                  <div
                    className="error-item"
                    key={i}
                  >
                    {e.message}
                    {e.node_id && <span className="muted"> · {e.node_id}</span>}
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
              <h3>История запусков и метрики</h3>
              <button className="ghost" onClick={closeModal}>×</button>
            </div>
            <HistoryTable
              history={history}
              activeRunId={activeRunId}
              busy={running}
              onReload={loadHistory}
              onSelect={async (id) => {
                if (running) return;
                try {
                  const r = await api<Run>(`/api/runs/${id}`);
                  setActiveRunId(id);
                  handleRunUpdate(r);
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
              <h3>Экспорт Python</h3>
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
                <button className="ghost" onClick={closeModal}>×</button>
              </div>
            </div>
            <pre className="code-block">{exportCode}</pre>
          </div>
        </div>
      )}

      {connectionsOpen && (
        <ConnectionsModal
          connections={connections}
          onClose={closeModal}
          onRefresh={async () => {
            await onRefreshData();
          }}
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
  onRunToNode: () => void;
  onRefreshCheckpoint: () => void;
  onDelete: () => void;
  running: boolean;
}) {
  const schemaByPort = validation?.schemas?.[node.id] || {};
  return (
    <div className="inspector-content">
      <div className="inspector-head">
        <div>
          <h3>{def.label}</h3>
          <p className="muted small">{def.description}</p>
        </div>
        <button
          type="button"
          className="danger small inspector-delete"
          title="Удалить выбранный блок (Delete)"
          onClick={onDelete}
          disabled={running}
        >
          Удалить блок
        </button>
      </div>
      <div className="node-id muted small">{node.id}</div>
      {node.data.error && <div className="box error">{node.data.error}</div>}
      {node.data.stale && (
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
  onDelete,
}: {
  edge: any;
  nodes: any[];
  validation: Validation | null;
  onColumns: (cols: string[] | null) => void;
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
      {edge.data?.error && <div className="box error">{edge.data.error}</div>}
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
  preview,
  previewLoading,
  previewError,
  selectedNode,
  selectedDef,
  run,
  onOpenHistory,
}: {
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
          Результат{selectedDef ? `: ${selectedDef.label}` : ""}
          {preview?.run_id && <span className="muted small"> · запуск {preview.run_id}</span>}
          {preview?.stale && <span className="badge warn">checkpoint устарел</span>}
          {nodeRun?.status && <span className={`node-status ${nodeRun.status}`}>{statusLabel(nodeRun.status)}</span>}
        </div>
        <button className="ghost small" onClick={onOpenHistory}>История</button>
      </div>
      {!selectedNode && <div className="muted result-empty">Выберите блок, чтобы увидеть его схему, метрики и первые строки результата.</div>}
      {selectedNode && previewLoading && <div className="result-empty muted">Загрузка результата…</div>}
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
              <div className="muted small preview-meta">
                {preview.total_rows} строк · показаны первые {preview.rows?.length || 0} · порт {preview.port}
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
                          <td key={j}>{v === null || v === undefined ? "NULL" : String(v)}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          {preview.kind === "model" && (
            <div className="model-preview">
              <div className="muted small">Обученная модель</div>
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
}: {
  history: RunSummary[];
  activeRunId: string | null;
  busy: boolean;
  onReload: () => Promise<any>;
  onSelect: (id: string) => void;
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

function ConnectionsModal({
  connections,
  onClose,
  onRefresh,
}: {
  connections: DbConnection[];
  onClose: () => void;
  onRefresh: () => Promise<void>;
}) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState("sqlite");
  const [database, setDatabase] = useState("");
  const [host, setHost] = useState("");
  const [port, setPort] = useState("");
  const [username, setUsername] = useState("");
  const [passwordEnv, setPasswordEnv] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function add() {
    setErr("");
    setBusy(true);
    try {
      const payload = {
        name,
        kind,
        database,
        host: kind === "sqlite" ? null : host || null,
        port: kind === "sqlite" || !port ? null : Number(port),
        username: kind === "sqlite" ? null : username || null,
        password_env: kind === "sqlite" ? null : passwordEnv || null,
      };
      await api("/api/connections", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      await onRefresh();
      setName("");
      setDatabase("");
      setHost("");
      setPort("");
      setUsername("");
      setPasswordEnv("");
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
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
          <h3>Подключения к базам данных</h3>
          <button className="ghost" onClick={onClose}>×</button>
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
                </div>
              </div>
              <button className="ghost danger-text small" onClick={() => remove(c.id, c.name)}>
                Удалить
              </button>
            </div>
          ))}
        </div>
        <div className="section-title">Новое подключение</div>
        {err && <div className="box error">{err}</div>}
        <div className="form-grid">
          <label className="field">
            <span className="field-label">Название</span>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Prod PostgreSQL" />
          </label>
          <label className="field">
            <span className="field-label">Тип</span>
            <select value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="sqlite">SQLite</option>
              <option value="postgres">PostgreSQL</option>
              <option value="mysql">MySQL</option>
            </select>
          </label>
          <label className="field span-2">
            <span className="field-label">{kind === "sqlite" ? "Путь к файлу SQLite" : "База данных"}</span>
            <input value={database} onChange={(e) => setDatabase(e.target.value)} placeholder={kind === "sqlite" ? "/path/to/db.sqlite" : "database_name"} />
          </label>
          {kind !== "sqlite" && (
            <>
              <label className="field">
                <span className="field-label">Host</span>
                <input value={host} onChange={(e) => setHost(e.target.value)} placeholder="localhost" />
              </label>
              <label className="field">
                <span className="field-label">Port</span>
                <input type="number" value={port} onChange={(e) => setPort(e.target.value)} placeholder={kind === "postgres" ? "5432" : "3306"} />
              </label>
              <label className="field">
                <span className="field-label">Пользователь</span>
                <input value={username} onChange={(e) => setUsername(e.target.value)} />
              </label>
              <label className="field">
                <span className="field-label">Переменная окружения с паролем</span>
                <input value={passwordEnv} onChange={(e) => setPasswordEnv(e.target.value)} placeholder="MLSTUDIO_DB_PASSWORD" />
              </label>
            </>
          )}
        </div>
        <div className="modal-actions" style={{ marginTop: 12 }}>
          <button className="primary" onClick={add} disabled={busy}>
            Добавить подключение
          </button>
        </div>
      </div>
    </div>
  );
}
