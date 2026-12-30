import {
  useCallback,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from "react";
import { type Connection, MarkerType, useEdgesState, useNodesState } from "@xyflow/react";
import { api, BlockDef, Preview, Project, Run, Validation, errorMessage } from "../api";
import { decorateEdges, decorateNodes, edgeLabel, toApiGraph } from "../lib/graph";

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
}) {
  const defs = useMemo(() => Object.fromEntries(blocks.map((b) => [b.type, b])), [blocks]);
  const [nodes, setNodes, onNodesChange] = useNodesState<any>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<any>([]);
  const [validation, setValidation] = useState<Validation | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const saveSeqRef = useRef(0);
  const saveChainRef = useRef<Promise<any>>(Promise.resolve());
  const graphRevRef = useRef(0);
  const validationRef = useRef<Validation | null>(null);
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
