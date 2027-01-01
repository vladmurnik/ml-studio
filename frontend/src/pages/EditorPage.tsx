import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  ApiError,
  BlockDef,
  Connection as DbConnection,
  DatasetInfo,
  DbKind,
  errorMessage,
  Graph,
  listDatasets,
  Preview,
  Project,
  readError,
  Run,
  RunSummary,
  SavedModel,
  Validation,
} from "../api";
import { useAuth } from "../AuthGate";
import { Icon, LogoMark, UserChip } from "../components/ui";
import { ThemeSwitcher } from "../theme";
import BlockPalette from "../components/editor/BlockPalette";
import FlowCanvas from "../components/editor/FlowCanvas";
import Inspector from "../components/editor/Inspector";
import ResultPreview from "../components/editor/ResultPreview";
import RunsPanel from "../components/editor/RunsPanel";
import CommentsModal from "../components/modals/CommentsModal";
import ActivityModal from "../components/modals/ActivityModal";
import ConnectionsModal from "../components/modals/ConnectionsModal";
import ModelsModal from "../components/modals/ModelsModal";
import ExportModal from "../components/modals/ExportModal";
import ExperimentsModal from "../components/modals/ExperimentsModal";
import SchedulesModal from "../components/modals/SchedulesModal";
import { editorDraftKey, useEditorGraph } from "../hooks/useEditorGraph";
import { decorateEdges, decorateNodes, toApiGraph, toFlowEdge, toFlowNode } from "../lib/graph";
import { blockLabel, localizeWarning, useI18n } from "../i18n";

export default function EditorPage({
  projectId,
  blocks,
  connections,
  dbKinds,
  models,
  onBack,
  onRefreshData,
  onOpenTeams,
  onOpenHosts,
  onOpenDatasets,
  datasetsVersion,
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
  onOpenDatasets: () => void;
  datasetsVersion: number;
}) {
  const { t, lang, roleLabel } = useI18n();
  const { user: currentUser } = useAuth();
  const draftKey = editorDraftKey(currentUser?.username, projectId);
  const [project, setProject] = useState<Project | null>(null);
  const projectTeam = project?.team_id || "default";
  const [datasets, setDatasets] = useState<DatasetInfo[]>([]);
  const [datasetsLoading, setDatasetsLoading] = useState(true);
  const [datasetsFailed, setDatasetsFailed] = useState(false);
  const projectDatasets = useMemo(
    () => datasets.filter((dataset) => (dataset.team_id || "default") === projectTeam),
    [datasets, projectTeam]
  );
  const projectConnections = useMemo(
    () => connections.filter((c) => !c.team_id || c.team_id === projectTeam),
    [connections, projectTeam]
  );
  const projectModels = useMemo(
    () => models.filter((m) => !m.team_id || m.team_id === projectTeam),
    [models, projectTeam]
  );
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
  const [exportJsonWarnings, setExportJsonWarnings] = useState<string[]>([]);
  const [loadingProject, setLoadingProject] = useState(true);
  const [exportCopyStatus, setExportCopyStatus] = useState("");
  const [exportFailed, setExportFailed] = useState(false);
  const [experimentsOpen, setExperimentsOpen] = useState(false);
  const [schedulesOpen, setSchedulesOpen] = useState(false);
  const [pendingDraft, setPendingDraft] = useState<Graph | null>(null);
  const pollRef = useRef<number | null>(null);
  const startingRef = useRef(false);
  const runRef = useRef<Run | null>(null);
  const projectVersionRef = useRef<number>(1);
  const myRole = project?.my_role || "viewer";
  const [editorBlocked, setEditorBlocked] = useState("");
  const [commentsOpen, setCommentsOpen] = useState(false);
  const [activityOpen, setActivityOpen] = useState(false);
  const readOnly = myRole === "viewer" || Boolean(editorBlocked);
  const readOnlyReason = myRole === "viewer" ? t("editor.viewerReason") : editorBlocked;

  const {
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
  } = useEditorGraph({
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
    draftOwner: currentUser?.username,
  });

  const scheduleTargetNodes = useMemo(
    () =>
      nodes.map((n: any) => ({
        id: n.id,
        label: blockLabel(lang, n.data?.def || { type: n.data?.blockType || "", label: n.data?.blockType || n.id }),
        draft: Boolean(n.data?.draft),
      })),
    [nodes, lang]
  );

  const loadHistory = useCallback(async () => {
    try {
      const h = await api<RunSummary[]>(`/api/projects/${projectId}/runs`);
      setHistory(h);
      return h;
    } catch {
      return [];
    }
  }, [projectId]);

  const loadDatasets = useCallback(async () => {
    setDatasetsLoading(true);
    try {
      const list = await listDatasets();
      setDatasets(list);
      setDatasetsFailed(false);
    } catch {
      setDatasetsFailed(true);
    } finally {
      setDatasetsLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDatasets();
  }, [loadDatasets, projectId, project?.team_id, datasetsVersion]);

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
      setExportJsonWarnings([]);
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
        const decEdges = decorateEdges(flowEdges, res.validation);
        setNodes(dec.nodes);
        setEdges(decEdges);
        setSelectedNodeId(null);
        setSelectedEdgeId(null);
        setDirty(false);
        resetHistory(dec.nodes, decEdges);
        setPendingDraft(null);
        try {
          const rawDraft = localStorage.getItem(draftKey);
          if (rawDraft) {
            const parsed = JSON.parse(rawDraft);
            const draftGraph: Graph | undefined = parsed?.graph;
            if (draftGraph && Array.isArray(draftGraph.nodes) && Array.isArray(draftGraph.edges)) {
              const draftNormalized = JSON.stringify({
                nodes: draftGraph.nodes,
                edges: draftGraph.edges,
              });
              const serverNormalized = JSON.stringify({
                nodes: res.project.graph.nodes,
                edges: res.project.graph.edges,
              });
              if (draftNormalized === serverNormalized) {
                discardDraft();
              } else {
                setPendingDraft(draftGraph);
              }
            }
          }
        } catch {
          // ignore malformed draft
        }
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
    if (!project || (project.my_role !== "owner" && project.my_role !== "editor")) {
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
            setEditorBlocked(t("editor.lockedBy", { username: res.lock.username }));
          } else {
            setEditorBlocked("");
          }
        }
      } catch (e) {
        const apiErr = e as { status?: number; code?: string };
        if (!stopped && (apiErr.status === 409 || apiErr.code === "PROJECT_LOCKED")) {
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
      try {
        localStorage.setItem(
          draftKey,
          JSON.stringify({ savedAt: Date.now(), graph: toApiGraph(nodes, edges) })
        );
      } catch {
        // storage may be unavailable
      }
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty, nodes, edges, projectId, draftKey]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      const key = e.key.toLowerCase();
      if (key === "z") {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
      } else if (key === "y") {
        e.preventDefault();
        redo();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [undo, redo]);
  useEffect(() => {
    if (!activeRunId) return;
    if (run && run.id === activeRunId && !["queued", "running"].includes(run.status)) {
      setRunning(false);
      return;
    }
    let stopped = false;
    let timer: number | undefined;
    let failures = 0;
    const MAX_FAILURES = 5;
    const tick = async () => {
      if (stopped) return;
      try {
        const r = await api<Run>(`/api/runs/${activeRunId}`);
        if (stopped) return;
        failures = 0;
        handleRunUpdate(r);
        if (["queued", "running"].includes(r.status)) {
          timer = window.setTimeout(tick, 600);
        } else {
          setRunning(false);
          loadHistory();
          if (r.status === "success") onRefreshData().catch(() => {});
          if (r.status === "failed") setError(t("editor.runFailed", { error: r.error || t("editor.errorFallback") }));
        }
      } catch (e) {
        if (stopped) return;
        const status = e instanceof ApiError ? e.status : 0;
        const terminal = status === 401 || status === 403 || status === 404 || status === 410;
        failures += 1;
        if (terminal || failures >= MAX_FAILURES) {
          setRunning(false);
          setActiveRunId(null);
          setError(errorMessage(e));
          return;
        }
        // Retry bounded transient failures: server run may still be executing.
        setError(errorMessage(e));
        timer = window.setTimeout(tick, 2000);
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
    api<Preview>(`/api/projects/${projectId}/nodes/${encodeURIComponent(selectedNodeId)}/preview?${params.toString()}`)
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
        setNotice(readOnlyReason || t("editor.readOnly"));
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
          setNotice(t("editor.runCancelled"));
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
  const openExport = async () => {
    setExportOpen(true);
    setExportCode(t("common.loading"));
    setExportCopyStatus("");
    setExportFailed(false);
    const saved = readOnly ? null : await saveWith(nodes, edges, true);
    if (saved) await saveChainRef.current;
    const current = readOnly ? validationRef.current : saved ? validationRef.current ?? saved : null;
    if (!current || !current.ok) {
      const details = current
        ? current.errors.map((e) => e.message).join("\n# ")
        : t("editor.exportSaveFailed");
      setExportFailed(true);
      setExportCode(t("editor.exportImpossible") + details);
      return;
    }
    try {
      const res = await fetch(`/api/projects/${projectId}/export`);
      if (!res.ok) throw new Error(await readError(res));
      setExportCode(await res.text());
    } catch (e) {
      setExportFailed(true);
      setExportCode(t("editor.exportError") + errorMessage(e));
    }
  };

  const exportJson = async () => {
    if (exportJsonBusy) return;
    setExportJsonBusy(true);
    setError("");
    setNotice("");
    setExportJsonWarnings([]);
    try {
      const saved = readOnly ? null : await saveWith(nodes, edges, true);
      if (!readOnly && !saved) return;
      if (saved) await saveChainRef.current;
      const current = readOnly ? validationRef.current : validationRef.current ?? saved;
      if (current && !current.ok) {
        setError(t("editor.exportJsonImpossible", { msg: current.errors.map((e) => e.message).join("; ") }));
        return;
      }
      const res = await fetch(`/api/projects/${projectId}/export/json`);
      if (!res.ok) throw new Error(await readError(res));
      const text = await res.text();
      let warnings: string[] = [];
      try {
        const document = JSON.parse(text);
        if (Array.isArray(document?.warnings)) {
          warnings = document.warnings.filter((item: unknown): item is string => typeof item === "string");
        }
      } catch {
        // Keep raw response as a downloadable document.
      }
      const blob = new Blob([text], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `mlstudio_project_${projectId}.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 0);
      setExportJsonWarnings(warnings);
    } catch (e) {
      setError(t("editor.exportJsonError", { msg: errorMessage(e) }));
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
      setNotice(readOnlyReason || t("editor.readOnly"));
      return;
    }
    const nextName = renameValue.trim();
    if (!nextName) {
      setError(t("editor.renameEmpty"));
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
      setNotice(t("editor.renamed"));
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
    setExperimentsOpen(false);
  };

  if (loadingProject) {
    return <div className="center-screen">{t("editor.loadingProject")}</div>;
  }
  const selectedDef: BlockDef | undefined = selectedNode?.data?.def;

  return (
    <div className="editor-page">
      <header className="topbar">
        <div className="topbar-left">
          <button
            className="ghost back-button"
            onClick={() => {
              if (dirty) {
                try {
                  localStorage.setItem(
                    draftKey,
                    JSON.stringify({ savedAt: Date.now(), graph: toApiGraph(nodes, edges) })
                  );
                } catch {
                  // storage may be unavailable
                }
                if (!window.confirm(t("editor.unsavedConfirm"))) return;
              }
              onBack();
            }}
          >
            <Icon name="arrowRight" size={15} className="icon-back" />
            {t("editor.back")}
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
                  aria-label={t("editor.renameAria")}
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
                <strong>{project?.name || t("editor.projectFallback")}</strong>
                <button
                  type="button"
                  className="ghost icon-button"
                  title={t("editor.renameTitle")}
                  aria-label={t("editor.renameTitle")}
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
                {project.my_role === "editor" ? roleLabel("editor") : roleLabel("viewer")}
              </span>
            )}
            {dirty && <span className="dirty-badge">{t("editor.unsavedBadge")}</span>}
          </div>
        </div>
        <div className="top-actions">
          <label className="check-label refresh-toggle" title={t("editor.refreshSourcesTitle")}>
            <input
              type="checkbox"
              checked={refreshSources}
              onChange={(e) => setRefreshSources(e.target.checked)}
            />
            {t("editor.refreshSources")}
          </label>
          <button
            type="button"
            className="ghost icon-button"
            onClick={undo}
            disabled={!historyFlags.canUndo || running || readOnly}
            title={t("editor.undoTitle")}
            aria-label={t("editor.undoTitle")}
          >
            <Icon name="undo" size={15} />
          </button>
          <button
            type="button"
            className="ghost icon-button"
            onClick={redo}
            disabled={!historyFlags.canRedo || running || readOnly}
            title={t("editor.redoTitle")}
            aria-label={t("editor.redoTitle")}
          >
            <Icon name="redo" size={15} />
          </button>
          <button onClick={() => saveGraph(false)} disabled={running || readOnly}>
            <Icon name="save" size={14} />
            {t("editor.save")}{dirty ? " *" : ""}
          </button>
          <button className="primary run-button" onClick={() => startRun()} disabled={running || readOnly}>
            <Icon name="play" size={14} />
            {running ? t("editor.running") : t("editor.run")}
          </button>
          {running && (
            <button className="danger" onClick={cancelRun}>
              {t("editor.stop")}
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
            {t("editor.history")}
          </button>
          <button onClick={() => setExperimentsOpen(true)} disabled={!project}>
            <Icon name="chart" size={14} />
            {t("editor.experiments")}
          </button>
          <button onClick={() => setSchedulesOpen(true)} disabled={!project}>
            <Icon name="calendar" size={14} />
            {t("editor.schedules")}
          </button>
          <button onClick={() => setCommentsOpen(true)} disabled={!project}>
            <Icon name="message" size={14} />
            {t("editor.comments")}
          </button>
          <button onClick={() => setActivityOpen(true)} disabled={!project}>
            {t("editor.activity")}
          </button>
          <button onClick={openExport}>
            <Icon name="code" size={14} />
            {t("editor.exportPython")}
          </button>
          <button onClick={exportJson} disabled={exportJsonBusy}>
            <Icon name="braces" size={14} />
            {exportJsonBusy ? t("editor.exporting") : t("editor.exportJson")}
          </button>
          <button
            onClick={() => {
              setModelsOpen(true);
              onRefreshData().catch(() => {});
            }}
          >
            <Icon name="cpu" size={14} />
            {t("editor.modelsApi")}
          </button>
          <button onClick={() => setConnectionsOpen(true)}>
            <Icon name="database" size={14} />
            {t("editor.connections")}
          </button>
          <button onClick={onOpenTeams}>
            {t("editor.teams")}
          </button>
          <button onClick={onOpenHosts}>
            {t("editor.hosts")}
          </button>
          <button onClick={onOpenDatasets}>
            {t("editor.datasets")}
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
      {exportJsonWarnings.length > 0 && (
        <div className="banner warn export-warnings">
          <span className="banner-content">
            <Icon name="alert" size={15} />
            <span>
              <strong>{t("editor.exportJsonWarningsTitle")}</strong>
              <ul className="warning-list">
                {exportJsonWarnings.map((warning, index) => (
                  <li key={index}>{localizeWarning(lang, warning)}</li>
                ))}
              </ul>
            </span>
          </span>
          <button className="banner-close" onClick={() => setExportJsonWarnings([])}>
            <Icon name="close" size={14} />
          </button>
        </div>
      )}
      {readOnly && (
        <div className="banner warn readonly-banner">
          <span className="banner-content">
            <Icon name="alert" size={15} />
            {readOnlyReason || t("editor.readOnly")}
          </span>
        </div>
      )}
      {pendingDraft && (
        <div className="banner warn draft-banner">
          <span className="banner-content">
            <Icon name="alert" size={15} />
            {t("draft.found")}
          </span>
          <div className="draft-actions">
            <button
              className="small primary"
              onClick={() => {
                restoreDraft(pendingDraft);
                setPendingDraft(null);
                setNotice(t("draft.restored"));
              }}
            >
              {t("draft.restore")}
            </button>
            <button
              className="small ghost"
              onClick={() => {
                discardDraft();
                setPendingDraft(null);
              }}
            >
              {t("draft.discard")}
            </button>
          </div>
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
          <BlockPalette
            blocks={blocks}
            onAddBlock={addBlock}
            collapsedCats={collapsedCats}
            setCollapsedCats={setCollapsedCats}
            paletteSearch={paletteSearch}
            setPaletteSearch={setPaletteSearch}
          />

        <main className="center-col">
          <FlowCanvas
            nodes={nodes}
            edges={edges}
            validation={validation}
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
            onConnect={onConnect}
            onBeforeDelete={async () => {
              if (running) {
                setNotice(t("editor.runInProgressGraph"));
                return false;
              }
              return true;
            }}
            onSelectNode={(id) => {
              setSelectedNodeId(id);
              setSelectedEdgeId(null);
            }}
            onSelectEdge={(id) => {
              setSelectedEdgeId(id);
              setSelectedNodeId(null);
            }}
            onDeleteEdge={deleteEdgeById}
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
            deleteNodeById={deleteNodeById}
          />
          <ResultPreview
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
            onDatasetSaved={loadDatasets}
          />
        </main>

        <Inspector
          selectedNode={selectedNode}
          selectedEdge={selectedEdge}
          nodes={nodes}
          validation={validation}
          connections={projectConnections}
          models={projectModels}
          datasets={projectDatasets}
          datasetsLoading={datasetsLoading}
          datasetsError={datasetsFailed ? t("datasets.loadError") : ""}
          running={running}
          onParam={updateParam}
          onToggleDraft={toggleDraft}
          onRunToNode={startRun}
          onRefreshCheckpoint={(nodeId) => startRun(nodeId, [nodeId])}
          onDeleteNode={deleteNodeById}
          onUpdateEdge={updateEdgeData}
          onDeleteEdge={deleteEdgeById}
        />
      </div>

      {historyOpen && (
        <RunsPanel
          history={history}
          activeRunId={activeRunId}
          busy={running}
          onReload={loadHistory}
          onClose={closeModal}
          onDelete={async (id) => {
            if (!window.confirm(t("editor.deleteRunConfirm"))) return;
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
      )}

      {exportOpen && (
        <ExportModal
          projectId={projectId}
          exportCode={exportCode}
          exportCopyStatus={exportCopyStatus}
          exportFailed={exportFailed}
          setExportCopyStatus={setExportCopyStatus}
          onClose={closeModal}
        />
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

      {experimentsOpen && project && (
        <ExperimentsModal
          projectId={projectId}
          projectName={project.name}
          onClose={() => setExperimentsOpen(false)}
        />
      )}

      {schedulesOpen && project && (
        <SchedulesModal
          projectId={projectId}
          projectRole={myRole}
          nodes={scheduleTargetNodes}
          onClose={() => setSchedulesOpen(false)}
        />
      )}

      {conflict && (
        <div className="modal-backdrop">
          <div className="modal conflict-modal">
            <div className="modal-head">
              <h3>{t("conflict.title")}</h3>
            </div>
            <div className="box error">{conflict}</div>
            <p className="muted small">{t("conflict.text")}</p>
            <div className="modal-actions">
              <button
                type="button"
                className="ghost"
                onClick={() => {
                  setPendingDraft(null);
                  reloadFromServer();
                }}
              >
                {t("conflict.reload")}
              </button>
              <button
                type="button"
                className="danger"
                onClick={() => {
                  setPendingDraft(null);
                  overwriteConflict();
                }}
              >
                {t("conflict.overwrite")}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
