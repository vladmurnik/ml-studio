import { useCallback, useEffect, useState } from "react";
import { api, errorMessage, formatTime } from "../../api";
import { useI18n } from "../../i18n";

type ActivityEvent = {
  id: number;
  actor?: string | null;
  action: string;
  target?: string | null;
  detail?: string | null;
  project_id?: string | null;
  created_at: string;
};

const FILTERS = [
  { value: "", key: "activity.filterAll" },
  { value: "project.", key: "activity.filterProject" },
  { value: "run.", key: "activity.filterRun" },
  { value: "host.", key: "activity.filterHost" },
];

export default function ActivityModal({
  projectId,
  projectName,
  onClose,
}: {
  projectId: string;
  projectName: string;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const [events, setEvents] = useState<ActivityEvent[]>([]);
  const [filter, setFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      const params = new URLSearchParams({ limit: "100" });
      if (filter) params.set("action", filter);
      setEvents(await api<ActivityEvent[]>(`/api/projects/${projectId}/activity?${params.toString()}`));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [projectId, filter]);

  useEffect(() => {
    setLoading(true);
    load();
  }, [load]);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal activity-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{t("activity.title")}</h3>
            <p className="modal-subtitle">{t("activity.subtitle", { project: projectName })}</p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>×</button>
        </div>
        <div className="activity-toolbar">
          <select value={filter} onChange={(e) => setFilter(e.target.value)} aria-label={t("activity.filterAria")}>
            {FILTERS.map((f) => (
              <option key={f.value} value={f.value}>{t(f.key)}</option>
            ))}
          </select>
          <button className="ghost small" type="button" onClick={() => load()} disabled={loading}>
            {t("common.refresh")}
          </button>
        </div>
        {error && <div className="box error">{error}</div>}
        <div className="activity-list">
          {loading && <div className="muted small">{t("common.loading")}</div>}
          {!loading && !error && !events.length && (
            <div className="muted small">{t("activity.empty")}</div>
          )}
          {events.map((event) => (
            <div className="activity-row" key={event.id}>
              <div className="activity-dot" aria-hidden="true" />
              <div className="activity-body">
                <div className="activity-head">
                  <span className="activity-title">
                    {t(`activity.action.${event.action}`) === `activity.action.${event.action}`
                      ? event.action
                      : t(`activity.action.${event.action}`)}
                  </span>
                  <span className="muted small">{formatTime(event.created_at)}</span>
                </div>
                <div className="muted small">
                  {event.actor || t("activity.system")}
                  {event.detail ? ` · ${event.detail}` : ""}
                </div>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
