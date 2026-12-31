import { useEffect, useRef, useState } from "react";
import { api, errorMessage, Project, ProjectImportResult, ProjectSummary, TeamInfo, Validation } from "../api";
import { useAuth } from "../AuthGate";
import { tGlobal } from "../i18n";
import { PROJECT_TEMPLATES, type ProjectTemplateId } from "../lib/templates";

export function useProjectActions({
  projects,
  onOpen,
  onReload,
  initialError,
}: {
  projects: ProjectSummary[];
  onOpen: (id: string) => void;
  onReload: () => Promise<void>;
  initialError: string;
}) {
  const { user, authRequired } = useAuth();
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importWarnings, setImportWarnings] = useState<{ projectId: string; warnings: string[] } | null>(null);
  const [err, setErr] = useState(initialError);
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
        setErr(tGlobal("projects.importInvalidJson", { msg: errorMessage(e) }));
        return;
      }
      const importParams = teamId ? `?team_id=${encodeURIComponent(teamId)}` : "";
      const res = await api<ProjectImportResult>(
        `/api/projects/import${importParams}`,
        {
          method: "POST",
          body: JSON.stringify(payload),
        }
      );
      await onReload();
      const warnings = res.warnings || [];
      if (warnings.length) {
        setImportWarnings({ projectId: res.project.id, warnings });
      } else {
        onOpen(res.project.id);
      }
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setImporting(false);
    }
  }

  async function createProject(templateId: ProjectTemplateId = "blank") {
    const title = name.trim() || tGlobal("projects.defaultName");
    setBusy(true);
    setErr("");
    try {
      const res = await api<{ project: Project; validation?: Validation }>("/api/projects", {
        method: "POST",
        body: JSON.stringify({ name: title, team_id: teamId || undefined }),
      });
      const template = PROJECT_TEMPLATES.find((item) => item.id === templateId);
      if (template && template.id !== "blank") {
        await api(`/api/projects/${res.project.id}/graph?version=${res.project.version ?? 1}`, {
          method: "PUT",
          body: JSON.stringify(template.graph),
        });
      }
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
        body: JSON.stringify({ name: tGlobal("projects.copySuffix", { title }) }),
      });
      await onReload();
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  async function removeProject(id: string, title: string) {
    if (!window.confirm(tGlobal("projects.deleteConfirm", { title }))) return;
    try {
      await api(`/api/projects/${id}`, { method: "DELETE" });
      await onReload();
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  return {
    name,
    setName,
    busy,
    importing,
    importWarnings,
    clearImportWarnings: () => setImportWarnings(null),
    err,
    teams,
    teamId,
    setTeamId,
    query,
    setQuery,
    teamFilter,
    setTeamFilter,
    fileRef,
    editableTeams,
    canCreate,
    projectTeams,
    filteredProjects,
    importProject,
    createProject,
    duplicateProject,
    removeProject,
  };
}
