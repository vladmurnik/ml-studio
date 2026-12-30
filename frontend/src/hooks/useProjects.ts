import { useCallback, useEffect, useState } from "react";
import { api, BlockDef, Connection as DbConnection, DbKind, errorMessage, ProjectSummary, SavedModel } from "../api";

export function useProjects() {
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

  return {
    blocks,
    connections,
    dbKinds,
    models,
    projects,
    projectId,
    loading,
    fatal,
    loadProjects,
    refreshBase,
    openProject,
    goHome,
  };
}
