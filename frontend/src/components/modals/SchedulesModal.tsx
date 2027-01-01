import { useCallback, useEffect, useMemo, useState } from "react";
import {
  createSchedule,
  deleteSchedule,
  errorMessage,
  formatTime,
  listScheduleRuns,
  listSchedules,
  runScheduleNow,
  Schedule,
  SchedulePayload,
  ScheduleRun,
  SchedulesResponse,
  updateSchedule,
} from "../../api";
import { useI18n } from "../../i18n";
import { Icon } from "../ui";

export type ScheduleTargetNode = {
  id: string;
  label?: string;
  draft?: boolean;
};

const DEFAULT_CRON = "0 9 * * *";
const DEFAULT_TIMEZONE = "UTC";
const TIMEZONE_OPTIONS = [
  "UTC",
  "Europe/Moscow",
  "Europe/London",
  "Europe/Berlin",
  "America/New_York",
  "Asia/Tokyo",
];

type HistoryState = {
  open: boolean;
  loading: boolean;
  error: string;
  runs: ScheduleRun[];
};

export default function SchedulesModal({
  projectId,
  projectRole,
  nodes = [],
  onClose,
}: {
  projectId: string;
  projectRole?: string;
  nodes?: ScheduleTargetNode[];
  onClose: () => void;
}) {
  const { t, statusLabel } = useI18n();
  const [data, setData] = useState<SchedulesResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [editingId, setEditingId] = useState("");
  const [cron, setCron] = useState(DEFAULT_CRON);
  const [timezone, setTimezone] = useState(DEFAULT_TIMEZONE);
  const [targetNodeId, setTargetNodeId] = useState("");
  const [refreshSources, setRefreshSources] = useState(false);
  const [enabled, setEnabled] = useState(true);
  const [formBusy, setFormBusy] = useState(false);
  const [actionId, setActionId] = useState("");
  const [runningId, setRunningId] = useState("");
  const [histories, setHistories] = useState<Record<string, HistoryState>>({});

  const load = useCallback(
    async (showSpinner = true) => {
      if (showSpinner) setLoading(true);
      try {
        const res = await listSchedules(projectId);
        setData(res);
        setLoadError("");
      } catch (e) {
        setLoadError(errorMessage(e));
      } finally {
        setLoading(false);
      }
    },
    [projectId]
  );

  useEffect(() => {
    load(true);
  }, [load]);

  const resetForm = useCallback(() => {
    setEditingId("");
    setCron(DEFAULT_CRON);
    setTimezone(DEFAULT_TIMEZONE);
    setTargetNodeId("");
    setRefreshSources(false);
    setEnabled(true);
  }, []);

  const role = useMemo(() => {
    const fromSchedules = data?.schedules.find((s) => s.my_role)?.my_role;
    return fromSchedules || projectRole || "viewer";
  }, [data, projectRole]);
  const readOnly = role === "viewer";

  const availableNodes = useMemo(() => nodes.filter((n) => !n.draft), [nodes]);
  const selectNodes = useMemo(() => {
    const list = [...availableNodes];
    if (targetNodeId && !list.some((n) => n.id === targetNodeId)) {
      list.push({ id: targetNodeId, label: targetNodeId });
    }
    return list;
  }, [availableNodes, targetNodeId]);
  const nodeLabel = (id?: string | null) => {
    if (!id) return t("schedules.allNodes");
    const node = availableNodes.find((item) => item.id === id);
    return node?.label && node.label !== id ? `${node.label} · ${id}` : id;
  };

  const loadRuns = async (scheduleId: string) => {
    setHistories((prev) => ({
      ...prev,
      [scheduleId]: {
        open: true,
        loading: true,
        error: "",
        runs: prev[scheduleId]?.runs || [],
      },
    }));
    try {
      const runs = await listScheduleRuns(scheduleId, 50);
      setHistories((prev) => ({
        ...prev,
        [scheduleId]: { open: true, loading: false, error: "", runs },
      }));
    } catch (e) {
      setHistories((prev) => ({
        ...prev,
        [scheduleId]: {
          open: true,
          loading: false,
          error: errorMessage(e),
          runs: prev[scheduleId]?.runs || [],
        },
      }));
    }
  };

  const toggleHistory = (scheduleId: string) => {
    if (histories[scheduleId]?.open) {
      setHistories((prev) => ({
        ...prev,
        [scheduleId]: { ...prev[scheduleId], open: false },
      }));
      return;
    }
    loadRuns(scheduleId);
  };

  const startEdit = (schedule: Schedule) => {
    setError("");
    setNotice("");
    setEditingId(schedule.id);
    setCron(schedule.cron);
    setTimezone(schedule.timezone || DEFAULT_TIMEZONE);
    setTargetNodeId(schedule.target_node_id || "");
    setRefreshSources(Boolean(schedule.refresh_sources));
    setEnabled(Boolean(schedule.enabled));
  };

  const submitForm = async (e: React.FormEvent) => {
    e.preventDefault();
    if (readOnly) return;
    setError("");
    setNotice("");
    const cronValue = cron.trim();
    if (!cronValue) {
      setError(t("schedules.cronRequired"));
      return;
    }
    const payload: SchedulePayload = {
      cron: cronValue,
      timezone: timezone.trim() || DEFAULT_TIMEZONE,
      target_node_id: targetNodeId || null,
      refresh_sources: refreshSources,
      enabled,
    };
    setFormBusy(true);
    try {
      if (editingId) {
        await updateSchedule(editingId, payload);
        setNotice(t("schedules.updated"));
      } else {
        await createSchedule(projectId, payload);
        setNotice(t("schedules.created"));
      }
      resetForm();
      await load(false);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setFormBusy(false);
    }
  };

  const toggleEnabled = async (schedule: Schedule, next: boolean) => {
    if (readOnly) return;
    setError("");
    setNotice("");
    setActionId(schedule.id);
    try {
      await updateSchedule(schedule.id, { enabled: next });
      await load(false);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setActionId("");
    }
  };

  const runNow = async (schedule: Schedule) => {
    if (readOnly) return;
    setError("");
    setNotice("");
    setActionId(schedule.id);
    setRunningId(schedule.id);
    try {
      const run = await runScheduleNow(schedule.id);
      setNotice(`${t("schedules.runStarted", { id: run.id })} · ${statusLabel(run.status)}`);
      await load(false);
      if (histories[schedule.id]?.open) {
        loadRuns(schedule.id);
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setActionId("");
      setRunningId("");
    }
  };

  const removeSchedule = async (schedule: Schedule) => {
    if (readOnly) return;
    if (!window.confirm(t("schedules.deleteConfirm", { cron: schedule.cron }))) return;
    setError("");
    setNotice("");
    setActionId(schedule.id);
    try {
      await deleteSchedule(schedule.id);
      setNotice(t("schedules.deleted"));
      if (editingId === schedule.id) resetForm();
      setHistories((prev) => {
        const next = { ...prev };
        delete next[schedule.id];
        return next;
      });
      await load(false);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setActionId("");
    }
  };

  const schedules = data?.schedules || [];
  const schedulerDown = Boolean(data && (!data.scheduler_alive || data.warning));

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal schedules-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{t("schedules.title")}</h3>
            <p className="modal-subtitle">{t("schedules.subtitle")}</p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>
            <Icon name="close" size={16} />
          </button>
        </div>

        {schedulerDown && (
          <div className="box warn scheduler-warning">
            <Icon name="alert" size={15} />
            <span>{t("schedules.schedulerDown")}</span>
          </div>
        )}

        {(error || loadError) && <div className="box error">{error || loadError}</div>}
        {notice && <div className="box ok">{notice}</div>}

        {readOnly ? (
          <div className="box warn">{t("schedules.viewerHint")}</div>
        ) : (
          <form className="schedule-form" onSubmit={submitForm}>
            <div className="schedule-form-title">
              {editingId ? t("schedules.editTitle") : t("schedules.createTitle")}
            </div>
            <div className="form-grid">
              <label className="field">
                <span className="field-label">{t("schedules.cron")}</span>
                <input
                  className="mono"
                  value={cron}
                  disabled={formBusy}
                  placeholder={t("schedules.cronPlaceholder")}
                  onChange={(e) => setCron(e.target.value)}
                />
              </label>
              <label className="field">
                <span className="field-label">{t("schedules.timezone")}</span>
                <input
                  list="schedule-timezones"
                  value={timezone}
                  disabled={formBusy}
                  placeholder={t("schedules.timezonePlaceholder")}
                  onChange={(e) => setTimezone(e.target.value)}
                />
                <datalist id="schedule-timezones">
                  {TIMEZONE_OPTIONS.map((zone) => (
                    <option key={zone} value={zone} />
                  ))}
                </datalist>
              </label>
              <label className="field">
                <span className="field-label">{t("schedules.targetNode")}</span>
                <select
                  value={targetNodeId}
                  disabled={formBusy}
                  onChange={(e) => setTargetNodeId(e.target.value)}
                >
                  <option value="">{t("schedules.allNodes")}</option>
                  {selectNodes.map((node) => (
                    <option key={node.id} value={node.id}>
                      {nodeLabel(node.id)}
                    </option>
                  ))}
                </select>
              </label>
              <div className="field schedule-form-checks">
                <label className="check-label">
                  <input
                    type="checkbox"
                    checked={refreshSources}
                    disabled={formBusy}
                    onChange={(e) => setRefreshSources(e.target.checked)}
                  />
                  {t("schedules.refreshSources")}
                </label>
                <label className="check-label">
                  <input
                    type="checkbox"
                    checked={enabled}
                    disabled={formBusy}
                    onChange={(e) => setEnabled(e.target.checked)}
                  />
                  {t("schedules.enabled")}
                </label>
              </div>
            </div>
            <div className="modal-actions">
              {editingId && (
                <button
                  type="button"
                  className="ghost"
                  disabled={formBusy}
                  onClick={() => {
                    resetForm();
                    setError("");
                  }}
                >
                  {t("common.cancel")}
                </button>
              )}
              <button type="submit" className="primary" disabled={formBusy}>
                {editingId ? t("schedules.save") : t("schedules.create")}
              </button>
            </div>
          </form>
        )}

        <div className="datasets-toolbar">
          <div className="section-title">{t("schedules.title")}</div>
          <button
            type="button"
            className="ghost small"
            onClick={() => load(false)}
            disabled={loading}
          >
            <Icon name="refresh" size={14} />
            {t("common.refresh")}
          </button>
        </div>

        {loading && !data && <div className="muted small">{t("common.loading")}</div>}
        {!loading && data && !schedules.length && (
          <div className="muted small dataset-empty">{t("schedules.empty")}</div>
        )}

        <div className="schedule-list">
          {schedules.map((schedule) => {
            const busy = actionId === schedule.id;
            const history = histories[schedule.id];
            return (
              <div
                key={schedule.id}
                className={`schedule-card ${editingId === schedule.id ? "selected" : ""}`}
              >
                <div className="schedule-card-head">
                  <div className="schedule-badges">
                    <strong className="mono schedule-cron">{schedule.cron}</strong>
                    <span className="pill">{schedule.timezone}</span>
                    <span className="pill" title={schedule.target_node_id || ""}>
                      {nodeLabel(schedule.target_node_id)}
                    </span>
                    {schedule.refresh_sources && (
                      <span className="pill">{t("schedules.refreshSourcesBadge")}</span>
                    )}
                  </div>
                  <label className="check-label">
                    <input
                      type="checkbox"
                      checked={schedule.enabled}
                      disabled={readOnly || busy}
                      onChange={(e) => toggleEnabled(schedule, e.target.checked)}
                    />
                    {t("schedules.enabled")}
                  </label>
                </div>

                <div className="job-meta-grid">
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("schedules.colNextRun")}</span>
                    <span>{schedule.next_run_at ? formatTime(schedule.next_run_at) : "—"}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("schedules.colLastRun")}</span>
                    <span className="mono">{schedule.last_run_id || "—"}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("schedules.colUpdated")}</span>
                    <span>{formatTime(schedule.updated_at)}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("schedules.colCreated")}</span>
                    <span>{formatTime(schedule.created_at)}</span>
                  </div>
                </div>

                <div className="schedule-actions">
                  <button
                    type="button"
                    className="ghost small"
                    disabled={readOnly || busy}
                    onClick={() => runNow(schedule)}
                  >
                    <Icon name="play" size={13} />
                    {runningId === schedule.id ? t("schedules.running") : t("schedules.runNow")}
                  </button>
                  <button
                    type="button"
                    className="ghost small"
                    disabled={readOnly || busy}
                    onClick={() => startEdit(schedule)}
                  >
                    <Icon name="pencil" size={13} />
                    {t("common.edit")}
                  </button>
                  <button
                    type="button"
                    className="ghost small"
                    disabled={busy}
                    onClick={() => toggleHistory(schedule.id)}
                  >
                    <Icon name="history" size={13} />
                    {t("schedules.history")}
                  </button>
                  <button
                    type="button"
                    className="ghost small danger-text"
                    disabled={readOnly || busy}
                    onClick={() => removeSchedule(schedule)}
                  >
                    <Icon name="trash" size={13} />
                    {t("common.delete")}
                  </button>
                </div>

                {history?.open && (
                  <div className="schedule-history">
                    <div className="schedule-history-head">
                      <span className="section-title">{t("schedules.history")}</span>
                      <button
                        type="button"
                        className="ghost small"
                        disabled={history.loading}
                        onClick={() => loadRuns(schedule.id)}
                      >
                        <Icon name="refresh" size={13} />
                        {t("common.refresh")}
                      </button>
                    </div>
                    {history.loading && !history.runs.length && (
                      <div className="muted small">{t("schedules.historyLoading")}</div>
                    )}
                    {history.error && <div className="box error">{history.error}</div>}
                    {!history.loading && !history.error && !history.runs.length && (
                      <div className="muted small">{t("schedules.historyEmpty")}</div>
                    )}
                    <div className="schedule-history-list">
                      {history.runs.map((run) => {
                        const nodeSummary = Object.entries(run.nodes || {})
                          .map(([nodeId, node]) => `${nodeId}: ${statusLabel(node.status || "")}`)
                          .join(", ");
                        return (
                          <div className="history-run-card" key={run.id}>
                            <div className="history-run-head">
                              <strong className="mono">{run.id}</strong>
                              <span className={`node-status ${run.status}`}>{statusLabel(run.status)}</span>
                              <span className="muted small">{formatTime(run.created_at)}</span>
                            </div>
                            <div className="job-meta-grid">
                              <div className="job-meta-item">
                                <span className="job-meta-label">{t("schedules.colStarted")}</span>
                                <span>{formatTime(run.started_at)}</span>
                              </div>
                              <div className="job-meta-item">
                                <span className="job-meta-label">{t("schedules.colFinished")}</span>
                                <span>{formatTime(run.finished_at)}</span>
                              </div>
                              <div className="job-meta-item">
                                <span className="job-meta-label">{t("schedules.colTarget")}</span>
                                <span>{nodeLabel(run.target_node_id)}</span>
                              </div>
                            </div>
                            {run.error && <div className="box error">{run.error}</div>}
                            {nodeSummary && (
                              <div className="muted small">
                                {t("schedules.nodesStatus", { summary: nodeSummary })}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
