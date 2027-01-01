import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from "react";
import { type Connection, MarkerType, useEdgesState, useNodesState } from "@xyflow/react";
import { api, ApiError, BlockDef, Graph, Preview, Project, Run, Validation, errorMessage } from "../api";
import { decorateEdges, decorateNodes, edgeLabel, toApiGraph, toFlowEdge, toFlowNode } from "../lib/graph";
import { tGlobal } from "../i18n";

export function editorDraftKey(username: string | null | undefined, projectId: string): string {
  return `mlstudio_draft_${username || "anonymous"}_${projectId}`;
}

export function useEditorGraph({
  projectId,
  blocks,
  readOnly,
  readOnlyReason,
  running,
  setProject,
  setRun,
  setRunning,
  setError,
  setNotice,
  runRef,
  projectVersionRef,
  draftOwner,
}: {
  projectId: string;
  blocks: BlockDef[];
  readOnly: boolean;
  readOnlyReason: string;
  running: boolean;
  setProject: Dispatch<SetStateAction<Project | null>>;
  setRun: Dispatch<SetStateAction<Run | null>>;
  setRunning: Dispatch<SetStateAction<boolean>>;
  setError: Dispatch<SetStateAction<string>>;
  setNotice: Dispatch<SetStateAction<string>>;
  runRef: MutableRefObject<Run | null>;
  projectVersionRef: MutableRefObject<number>;
  draftOwner?: string | null;
}) {
  const defs = useMemo(() => Object.fromEntries(blocks.map((b) => [b.type, b])), [blocks]);
  const draftKey = editorDraftKey(draftOwner, projectId);
  const [nodes, setNodes, onNodesChange] = useNodesState<any>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<any>([]);
  const [validation, setValidation] = useState<Validation | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [conflict, setConflict] = useState("");
  const conflictRef = useRef(false);
  const [historyFlags, setHistoryFlags] = useState({ canUndo: false, canRedo: false });
  const undoStackRef = useRef<Graph[]>([]);
  const redoStackRef = useRef<Graph[]>([]);
  const pendingBaseRef = useRef<Graph | null>(null);
  const prevGraphRef = useRef<Graph>({ nodes: [], edges: [] });
  const lastGraphKeyRef = useRef("");
  const historyTimerRef = useRef<number | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const saveSeqRef = useRef(0);
  const saveChainRef = useRef<Promise<any>>(Promise.resolve());
  const graphRevRef = useRef(0);
  const validationRef = useRef<Validation | null>(null);
  const draftStateRef = useRef({ key: draftKey, dirty: false, nodes: [] as any[], edges: [] as any[] });
  draftStateRef.current = { key: draftKey, dirty, nodes, edges };
  const selectedNode = nodes.find((n) => n.id === selectedNodeId) || null;
  const selectedEdge = edges.find((e) => e.id === selectedEdgeId) || null;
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
  const resolveConflict = useCallback(() => {
    conflictRef.current = false;
    setConflict("");
  }, []);

  const saveWith = useCallback(
    async (nodesArg: any[], edgesArg: any[], quiet = false): Promise<Validation | null> => {
      if (readOnly) {
        if (!quiet) setNotice(tGlobal("editor.readOnlySave"));
        return null;
      }
      if (conflictRef.current) return null;
      const seq = ++saveSeqRef.current;
      const rev = graphRevRef.current;
      const graph = toApiGraph(nodesArg, edgesArg);
      const task = saveChainRef.current.then(async () => {
        if (conflictRef.current) return null;
        const version = projectVersionRef.current;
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
          try {
            localStorage.removeItem(draftKey);
            draftStateRef.current.dirty = false;
          } catch {
            // storage may be unavailable
          }
          setError("");
          if (!quiet) setNotice(res.validation.ok ? tGlobal("hook.saved") : tGlobal("hook.savedWithErrors"));
          return res.validation;
        } catch (e) {
          if (e instanceof ApiError && e.status === 409) {
            conflictRef.current = true;
            setConflict(errorMessage(e));
            return null;
          }
          if (seq === saveSeqRef.current && rev === graphRevRef.current) {
            setError(errorMessage(e));
          }
          return null;
        }
      });
      saveChainRef.current = task.then(() => undefined, () => undefined);
      return task;
    },
    [projectId, setEdges, setNodes, readOnly, draftKey]
  );

  const syncHistory = useCallback(() => {
    setHistoryFlags({
      canUndo: undoStackRef.current.length > 0,
      canRedo: redoStackRef.current.length > 0,
    });
  }, []);

  const resetHistory = useCallback(
    (nodesArg: any[], edgesArg: any[]) => {
      if (historyTimerRef.current) {
        window.clearTimeout(historyTimerRef.current);
        historyTimerRef.current = null;
      }
      undoStackRef.current = [];
      redoStackRef.current = [];
      pendingBaseRef.current = null;
      const graph = toApiGraph(nodesArg, edgesArg);
      prevGraphRef.current = graph;
      lastGraphKeyRef.current = JSON.stringify(graph);
      syncHistory();
    },
    [syncHistory]
  );

  useEffect(() => {
    const current = toApiGraph(nodes, edges);
    const key = JSON.stringify(current);
    if (key === lastGraphKeyRef.current) return;
    const previous = prevGraphRef.current;
    lastGraphKeyRef.current = key;
    prevGraphRef.current = current;
    if (!pendingBaseRef.current) pendingBaseRef.current = previous;
    if (historyTimerRef.current) window.clearTimeout(historyTimerRef.current);
    historyTimerRef.current = window.setTimeout(() => {
      historyTimerRef.current = null;
      const base = pendingBaseRef.current;
      if (!base) return;
      pendingBaseRef.current = null;
      undoStackRef.current = [...undoStackRef.current.slice(-49), base];
      redoStackRef.current = [];
      syncHistory();
    }, 450);
  }, [nodes, edges, syncHistory]);

  const applyHistoryGraph = useCallback(
    (graph: Graph) => {
      const flowNodes = graph.nodes.map((n) => toFlowNode(n, defs));
      const flowEdges = graph.edges.map((e) => toFlowEdge(e));
      const dec = decorateNodes(flowNodes, validationRef.current, runRef.current);
      const decEdges = decorateEdges(flowEdges, validationRef.current);
      const nextGraph = toApiGraph(flowNodes, flowEdges);
      prevGraphRef.current = nextGraph;
      lastGraphKeyRef.current = JSON.stringify(nextGraph);
      graphRevRef.current += 1;
      setNodes(dec.nodes);
      setEdges(decEdges);
      setDirty(true);
      saveWith(dec.nodes, decEdges, true);
    },
    [defs, saveWith, setNodes, setEdges]
  );

  const undo = useCallback(() => {
    if (readOnly || running || conflictRef.current) return;
    if (historyTimerRef.current) {
      window.clearTimeout(historyTimerRef.current);
      historyTimerRef.current = null;
    }
    const base = pendingBaseRef.current;
    if (base) {
      pendingBaseRef.current = null;
      undoStackRef.current = [...undoStackRef.current.slice(-49), base];
      redoStackRef.current = [];
    }
    const stack = undoStackRef.current;
    if (!stack.length) {
      syncHistory();
      return;
    }
    const target = stack[stack.length - 1];
    undoStackRef.current = stack.slice(0, -1);
    redoStackRef.current = [...redoStackRef.current.slice(-49), prevGraphRef.current];
    applyHistoryGraph(target);
    syncHistory();
  }, [readOnly, running, applyHistoryGraph, syncHistory]);

  const redo = useCallback(() => {
    if (readOnly || running || conflictRef.current) return;
    if (historyTimerRef.current) {
      window.clearTimeout(historyTimerRef.current);
      historyTimerRef.current = null;
    }
    const base = pendingBaseRef.current;
    if (base) {
      pendingBaseRef.current = null;
      undoStackRef.current = [...undoStackRef.current.slice(-49), base];
      redoStackRef.current = [];
      syncHistory();
      return;
    }
    const stack = redoStackRef.current;
    if (!stack.length) return;
    const target = stack[stack.length - 1];
    redoStackRef.current = stack.slice(0, -1);
    undoStackRef.current = [...undoStackRef.current.slice(-49), prevGraphRef.current];
    applyHistoryGraph(target);
    syncHistory();
  }, [readOnly, running, applyHistoryGraph, syncHistory]);

  const saveGraph = useCallback(async (quiet = true) => {
    if (readOnly) {
      setNotice(readOnlyReason || tGlobal("editor.readOnly"));
      return null;
    }
    return saveWith(nodes, edges, quiet);
  }, [saveWith, nodes, edges, readOnly, readOnlyReason]);

  useEffect(() => {
    if (!dirty) return;
    const timer = window.setTimeout(() => {
      try {
        const graph = toApiGraph(nodes, edges);
        localStorage.setItem(
          draftKey,
          JSON.stringify({ savedAt: Date.now(), graph })
        );
      } catch {
        // storage may be unavailable or full
      }
    }, 500);
    return () => window.clearTimeout(timer);
  }, [nodes, edges, dirty, projectId, draftKey]);

  useEffect(() => {
    const flush = () => {
      const latest = draftStateRef.current;
      if (!latest.dirty) return;
      try {
        localStorage.setItem(
          latest.key,
          JSON.stringify({ savedAt: Date.now(), graph: toApiGraph(latest.nodes, latest.edges) })
        );
      } catch {
        // storage may be unavailable or full
      }
    };
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, []);

  const discardDraft = useCallback(() => {
    try {
      localStorage.removeItem(draftKey);
    } catch {
      // ignore
    }
    draftStateRef.current.dirty = false;
  }, [draftKey]);

  const restoreDraft = useCallback(
    (graph: Graph) => {
      const flowNodes = (graph.nodes || []).map((n) => toFlowNode(n, defs));
      const flowEdges = (graph.edges || []).map((e) => toFlowEdge(e));
      const dec = decorateNodes(flowNodes, validationRef.current, runRef.current);
      const decEdges = decorateEdges(flowEdges, validationRef.current);
      const nextGraph = toApiGraph(flowNodes, flowEdges);
      resetHistory(dec.nodes, decEdges);
      prevGraphRef.current = nextGraph;
      lastGraphKeyRef.current = JSON.stringify(nextGraph);
      graphRevRef.current += 1;
      setNodes(dec.nodes);
      setEdges(decEdges);
      setSelectedNodeId(null);
      setSelectedEdgeId(null);
      setDirty(true);
    },
    [defs, resetHistory, setNodes, setEdges]
  );

  const overwriteConflict = useCallback(async () => {
    try {
      const fresh = await api<{ project: Project; validation: Validation }>(`/api/projects/${projectId}`);
      projectVersionRef.current = fresh.project.version ?? projectVersionRef.current;
      conflictRef.current = false;
      setConflict("");
      return await saveWith(nodes, edges, false);
    } catch (e) {
      setError(errorMessage(e));
      return null;
    }
  }, [projectId, nodes, edges, saveWith, setError]);

  const reloadFromServer = useCallback(async () => {
    try {
      const res = await api<{ project: Project; validation: Validation }>(`/api/projects/${projectId}`);
      projectVersionRef.current = res.project.version ?? 1;
      setProject(res.project);
      validationRef.current = res.validation;
      setValidation(res.validation);
      const flowNodes = (res.project.graph?.nodes || []).map((n) => toFlowNode(n, defs));
      const flowEdges = (res.project.graph?.edges || []).map((e) => toFlowEdge(e));
      const dec = decorateNodes(flowNodes, res.validation, runRef.current);
      const decEdges = decorateEdges(flowEdges, res.validation);
      graphRevRef.current += 1;
      setNodes(dec.nodes);
      setEdges(decEdges);
      setSelectedNodeId(null);
      setSelectedEdgeId(null);
      setDirty(false);
      resetHistory(dec.nodes, decEdges);
      discardDraft();
      conflictRef.current = false;
      setConflict("");
      setError("");
      return res.validation;
    } catch (e) {
      setError(errorMessage(e));
      return null;
    }
  }, [projectId, defs, setProject, setNodes, setEdges, resetHistory, discardDraft, setError]);
  const handleRunUpdate = useCallback(
    (r: Run) => {
      runRef.current = r;
      setRun(r);
      setNodes((ns: any[]) =>
        ns.map((n) => {
          const rn = n.data.draft ? undefined : r.nodes?.[n.id];
          const runError = rn?.status === "failed" ? rn.error || tGlobal("error.runFailed") : undefined;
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
  const addBlock = (def: BlockDef) => {
    if (readOnly) {
      setNotice(readOnlyReason || tGlobal("editor.readOnly"));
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
        setNotice(readOnlyReason || tGlobal("editor.readOnly"));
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
      setNotice(readOnlyReason || tGlobal("editor.readOnly"));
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
      setNotice(readOnlyReason || tGlobal("editor.readOnly"));
      return;
    }
    if (running) {
      setNotice(tGlobal("editor.runInProgressGraph"));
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
        setNotice(tGlobal("hook.runInProgressDeleteBlock"));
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
      setNotice(readOnlyReason || tGlobal("editor.readOnly"));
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
      setNotice(readOnlyReason || tGlobal("editor.readOnly"));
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
        setNotice(tGlobal("hook.runInProgressDeleteEdge"));
        return;
      }
      const edge = edges.find((e: any) => e.id === edgeId);
      if (!edge) return;
      setSelectedEdgeId(null);
      onDelete({ nodes: [], edges: [edge] });
    },
    [edges, running, onDelete]
  );
  return {
    defs,
    nodes,
    setNodes,
    onNodesChange,
    edges,
    setEdges,
    onEdgesChange,
    validation,
    setValidation,
    validationRef,
    selectedNodeId,
    setSelectedNodeId,
    selectedEdgeId,
    setSelectedEdgeId,
    selectedNode,
    selectedEdge,
    dirty,
    setDirty,
    conflict,
    resolveConflict,
    overwriteConflict,
    reloadFromServer,
    undo,
    redo,
    historyFlags,
    resetHistory,
    restoreDraft,
    discardDraft,
    preview,
    setPreview,
    previewError,
    setPreviewError,
    previewLoading,
    setPreviewLoading,
    saveChainRef,
    graphRevRef,
    saveWith,
    saveGraph,
    refreshValidation,
    handleRunUpdate,
    addBlock,
    toggleDraft,
    onConnect,
    isValidConnection,
    onDelete,
    deleteNodeById,
    updateParam,
    updateEdgeData,
    deleteEdgeById,
  };
}
