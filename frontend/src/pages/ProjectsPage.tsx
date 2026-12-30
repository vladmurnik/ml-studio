import { useState } from "react";
import { ProjectSummary, formatTime } from "../api";
import { Icon, LogoMark, UserChip } from "../components/ui";
import { ThemeSwitcher } from "../theme";
import MoveProjectModal from "../components/modals/MoveProjectModal";
import { useProjectActions } from "../hooks/useProjectActions";
import { plural } from "../lib/graph";

export default function ProjectsPage({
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
  const {
    name,
    setName,
    busy,
    importing,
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
