import { useCallback, useEffect, useState } from "react";
import { api, errorMessage, formatTime } from "../../api";

type ActivityEvent = {
  id: number;
  actor?: string | null;
  action: string;
  target?: string | null;
  detail?: string | null;
  project_id?: string | null;
  created_at: string;
};

const ACTION_LABEL: Record<string, string> = {
  "project.created": "Проект создан",
  "project.graph_updated": "Граф сохранён",
  "project.renamed": "Проект переименован",
  "project.duplicated": "Проект дублирован",
  "project.deleted": "Проект удалён",
  "project.imported": "Проект импортирован",
  "project.transferred": "Проект перенесён в другую команду",
  "project.exported_python": "Экспорт Python",
  "project.exported_json": "Экспорт JSON",
  "project.comment_added": "Добавлен комментарий",
  "project.comment_deleted": "Удалён комментарий",
  "run.started": "Запуск запущен",
  "run.cancelled": "Запуск отменён",
  "run.deleted": "Запуск удалён из истории",
  "host.remote_run": "Запуск на внешней машине",
};

const FILTERS = [
  { value: "", label: "Все события" },
  { value: "project.", label: "Изменения проекта" },
  { value: "run.", label: "Запуски" },
  { value: "host.", label: "Внешние машины" },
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
            <h3>Активность проекта</h3>
            <p className="modal-subtitle">{projectName} · изменения, запуски и экспорт участников команды</p>
          </div>
          <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>×</button>
        </div>
        <div className="activity-toolbar">
          <select value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Фильтр событий">
            {FILTERS.map((f) => (
              <option key={f.value} value={f.value}>{f.label}</option>
            ))}
          </select>
          <button className="ghost small" type="button" onClick={() => load()} disabled={loading}>
            Обновить
          </button>
        </div>
        {error && <div className="box error">{error}</div>}
        <div className="activity-list">
          {loading && <div className="muted small">Загрузка…</div>}
          {!loading && !error && !events.length && (
            <div className="muted small">Событий пока нет.</div>
          )}
          {events.map((event) => (
            <div className="activity-row" key={event.id}>
              <div className="activity-dot" aria-hidden="true" />
              <div className="activity-body">
                <div className="activity-head">
                  <span className="activity-title">{ACTION_LABEL[event.action] || event.action}</span>
                  <span className="muted small">{formatTime(event.created_at)}</span>
                </div>
                <div className="muted small">
                  {event.actor || "система"}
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
