import { useState } from "react";
import { api, errorMessage, Project, TeamInfo } from "../../api";

export default function MoveProjectModal({
  project,
  teams,
  onClose,
  onDone,
}: {
  project: { id: string; name: string; team_id?: string; team_name?: string };
  teams: TeamInfo[];
  onClose: () => void;
  onDone: () => Promise<void> | void;
}) {
  const sourceTeam = project.team_id || "default";
  const targets = teams.filter(
    (t) => t.id !== sourceTeam && (t.my_role === "owner" || t.my_role === "editor")
  );
  const [teamId, setTeamId] = useState(targets[0]?.id || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async () => {
    if (!teamId) return;
    setBusy(true);
    setError("");
    try {
      const res = await api<{ project: Project }>(`/api/projects/${project.id}/transfer`, {
        method: "POST",
        body: JSON.stringify({ team_id: teamId }),
      });
      await onDone();
      if (!res.project?.team_id) return;
      onClose();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal move-project-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>Перенести проект</h3>
            <p className="modal-subtitle">
              {project.name}{project.team_name ? ` · сейчас в команде «${project.team_name}»` : ""}
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>×</button>
        </div>
        {error && <div className="box error">{error}</div>}
        {!targets.length ? (
          <div className="muted small">
            Нет других команд, где вы можете создавать проекты. Вступите в команду с ролью редактора или владельца.
          </div>
        ) : (
          <>
            <label className="field">
              <span className="field-label">Целевая команда</span>
              <select value={teamId} onChange={(e) => setTeamId(e.target.value)}>
                {targets.map((t) => (
                  <option key={t.id} value={t.id}>{t.name}</option>
                ))}
              </select>
            </label>
            <p className="muted small">
              Подключения и сохранённые модели, на которые ссылается граф, перейдут в целевую команду
              автоматически, если их не использует другой проект исходной команды. При конфликте перенос
              будет отклонён с указанием мешающих проектов.
            </p>
            <div className="modal-actions">
              <button className="ghost" type="button" onClick={onClose} disabled={busy}>Отмена</button>
              <button className="primary" type="button" onClick={submit} disabled={busy || !teamId}>
                {busy ? "Перенос…" : "Перенести проект"}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
