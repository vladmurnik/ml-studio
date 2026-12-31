import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  BatchJob,
  BatchJobCreatePayload,
  BatchJobErrorItem,
  BatchJobPatch,
  BatchJobRun,
  Connection as DbConnection,
  createBatchJob,
  DatasetInfo,
  deleteBatchJob,
  errorMessage,
  formatTime,
  listBatchJobRuns,
  listBatchJobs,
  listDatasets,
  runBatchJobNow,
  SavedModel,
  TeamInfo,
  updateBatchJob,
} from "../../api";
import { useI18n } from "../../i18n";
import { Icon } from "../ui";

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
  runs: BatchJobRun[];
};

function normalizeErrorItem(raw: unknown): BatchJobErrorItem {
  if (raw && typeof raw === "object") return raw as BatchJobErrorItem;
  return { message: String(raw) };
}

function ErrorsTable({ errors, limit = 5 }: { errors: BatchJobErrorItem[]; limit?: number }) {
  const { t } = useI18n();
  if (!errors?.length) return null;
  const items = errors.map(normalizeErrorItem);
  const shown = items.slice(0, limit);
  return (
    <div className="job-errors">
      <div className="section-title">{t("batchJobs.errorDetails")}</div>
      <div className="job-errors-wrap">
        <table className="job-errors-table">
          <thead>
            <tr>
              <th>{t("batchJobs.errorRow")}</th>
              <th>{t("batchJobs.errorFeature")}</th>
              <th>{t("batchJobs.errorMessage")}</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((item, index) => (
              <tr key={index}>
                <td>{item.row ?? "—"}</td>
                <td>{item.feature ?? "—"}</td>
                <td>
                  {typeof item.message === "string" && item.message
                    ? item.message
                    : JSON.stringify(item)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {items.length > shown.length && (
        <div className="muted small">
          {t("batchJobs.errorMore", { shown: shown.length, total: items.length })}
        </div>
      )}
    </div>
  );
}

export default function BatchJobsModal({
  onClose,
  onChanged,
}: {
  onClose: () => void;
  onChanged?: () => void;
}) {
  const { t, statusLabel } = useI18n();
  const [jobs, setJobs] = useState<BatchJob[]>([]);
  const [models, setModels] = useState<SavedModel[]>([]);
  const [datasets, setDatasets] = useState<DatasetInfo[]>([]);
  const [connections, setConnections] = useState<DbConnection[]>([]);
  const [teams, setTeams] = useState<TeamInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [editingId, setEditingId] = useState("");
  const [modelId, setModelId] = useState("");
  const [datasetId, setDatasetId] = useState("");
  const [outputName, setOutputName] = useState("");
  const [cron, setCron] = useState("");
  const [timezone, setTimezone] = useState(DEFAULT_TIMEZONE);
  const [enabled, setEnabled] = useState(true);
  const [targetConnectionId, setTargetConnectionId] = useState("");
  const [targetTable, setTargetTable] = useState("");
  const [formBusy, setFormBusy] = useState(false);
  const [actionId, setActionId] = useState("");
  const [runningId, setRunningId] = useState("");
  const [report, setReport] = useState<{ jobId: string; report: BatchJobRun } | null>(null);
  const [histories, setHistories] = useState<Record<string, HistoryState>>({});

  const load = useCallback(async (showSpinner = true) => {
    if (showSpinner) setLoading(true);
    try {
      const [jobList, modelList, datasetList, connList] = await Promise.all([
        listBatchJobs(),
        api<SavedModel[]>("/api/models"),
        listDatasets(),
        api<DbConnection[]>("/api/connections"),
      ]);
      const teamList = await api<TeamInfo[]>("/api/teams").catch(() => [] as TeamInfo[]);
      setJobs(jobList);
      setModels(modelList);
      setDatasets(datasetList);
      setConnections(connList);
      setTeams(teamList);
      setLoadError("");
      setModelId((current) => (current && !modelList.some((m) => m.id === current) ? "" : current));
      setDatasetId((current) => (current && !datasetList.some((d) => d.id === current) ? "" : current));
      setTargetConnectionId((current) =>
        current && !connList.some((c) => c.id === current) ? "" : current
      );
    } catch (e) {
      setLoadError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load(true);
  }, [load]);

  const editableTeamIds = useMemo(
    () =>
      new Set(
        teams
          .filter((team) => team.my_role === "owner" || team.my_role === "editor")
          .map((team) => team.id)
      ),
    [teams]
  );
  const knownTeams = teams.length > 0;
  const canCreate = !knownTeams || editableTeamIds.size > 0;
  const creatableModels = useMemo(
    () =>
      models.filter(
        (model) => !knownTeams || editableTeamIds.has(model.team_id || "default")
      ),
    [models, knownTeams, editableTeamIds]
  );

  const editingJob = editingId ? jobs.find((job) => job.id === editingId) : undefined;
  const selectedModel = models.find((model) => model.id === modelId);
  const formTeam = editingJob?.team_id || selectedModel?.team_id || "";
  const datasetOptions = useMemo(() => {
    if (selectedModel) {
      const team = selectedModel.team_id || "default";
      return datasets.filter((dataset) => (dataset.team_id || "default") === team);
    }
    if (editingId) return datasets;
    return datasets.filter(
      (dataset) => !knownTeams || editableTeamIds.has(dataset.team_id || "default")
    );
  }, [datasets, selectedModel, editingId, knownTeams, editableTeamIds]);
  const connectionOptions = useMemo(
    () =>
      connections.filter(
        (conn) => !formTeam || (conn.team_id || "default") === formTeam
      ),
    [connections, formTeam]
  );

  const resetForm = useCallback(() => {
    setEditingId("");
    setModelId("");
    setDatasetId("");
    setOutputName("");
    setCron("");
    setTimezone(DEFAULT_TIMEZONE);
    setEnabled(true);
    setTargetConnectionId("");
    setTargetTable("");
  }, []);

  const modelName = (id: string) => models.find((model) => model.id === id)?.name || id;
  const datasetName = (id?: string | null) =>
    id ? datasets.find((dataset) => dataset.id === id)?.name || id : "";
  const connectionName = (id?: string | null) =>
    id ? connections.find((conn) => conn.id === id)?.name || id : "";
  const targetLabel = (connectionId?: string | null, table?: string | null) => {
    if (!table) return "—";
    const connection = connectionId ? connectionName(connectionId) : "";
    return connection ? `${connection} · ${table}` : table;
  };
  const triggeredLabel = (value?: string | null) => {
    if (!value) return "—";
    if (value === "manual") return t("batchJobs.triggerManual");
    if (value === "scheduler") return t("batchJobs.triggerScheduler");
    return value;
  };
  const canManage = (job: BatchJob) => (job.my_role || "owner") !== "viewer";
  const durationLabel = (value?: number | null) =>
    value === null || value === undefined
      ? "—"
      : t("batchJobs.durationMs", { value: Math.round(value) });

  const loadRuns = async (jobId: string) => {
    setHistories((prev) => ({
      ...prev,
      [jobId]: {
        open: true,
        loading: true,
        error: "",
        runs: prev[jobId]?.runs || [],
      },
    }));
    try {
      const runs = await listBatchJobRuns(jobId, 50);
      setHistories((prev) => ({
        ...prev,
        [jobId]: { open: true, loading: false, error: "", runs },
      }));
    } catch (e) {
      setHistories((prev) => ({
        ...prev,
        [jobId]: {
          open: true,
          loading: false,
          error: errorMessage(e),
          runs: prev[jobId]?.runs || [],
        },
      }));
    }
  };

  const toggleHistory = (jobId: string) => {
    if (histories[jobId]?.open) {
      setHistories((prev) => ({
        ...prev,
        [jobId]: { ...prev[jobId], open: false },
      }));
      return;
    }
    loadRuns(jobId);
  };

  const startEdit = (job: BatchJob) => {
    setError("");
    setNotice("");
    setEditingId(job.id);
    setModelId(job.model_id);
    setDatasetId(job.dataset_id);
    setOutputName(job.name || job.output_name || "");
    setCron(job.cron || "");
    setTimezone(job.timezone || DEFAULT_TIMEZONE);
    setEnabled(Boolean(job.enabled));
    setTargetConnectionId(job.target_connection_id || "");
    setTargetTable(job.target_table || "");
  };

  const submitForm = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setNotice("");
    if (!editingId) {
      if (!modelId) {
        setError(t("batchJobs.modelRequired"));
        return;
      }
      if (!datasetId) {
        setError(t("batchJobs.datasetRequired"));
        return;
      }
    }
    const table = targetTable.trim();
    if (Boolean(targetConnectionId) !== Boolean(table)) {
      setError(t("batchJobs.targetPairError"));
      return;
    }
    const timezoneValue = timezone.trim() || DEFAULT_TIMEZONE;
    const cronValue = cron.trim() || null;
    setFormBusy(true);
    try {
      if (editingId) {
        const payload: BatchJobPatch = {
          output_name: outputName.trim() || null,
          cron: cronValue,
          timezone: timezoneValue,
          enabled,
          target_connection_id: targetConnectionId || null,
          target_table: table || null,
        };
        await updateBatchJob(editingId, payload);
        setNotice(t("batchJobs.updated"));
      } else {
        const payload: BatchJobCreatePayload = {
          model_id: modelId,
          dataset_id: datasetId,
          output_name: outputName.trim() || null,
          cron: cronValue,
          timezone: timezoneValue,
          enabled,
          target_connection_id: targetConnectionId || null,
          target_table: table || null,
        };
        await createBatchJob(payload);
        setNotice(t("batchJobs.created"));
      }
      resetForm();
      await load(false);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setFormBusy(false);
    }
  };

  const toggleEnabled = async (job: BatchJob, next: boolean) => {
    if (!canManage(job)) return;
    setError("");
    setNotice("");
    setActionId(job.id);
    try {
      await updateBatchJob(job.id, { enabled: next });
      await load(false);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setActionId("");
    }
  };

  const runNow = async (job: BatchJob) => {
    if (!canManage(job)) return;
    setError("");
    setNotice("");
    setActionId(job.id);
    setRunningId(job.id);
    try {
      const result = await runBatchJobNow(job.id);
      setReport({ jobId: job.id, report: result });
      if (result.status === "success") {
        setNotice(
          t("batchJobs.runSuccess", {
            rows: result.rows_processed ?? 0,
            errors: result.error_count ?? 0,
            duration: Math.round(result.duration_ms ?? 0),
          })
        );
      } else {
        setError(result.error || t("batchJobs.runFailed"));
      }
      await load(false);
      onChanged?.();
      if (histories[job.id]?.open) loadRuns(job.id);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setActionId("");
      setRunningId("");
    }
  };

  const removeJob = async (job: BatchJob) => {
    if (!canManage(job)) return;
    const label = job.name || job.output_name || job.id;
    if (!window.confirm(t("batchJobs.deleteConfirm", { name: label }))) return;
    setError("");
    setNotice("");
    setActionId(job.id);
    try {
      await deleteBatchJob(job.id);
      setNotice(t("batchJobs.deleted"));
      if (editingId === job.id) resetForm();
      if (report?.jobId === job.id) setReport(null);
      setHistories((prev) => {
        const next = { ...prev };
        delete next[job.id];
        return next;
      });
      await load(false);
      onChanged?.();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setActionId("");
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal batch-jobs-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{t("batchJobs.title")}</h3>
            <p className="modal-subtitle">{t("batchJobs.subtitle")}</p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>
            <Icon name="close" size={16} />
          </button>
        </div>

        {(error || loadError) && <div className="box error">{error || loadError}</div>}
        {notice && <div className="box ok">{notice}</div>}

        {!canCreate ? (
          <div className="box warn">{t("batchJobs.viewerHint")}</div>
        ) : (
          <form className="batch-job-form" onSubmit={submitForm}>
            <div className="schedule-form-title">
              {editingId ? t("batchJobs.editTitle") : t("batchJobs.createTitle")}
            </div>
            <div className="form-grid">
              {editingId ? (
                <>
                  <label className="field">
                    <span className="field-label">{t("batchJobs.model")}</span>
                    <input value={modelName(modelId)} disabled readOnly />
                  </label>
                  <label className="field">
                    <span className="field-label">{t("batchJobs.dataset")}</span>
                    <input value={datasetName(datasetId)} disabled readOnly />
                  </label>
                </>
              ) : (
                <>
                  <label className="field">
                    <span className="field-label">{t("batchJobs.model")}</span>
                    <select
                      value={modelId}
                      disabled={formBusy}
                      onChange={(e) => {
                        const nextId = e.target.value;
                        setModelId(nextId);
                        const nextModel = models.find((m) => m.id === nextId);
                        const nextTeam = nextModel?.team_id || "default";
                        const currentDataset = datasets.find((d) => d.id === datasetId);
                        if (currentDataset && (currentDataset.team_id || "default") !== nextTeam) {
                          setDatasetId("");
                        }
                        const currentConn = connections.find((c) => c.id === targetConnectionId);
                        if (currentConn && (currentConn.team_id || "default") !== nextTeam) {
                          setTargetConnectionId("");
                        }
                      }}
                    >
                      <option value="">
                        {creatableModels.length ? t("batchJobs.selectModel") : t("batchJobs.noModels")}
                      </option>
                      {creatableModels.map((model) => (
                        <option key={model.id} value={model.id}>
                          {model.name}
                          {model.team_name ? ` · ${model.team_name}` : ""}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field">
                    <span className="field-label">{t("batchJobs.dataset")}</span>
                    <select
                      value={datasetId}
                      disabled={formBusy}
                      onChange={(e) => setDatasetId(e.target.value)}
                    >
                      <option value="">
                        {datasetOptions.length ? t("batchJobs.selectDataset") : t("batchJobs.noDatasets")}
                      </option>
                      {datasetOptions.map((dataset) => (
                        <option key={dataset.id} value={dataset.id}>
                          {dataset.name || dataset.id}
                          {dataset.team_name ? ` · ${dataset.team_name}` : ""}
                        </option>
                      ))}
                    </select>
                  </label>
                </>
              )}
              <label className="field">
                <span className="field-label">{t("batchJobs.outputName")}</span>
                <input
                  value={outputName}
                  disabled={formBusy}
                  placeholder={t("batchJobs.outputNamePlaceholder")}
                  onChange={(e) => setOutputName(e.target.value)}
                />
              </label>
              <label className="field">
                <span className="field-label">{t("batchJobs.cron")}</span>
                <input
                  className="mono"
                  value={cron}
                  disabled={formBusy}
                  placeholder="0 9 * * *"
                  onChange={(e) => setCron(e.target.value)}
                />
                <span className="muted small">{t("batchJobs.cronHint")}</span>
              </label>
              <label className="field">
                <span className="field-label">{t("batchJobs.timezone")}</span>
                <input
                  list="batch-job-timezones"
                  value={timezone}
                  disabled={formBusy}
                  placeholder={DEFAULT_TIMEZONE}
                  onChange={(e) => setTimezone(e.target.value)}
                />
                <datalist id="batch-job-timezones">
                  {TIMEZONE_OPTIONS.map((zone) => (
                    <option key={zone} value={zone} />
                  ))}
                </datalist>
              </label>
              <label className="field">
                <span className="field-label">{t("batchJobs.targetConnection")}</span>
                <select
                  value={targetConnectionId}
                  disabled={formBusy}
                  onChange={(e) => setTargetConnectionId(e.target.value)}
                >
                  <option value="">{t("batchJobs.targetNone")}</option>
                  {connectionOptions.map((conn) => (
                    <option key={conn.id} value={conn.id}>
                      {conn.name}
                      {conn.kind ? ` (${conn.kind})` : ""}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span className="field-label">{t("batchJobs.targetTable")}</span>
                <input
                  className="mono"
                  value={targetTable}
                  disabled={formBusy}
                  placeholder={t("batchJobs.targetTablePlaceholder")}
                  onChange={(e) => setTargetTable(e.target.value)}
                />
              </label>
              <div className="field schedule-form-checks">
                <label className="check-label">
                  <input
                    type="checkbox"
                    checked={enabled}
                    disabled={formBusy}
                    onChange={(e) => setEnabled(e.target.checked)}
                  />
                  {t("batchJobs.enabled")}
                </label>
              </div>
            </div>
            {editingId && (
              <div className="muted small batch-job-form-hint">{t("batchJobs.readOnlyModel")}</div>
            )}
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
                {editingId ? t("batchJobs.save") : t("batchJobs.create")}
              </button>
            </div>
          </form>
        )}

        {report && (
          <div className={`batch-job-report ${report.report.status === "failed" ? "failed" : ""}`}>
            <div className="schedule-history-head">
              <div className="schedule-badges">
                <span className="section-title">{t("batchJobs.runReportTitle")}</span>
                <span className={`node-status ${report.report.status}`}>
                  {statusLabel(report.report.status)}
                </span>
                <span className="muted small mono">{report.report.id}</span>
              </div>
              <button type="button" className="ghost small" onClick={() => setReport(null)}>
                <Icon name="close" size={13} />
                {t("common.close")}
              </button>
            </div>
            <div className="job-meta-grid">
              <div className="job-meta-item">
                <span className="job-meta-label">{t("batchJobs.rowsProcessed")}</span>
                <span>{report.report.rows_processed ?? 0}</span>
              </div>
              <div className="job-meta-item">
                <span className="job-meta-label">{t("batchJobs.errorCount")}</span>
                <span>{report.report.error_count ?? 0}</span>
              </div>
              <div className="job-meta-item">
                <span className="job-meta-label">{t("batchJobs.duration")}</span>
                <span>{durationLabel(report.report.duration_ms)}</span>
              </div>
              <div className="job-meta-item">
                <span className="job-meta-label">{t("batchJobs.resultDataset")}</span>
                <span className="mono">{report.report.result_dataset_id || "—"}</span>
              </div>
              <div className="job-meta-item">
                <span className="job-meta-label">{t("batchJobs.colTarget")}</span>
                <span>{targetLabel(report.report.target_connection_id, report.report.target_table)}</span>
              </div>
            </div>
            {report.report.error && <div className="box error">{report.report.error}</div>}
            <ErrorsTable errors={report.report.errors || []} limit={20} />
          </div>
        )}

        <div className="datasets-toolbar">
          <div className="section-title">{t("batchJobs.title")}</div>
          <button type="button" className="ghost small" onClick={() => load(false)} disabled={loading}>
            <Icon name="refresh" size={14} />
            {t("common.refresh")}
          </button>
        </div>

        {loading && !jobs.length && <div className="muted small">{t("common.loading")}</div>}
        {!loading && !loadError && !jobs.length && (
          <div className="muted small dataset-empty">{t("batchJobs.empty")}</div>
        )}

        <div className="batch-job-list">
          {jobs.map((job) => {
            const busy = actionId === job.id;
            const allowed = canManage(job);
            const history = histories[job.id];
            return (
              <div
                key={job.id}
                className={`batch-job-card ${editingId === job.id ? "selected" : ""}`}
              >
                <div className="batch-job-head">
                  <div className="batch-job-title">
                    <strong>{job.name || job.output_name || job.id}</strong>
                    <span className="muted small mono">{job.id}</span>
                  </div>
                  <div className="schedule-badges">
                    <span className={`node-status ${job.status}`}>{statusLabel(job.status)}</span>
                    <span className="pill">{job.team_name || job.team_id}</span>
                    <label className="check-label">
                      <input
                        type="checkbox"
                        checked={job.enabled}
                        disabled={!allowed || busy}
                        onChange={(e) => toggleEnabled(job, e.target.checked)}
                      />
                      {t("batchJobs.enabled")}
                    </label>
                  </div>
                </div>

                <div className="job-meta-grid">
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.colModel")}</span>
                    <span title={job.model_id}>{modelName(job.model_id)}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.colDataset")}</span>
                    <span title={job.dataset_id}>{datasetName(job.dataset_id)}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.colTeam")}</span>
                    <span>{job.team_name || job.team_id}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.colSchedule")}</span>
                    <span className="mono">
                      {job.cron ? `${job.cron} · ${job.timezone}` : t("batchJobs.manualOnly")}
                    </span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.colNextRun")}</span>
                    <span>{job.next_run_at ? formatTime(job.next_run_at) : "—"}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.colLastRun")}</span>
                    <span>{job.last_run_at ? formatTime(job.last_run_at) : "—"}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.rowsProcessed")}</span>
                    <span>{job.rows_processed ?? 0}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.errorCount")}</span>
                    <span>{job.error_count ?? 0}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.duration")}</span>
                    <span>{durationLabel(job.duration_ms)}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.colTarget")}</span>
                    <span>{targetLabel(job.target_connection_id, job.target_table)}</span>
                  </div>
                  <div className="job-meta-item">
                    <span className="job-meta-label">{t("batchJobs.colResult")}</span>
                    <span className="mono" title={job.result_dataset_id || ""}>
                      {job.result_dataset_id ? datasetName(job.result_dataset_id) : "—"}
                    </span>
                  </div>
                </div>

                {job.error && <div className="box error">{job.error}</div>}
                {Array.isArray(job.errors) && job.errors.length > 0 && (
                  <ErrorsTable errors={job.errors} limit={5} />
                )}

                <div className="schedule-actions">
                  <button
                    type="button"
                    className="ghost small"
                    disabled={!allowed || busy}
                    onClick={() => runNow(job)}
                  >
                    <Icon name="play" size={13} />
                    {runningId === job.id ? t("batchJobs.running") : t("batchJobs.runNow")}
                  </button>
                  <button
                    type="button"
                    className="ghost small"
                    disabled={!allowed || busy}
                    onClick={() => startEdit(job)}
                  >
                    <Icon name="pencil" size={13} />
                    {t("common.edit")}
                  </button>
                  <button
                    type="button"
                    className="ghost small"
                    disabled={busy}
                    onClick={() => toggleHistory(job.id)}
                  >
                    <Icon name="history" size={13} />
                    {t("batchJobs.history")}
                  </button>
                  <button
                    type="button"
                    className="ghost small danger-text"
                    disabled={!allowed || busy}
                    onClick={() => removeJob(job)}
                  >
                    <Icon name="trash" size={13} />
                    {t("common.delete")}
                  </button>
                </div>

                {history?.open && (
                  <div className="batch-job-history">
                    <div className="schedule-history-head">
                      <span className="section-title">{t("batchJobs.history")}</span>
                      <button
                        type="button"
                        className="ghost small"
                        disabled={history.loading}
                        onClick={() => loadRuns(job.id)}
                      >
                        <Icon name="refresh" size={13} />
                        {t("common.refresh")}
                      </button>
                    </div>
                    {history.loading && !history.runs.length && (
                      <div className="muted small">{t("batchJobs.historyLoading")}</div>
                    )}
                    {history.error && <div className="box error">{history.error}</div>}
                    {!history.loading && !history.error && !history.runs.length && (
                      <div className="muted small">{t("batchJobs.historyEmpty")}</div>
                    )}
                    <div className="schedule-history-list">
                      {history.runs.map((run) => (
                        <div className="history-run-card" key={run.id}>
                          <div className="history-run-head">
                            <strong className="mono">{run.id}</strong>
                            <span className={`node-status ${run.status}`}>
                              {statusLabel(run.status)}
                            </span>
                            <span className="pill">{triggeredLabel(run.triggered_by)}</span>
                            <span className="muted small">{formatTime(run.created_at)}</span>
                          </div>
                          <div className="job-meta-grid">
                            <div className="job-meta-item">
                              <span className="job-meta-label">{t("batchJobs.rowsProcessed")}</span>
                              <span>{run.rows_processed ?? 0}</span>
                            </div>
                            <div className="job-meta-item">
                              <span className="job-meta-label">{t("batchJobs.errorCount")}</span>
                              <span>{run.error_count ?? 0}</span>
                            </div>
                            <div className="job-meta-item">
                              <span className="job-meta-label">{t("batchJobs.duration")}</span>
                              <span>{durationLabel(run.duration_ms)}</span>
                            </div>
                            <div className="job-meta-item">
                              <span className="job-meta-label">{t("batchJobs.colStarted")}</span>
                              <span>{formatTime(run.started_at)}</span>
                            </div>
                            <div className="job-meta-item">
                              <span className="job-meta-label">{t("batchJobs.colFinished")}</span>
                              <span>{formatTime(run.finished_at)}</span>
                            </div>
                            <div className="job-meta-item">
                              <span className="job-meta-label">{t("batchJobs.colResult")}</span>
                              <span className="mono" title={run.result_dataset_id || ""}>
                                {run.result_dataset_id ? datasetName(run.result_dataset_id) : "—"}
                              </span>
                            </div>
                            <div className="job-meta-item">
                              <span className="job-meta-label">{t("batchJobs.colTarget")}</span>
                              <span>{targetLabel(run.target_connection_id, run.target_table)}</span>
                            </div>
                          </div>
                          {run.error && <div className="box error">{run.error}</div>}
                          {Array.isArray(run.errors) && run.errors.length > 0 && (
                            <ErrorsTable errors={run.errors} limit={3} />
                          )}
                        </div>
                      ))}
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
