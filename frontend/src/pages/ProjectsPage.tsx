import { useCallback, useEffect, useState } from "react";
import { api, DashboardData, errorMessage, ProjectSummary, formatTime } from "../api";
import { Icon, LogoMark, UserChip } from "../components/ui";
import { ThemeSwitcher } from "../theme";
import MoveProjectModal from "../components/modals/MoveProjectModal";
import { useProjectActions } from "../hooks/useProjectActions";
import { LanguageSwitcher, localizeWarning, useI18n } from "../i18n";
import { PROJECT_TEMPLATES, type ProjectTemplateId } from "../lib/templates";

export default function ProjectsPage({
  projects,
  onOpen,
  onOpenTeams,
  onOpenHosts,
  onOpenDatasets,
  onOpenBatchJobs,
  onReload,
  error,
}: {
  projects: ProjectSummary[];
  onOpen: (id: string) => void;
  onOpenTeams: () => void;
  onOpenHosts: () => void;
  onOpenDatasets: () => void;
  onOpenBatchJobs: () => void;
  onReload: () => Promise<void>;
  error: string;
}) {
  const { t, lang, plural, roleLabel, statusLabel } = useI18n();
  const [templateId, setTemplateId] = useState<ProjectTemplateId>("blank");
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);
  const [dashLoading, setDashLoading] = useState(true);
  const [dashError, setDashError] = useState("");
  const {
    name,
    setName,
    busy,
    importing,
    importWarnings,
    clearImportWarnings,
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
  } = useProjectActions({ projects, onOpen, onReload, initialError: error });
  const [moveProject, setMoveProject] = useState<ProjectSummary | null>(null);

  const loadDashboard = useCallback(async () => {
    setDashLoading(true);
    try {
      setDashboard(await api<DashboardData>("/api/dashboard"));
      setDashError("");
    } catch (e) {
      setDashError(errorMessage(e));
    } finally {
      setDashLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDashboard();
  }, [loadDashboard, projects]);

  const refreshAll = async () => {
    await Promise.all([onReload(), loadDashboard()]);
  };

  const dashProject = dashboard?.recent_projects || [];
  const dashRuns = dashboard?.recent_runs || [];
  const dashModels = dashboard?.recent_models || [];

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
              {t("projects.teams")}
            </button>
            <button className="ghost small" onClick={onOpenHosts}>
              {t("projects.hosts")}
            </button>
            <button className="ghost small" onClick={onOpenDatasets}>
              {t("projects.datasets")}
            </button>
            <button className="ghost small" onClick={onOpenBatchJobs}>
              {t("projects.batchJobs")}
            </button>
            <ThemeSwitcher />
            <LanguageSwitcher />
            <UserChip />
          </div>
        </header>

        <section className="hero">
          <div className="hero-copy">
            <div className="eyebrow"><Icon name="sparkles" size={14} /> {t("projects.heroEyebrow")}</div>
            <h1>
              {t("projects.heroTitle1")}
              <br />
              {t("projects.heroTitle2")} <span>{t("projects.heroTitleAccent")}</span>
            </h1>
            <p className="hero-lead">
              {t("projects.heroLead")}
            </p>
            <div className="hero-features">
              <span><Icon name="database" size={14} /> SQLite · DuckDB · PostgreSQL · MySQL · SQL Server · Oracle · ClickHouse · Snowflake</span>
              <span><Icon name="cpu" size={14} /> scikit-learn</span>
              <span><Icon name="play" size={14} /> {t("projects.featureCache")}</span>
              <span><Icon name="code" size={14} /> {t("projects.featureExport")}</span>
            </div>
          </div>

          <div className="create-card">
            <div className="create-card-head">
              <div className="create-icon"><Icon name="plus" size={20} /></div>
              <div>
                <h2>{t("projects.newTitle")}</h2>
                <p>{t("projects.newSubtitle")}</p>
              </div>
            </div>
            {editableTeams.length > 1 && (
              <label className="field create-team-field">
                <span className="field-label">{t("projects.teamLabel")}</span>
                <select value={teamId} onChange={(e) => setTeamId(e.target.value)}>
                  {editableTeams.map((t) => (
                    <option key={t.id} value={t.id}>{t.name}</option>
                  ))}
                </select>
              </label>
            )}
            <label className="field create-team-field">
              <span className="field-label">{t("projects.templateLabel")}</span>
              <select value={templateId} onChange={(e) => setTemplateId(e.target.value as ProjectTemplateId)}>
                {PROJECT_TEMPLATES.map((tpl) => (
                  <option key={tpl.id} value={tpl.id}>{t(`template.${tpl.id}.name`)}</option>
                ))}
              </select>
              <span className="muted small">{t(`template.${templateId}.desc`)}</span>
            </label>
            <label className="create-label" htmlFor="project-name">{t("projects.nameLabel")}</label>
            <input
              id="project-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t("projects.namePlaceholder")}
              onKeyDown={(e) => {
                if (e.key === "Enter") createProject(templateId);
              }}
            />
            <button className="primary create-submit" onClick={() => createProject(templateId)} disabled={busy || importing || !canCreate}>
              <Icon name="plus" size={16} />
              {busy ? t("projects.creating") : t("projects.create")}
            </button>
            <div className="create-divider"><span>{t("projects.or")}</span></div>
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
              <p className="create-hint">{t("projects.viewerHint")}</p>
            )}
            <button
              type="button"
              className="import-button"
              onClick={() => fileRef.current?.click()}
              disabled={busy || importing || !canCreate}
            >
              <Icon name="upload" size={16} />
              {importing ? t("projects.importing") : t("projects.importJson")}
            </button>
            <p className="create-hint">{t("projects.localHint")}</p>
          </div>
        </section>

        <section className="dashboard-section">
          <div className="section-heading">
            <div>
              <span className="section-kicker">{t("dashboard.kicker")}</span>
              <h2>{t("dashboard.title")}</h2>
            </div>
            <button className="ghost small" onClick={() => loadDashboard()} disabled={dashLoading}>
              <Icon name="refresh" size={14} />
              {t("common.refresh")}
            </button>
          </div>
          {dashError && <div className="box error">{dashError}</div>}
          {dashLoading && !dashboard && <div className="muted small">{t("common.loading")}</div>}
          {dashboard && (
            <div className="dashboard-grid">
              <div className="dashboard-col">
                <div className="dashboard-col-title">{t("dashboard.recentProjects")}</div>
                {dashProject.length === 0 && <div className="muted small">{t("dashboard.empty")}</div>}
                {dashProject.map((item) => (
                  <button
                    type="button"
                    key={item.id}
                    className="dashboard-item"
                    onClick={() => onOpen(item.id)}
                  >
                    <div className="dashboard-item-head">
                      <strong>{item.name}</strong>
                      {item.last_run_status && (
                        <span className={`node-status ${item.last_run_status}`}>
                          {statusLabel(item.last_run_status)}
                        </span>
                      )}
                    </div>
                    <div className="dashboard-item-meta">
                      {item.team_name && <span>{item.team_name}</span>}
                      {item.owner_username && <span>{item.owner_username}</span>}
                      <span>{formatTime(item.updated_at)}</span>
                    </div>
                  </button>
                ))}
              </div>
              <div className="dashboard-col">
                <div className="dashboard-col-title">{t("dashboard.recentRuns")}</div>
                {dashRuns.length === 0 && <div className="muted small">{t("dashboard.empty")}</div>}
                {dashRuns.map((item) => (
                  <button
                    type="button"
                    key={item.id}
                    className="dashboard-item"
                    onClick={() => onOpen(item.project_id)}
                  >
                    <div className="dashboard-item-head">
                      <strong>{item.project_name}</strong>
                      <span className={`node-status ${item.status}`}>{statusLabel(item.status)}</span>
                    </div>
                    <div className="dashboard-item-meta">
                      {item.team_name && <span>{item.team_name}</span>}
                      {item.target_node_id && <span>{item.target_node_id}</span>}
                      <span>{formatTime(item.finished_at || item.created_at)}</span>
                    </div>
                    {item.error && <div className="dashboard-item-error">{item.error}</div>}
                  </button>
                ))}
              </div>
              <div className="dashboard-col">
                <div className="dashboard-col-title">{t("dashboard.recentModels")}</div>
                {dashModels.length === 0 && <div className="muted small">{t("dashboard.empty")}</div>}
                {dashModels.map((item) => (
                  <button
                    type="button"
                    key={item.id}
                    className="dashboard-item"
                    onClick={() => {
                      if (item.project_id) onOpen(item.project_id);
                    }}
                    disabled={!item.project_id}
                  >
                    <div className="dashboard-item-head">
                      <strong>{item.name}</strong>
                      <span className={`stage-badge stage-${item.stage || "development"}`}>
                        {t(`stage.${item.stage || "development"}`)}
                      </span>
                    </div>
                    <div className="dashboard-item-meta">
                      {item.project_name && <span>{item.project_name}</span>}
                      <span>v{item.version ?? 1}</span>
                      <span>{t(`task.${item.task}`)}</span>
                      <span>{formatTime(item.created_at)}</span>
                    </div>
                  </button>
                ))}
              </div>
            </div>
          )}
        </section>

        <section className="projects-section">
          <div className="section-heading">
            <div>
              <span className="section-kicker">{t("projects.kicker")}</span>
              <h2>{t("projects.title")} <span className="count-badge">{projects.length}</span></h2>
            </div>
            <button
              className="ghost small"
              onClick={() => {
                refreshAll().catch(() => {});
              }}
            >
              <Icon name="refresh" size={14} />
              {t("common.refresh")}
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
                  placeholder={t("projects.searchPlaceholder")}
                  aria-label={t("projects.searchAria")}
                />
              </div>
              {projectTeams.length > 1 && (
                <div className="team-filter" role="group" aria-label={t("projects.teamFilterAria")}>
                  <button
                    type="button"
                    className={teamFilter === "all" ? "active" : ""}
                    onClick={() => setTeamFilter("all")}
                  >
                    {t("projects.allTeams")}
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
                <span className="muted small">{t("projects.found", { shown: filteredProjects.length, total: projects.length })}</span>
              )}
            </div>
          )}
          {projects.length === 0 && (
            <div className="empty-projects">
              <div className="empty-projects-icon"><Icon name="workflow" size={26} /></div>
              <h3>{t("projects.emptyTitle")}</h3>
              <p className="muted">{t("projects.emptyText")}</p>
            </div>
          )}
          {projects.length > 0 && filteredProjects.length === 0 && (
            <div className="empty-projects compact-empty">
              <h3>{t("projects.noMatchTitle")}</h3>
              <p className="muted">{t("projects.noMatchText")}</p>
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
                  {p.id === "demo" && <span className="pill demo-pill">{t("projects.demo")}</span>}
                </div>
                <div className="project-meta-row">
                  {p.team_name && <span className="project-meta-pill">{p.team_name}</span>}
                  {p.owner_username && <span className="muted small">{t("projects.owner", { name: p.owner_username })}</span>}
                  {p.my_role && p.my_role !== "owner" && (
                    <span className={`role-badge role-${p.my_role}`}>
                      {roleLabel(p.my_role)}
                    </span>
                  )}
                </div>
                <div className="project-stats">
                  <span><strong>{plural("blocks", p.node_count)}</strong></span>
                  <span><strong>{plural("edges", p.edge_count)}</strong></span>
                  <span className="project-updated"><Icon name="history" size={13} /> {formatTime(p.updated_at)}</span>
                </div>
                <div className="project-card-actions">
                  <button className="primary" onClick={() => onOpen(p.id)}>
                    {t("projects.open")}
                    <Icon name="arrowRight" size={15} />
                  </button>
                  {p.my_role !== "viewer" && (
                    <button
                      className="ghost icon-button"
                      title={t("projects.duplicateTitle")}
                      aria-label={t("projects.duplicateAria", { name: p.name })}
                      onClick={() => duplicateProject(p.id, p.name)}
                    >
                      <Icon name="copy" size={16} />
                    </button>
                  )}
                  {p.my_role === "owner" && editableTeams.some((t) => t.id !== (p.team_id || "default")) && (
                    <button
                      className="ghost small"
                      title={t("projects.moveTitle")}
                      onClick={() => setMoveProject(p)}
                    >
                      {t("projects.moveButton")}
                    </button>
                  )}
                  {p.my_role === "owner" && (
                    <button
                      className="ghost icon-button delete-project"
                      title={t("projects.deleteTitle")}
                      aria-label={t("projects.deleteAria", { name: p.name })}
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
          <span>{t("projects.footerLocal")}</span>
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
      {importWarnings && (
        <div className="modal-backdrop" onClick={clearImportWarnings}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <div>
                <h3>{t("projects.importWarningsTitle")}</h3>
                <p className="modal-subtitle">{t("projects.importWarningsOpen")}</p>
              </div>
              <button
                className="ghost icon-button modal-close"
                aria-label={t("common.close")}
                onClick={clearImportWarnings}
              >
                ×
              </button>
            </div>
            <div className="box warn">
              <ul className="warning-list">
                {importWarnings.warnings.map((warning, index) => (
                  <li key={index}>{localizeWarning(lang, warning)}</li>
                ))}
              </ul>
            </div>
            <div className="modal-actions warning-actions">
              <button className="ghost" onClick={clearImportWarnings}>
                {t("common.close")}
              </button>
              <button
                className="primary"
                onClick={() => {
                  const id = importWarnings.projectId;
                  clearImportWarnings();
                  onOpen(id);
                }}
              >
                {t("projects.importWarningsOpen")}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
