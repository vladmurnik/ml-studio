import { useState } from "react";
import { api, errorMessage, Project, TeamInfo } from "../../api";
import { useI18n } from "../../i18n";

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
  const { t } = useI18n();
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
            <h3>{t("move.title")}</h3>
            <p className="modal-subtitle">
              {project.name}{project.team_name ? t("move.currentTeam", { team: project.team_name }) : ""}
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>×</button>
        </div>
        {error && <div className="box error">{error}</div>}
        {!targets.length ? (
          <div className="muted small">
            {t("move.noTargets")}
          </div>
        ) : (
          <>
            <label className="field">
              <span className="field-label">{t("move.targetTeam")}</span>
              <select value={teamId} onChange={(e) => setTeamId(e.target.value)}>
                {targets.map((t) => (
                  <option key={t.id} value={t.id}>{t.name}</option>
                ))}
              </select>
            </label>
            <p className="muted small">
              {t("move.hint")}
            </p>
            <div className="modal-actions">
              <button className="ghost" type="button" onClick={onClose} disabled={busy}>{t("common.cancel")}</button>
              <button className="primary" type="button" onClick={submit} disabled={busy || !teamId}>
                {busy ? t("move.busy") : t("move.submit")}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
