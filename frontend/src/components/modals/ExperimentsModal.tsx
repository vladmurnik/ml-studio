import { useCallback, useEffect, useMemo, useState } from "react";
import { api, errorMessage, ExperimentRun, ExperimentsResponse, formatTime, metricValue } from "../../api";
import { Icon } from "../ui";
import { useI18n } from "../../i18n";

function formatDuration(seconds?: number | null): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 1) return `${Math.round(seconds * 1000)} ms`;
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 2 : 1)} s`;
  const total = Math.round(seconds);
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return `${minutes}m ${rest}s`;
}

function formatParam(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (Array.isArray(value)) return value.length ? value.join(", ") : "—";
  if (typeof value === "object") {
    const text = JSON.stringify(value);
    return text === "{}" || text === "[]" ? "—" : text;
  }
  if (typeof value === "boolean") return value ? "true" : "false";
  if (value === "") return "—";
  return String(value);
}

function metricKeysOf(run: ExperimentRun): string[] {
  return Object.keys(run.overall_metrics || {});
}

function metricFor(run: ExperimentRun, key: string): number | undefined {
  const value = run.overall_metrics?.[key];
  if (typeof value === "number" && Number.isFinite(value)) return value;
  for (const nodeMetrics of Object.values(run.metrics || {})) {
    const candidate = nodeMetrics?.[key];
    if (typeof candidate === "number" && Number.isFinite(candidate)) return candidate;
  }
  return undefined;
}

function lowerIsBetter(key: string): boolean {
  const lower = key.toLowerCase();
  return [
    "error",
    "loss",
    "mae",
    "mse",
    "rmse",
    "mape",
    "log_loss",
    "logloss",
    "brier",
  ].some((token) => lower.includes(token));
}

function csvEscape(value: unknown): string {
  let text = value === null || value === undefined ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

const MAX_COMPARE_RUNS = 5;

const PARAM_KEYS = [
  "model_type",
  "task",
  "target",
  "features",
  "hyperparams",
  "seed",
  "cv",
  "method",
  "scoring",
  "param_grid",
  "ensemble",
  "base_models",
  "meta_model",
  "meta_hyperparams",
  "voting",
  "mode",
  "batch_size",
  "epochs",
  "prediction_column",
  "test_percent",
  "stratify",
];

export default function ExperimentsModal({
  projectId,
  projectName,
  onClose,
}: {
  projectId: string;
  projectName: string;
  onClose: () => void;
}) {
  const { t, statusLabel } = useI18n();
  const [runs, setRuns] = useState<ExperimentRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [chartMetric, setChartMetric] = useState("");
  const [excludedMetrics, setExcludedMetrics] = useState<string[]>([]);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await api<ExperimentsResponse>(`/api/projects/${projectId}/experiments?limit=100`);
      const list = res.experiments || res.runs || [];
      setRuns(list);
      setSelectedIds((current) => {
        const valid = current
          .filter((id) => list.some((run) => run.id === id))
          .slice(0, MAX_COMPARE_RUNS);
        if (valid.length) return valid;
        const successful = list.filter((run) => run.status === "success").slice(0, 4);
        return (successful.length ? successful : list.slice(0, 3)).map((run) => run.id);
      });
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    load();
  }, [load]);

  const selectedRuns = useMemo(
    () => runs.filter((run) => selectedIds.includes(run.id)),
    [runs, selectedIds]
  );

  const allMetrics = useMemo(() => {
    const keys = new Set<string>();
    for (const run of selectedRuns.length ? selectedRuns : runs) {
      for (const key of metricKeysOf(run)) keys.add(key);
    }
    return Array.from(keys).sort();
  }, [runs, selectedRuns]);

  const activeMetrics = useMemo(() => {
    const visible = allMetrics.filter((key) => !excludedMetrics.includes(key));
    return visible.length ? visible : allMetrics;
  }, [allMetrics, excludedMetrics]);

  useEffect(() => {
    setExcludedMetrics((current) => {
      const next = current.filter((key) => allMetrics.includes(key));
      if (allMetrics.length && allMetrics.every((key) => next.includes(key))) return [];
      return next.length === current.length ? current : next;
    });
  }, [allMetrics]);

  useEffect(() => {
    if (chartMetric && activeMetrics.includes(chartMetric)) return;
    setChartMetric(activeMetrics[0] || "");
  }, [activeMetrics, chartMetric]);

  const paramKeys = useMemo(() => {
    const keys = new Set<string>(PARAM_KEYS);
    for (const run of selectedRuns) {
      for (const key of Object.keys(run.parameters || {})) keys.add(key);
    }
    return Array.from(keys).filter((key) =>
      selectedRuns.some((run) => {
        const value = run.parameters?.[key];
        if (value === null || value === undefined || value === "" || value === "{}") return false;
        if (Array.isArray(value) && value.length === 0) return false;
        if (typeof value === "object" && !Array.isArray(value) && Object.keys(value).length === 0) return false;
        return true;
      })
    );
  }, [selectedRuns]);

  const limitReached = selectedIds.length >= MAX_COMPARE_RUNS;

  const toggleRun = (id: string) => {
    setSelectedIds((current) => {
      if (current.includes(id)) return current.filter((item) => item !== id);
      if (current.length >= MAX_COMPARE_RUNS) return current;
      return [...current, id];
    });
  };

  const toggleMetric = (key: string) => {
    setExcludedMetrics((current) => {
      if (current.includes(key)) return current.filter((item) => item !== key);
      const next = [...current, key];
      if (allMetrics.every((item) => next.includes(item))) return current;
      return next;
    });
  };

  const chartValues = useMemo(() => {
    if (!chartMetric) return [] as { run: ExperimentRun; value: number }[];
    return selectedRuns
      .map((run) => ({ run, value: metricFor(run, chartMetric) }))
      .filter((item): item is { run: ExperimentRun; value: number } => typeof item.value === "number");
  }, [selectedRuns, chartMetric]);

  const chartBounds = useMemo(() => {
    if (!chartValues.length) return { min: 0, max: 0, span: 1 };
    const values = chartValues.map((item) => item.value);
    const min = Math.min(...values, 0);
    const max = Math.max(...values, 0);
    return { min, max, span: max - min || 1 };
  }, [chartValues]);

  const exportCsv = () => {
    const exportRuns = selectedRuns.length ? selectedRuns : runs;
    const metrics = new Set<string>();
    for (const run of exportRuns) for (const key of metricKeysOf(run)) metrics.add(key);
    const metricList = Array.from(metrics).sort();
    const header = [
      "run_id",
      "status",
      "created_at",
      "finished_at",
      "duration_seconds",
      "model_type",
      "task",
      "target",
      "features",
      "hyperparams",
      ...metricList,
    ];
    const lines = [header.map(csvEscape).join(",")];
    for (const run of exportRuns) {
      const params = run.parameters || {};
      const row = [
        run.id,
        run.status,
        run.created_at,
        run.finished_at || "",
        run.duration_seconds ?? "",
        params.model_type ?? "",
        params.task ?? "",
        params.target ?? "",
        params.features ?? "",
        params.hyperparams ?? "",
        ...metricList.map((key) => metricFor(run, key) ?? ""),
      ];
      lines.push(row.map(csvEscape).join(","));
    }
    const blob = new Blob([lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `experiments_${projectId}.csv`;
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  };

  const primaryModel = (run: ExperimentRun) => run.models?.[0];

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal wide experiments-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{t("experiments.title")}</h3>
            <div className="modal-subtitle">{projectName}</div>
          </div>
          <button className="ghost icon-button" onClick={onClose} aria-label={t("common.close")}>
            <Icon name="close" size={16} />
          </button>
        </div>

        <div className="experiments-toolbar">
          <button className="ghost small" onClick={load} disabled={loading}>
            <Icon name="refresh" size={14} />
            {t("common.refresh")}
          </button>
          <button className="primary small" onClick={exportCsv} disabled={!runs.length}>
            <Icon name="download" size={14} />
            {t("experiments.exportCsv")}
          </button>
          <span className="muted small">{t("experiments.selectedHint", { count: selectedRuns.length })}</span>
          {limitReached && (
            <span className="muted small exp-limit-hint">
              {t("experiments.limitHint", { max: MAX_COMPARE_RUNS })}
            </span>
          )}
        </div>

        {error && <div className="box error">{error}</div>}
        {loading && !runs.length && <div className="muted small">{t("common.loading")}</div>}
        {!loading && !error && !runs.length && (
          <div className="muted small experiments-empty">{t("experiments.empty")}</div>
        )}

        {runs.length > 0 && (
          <>
            <div className="exp-section">
              <div className="section-heading">
                <div className="section-title">{t("experiments.runsTitle")}</div>
                <div className="exp-select-actions">
                  <button
                    className="ghost small"
                    onClick={() => setSelectedIds(runs.slice(0, MAX_COMPARE_RUNS).map((run) => run.id))}
                    title={runs.length > MAX_COMPARE_RUNS ? t("experiments.limitHint", { max: MAX_COMPARE_RUNS }) : undefined}
                  >
                    {t("experiments.selectAll")}
                  </button>
                  <button className="ghost small" onClick={() => setSelectedIds([])}>
                    {t("experiments.selectNone")}
                  </button>
                </div>
              </div>
              <div className="table-scroll exp-table-scroll">
                <table className="preview-table exp-table">
                  <thead>
                    <tr>
                      <th aria-label={t("experiments.selectColumn")} />
                      <th>{t("experiments.colRun")}</th>
                      <th>{t("experiments.colStatus")}</th>
                      <th>{t("experiments.colCreated")}</th>
                      <th>{t("experiments.colDuration")}</th>
                      <th>{t("experiments.colModel")}</th>
                      <th>{t("experiments.colMetrics")}</th>
                      <th>{t("experiments.colModels")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((run) => {
                      const model = primaryModel(run);
                      const selected = selectedIds.includes(run.id);
                      return (
                        <tr
                          key={run.id}
                          className={selected ? "selected" : ""}
                          onClick={() => toggleRun(run.id)}
                        >
                          <td onClick={(e) => e.stopPropagation()}>
                            <input
                              type="checkbox"
                              checked={selected}
                              disabled={!selected && limitReached}
                              title={!selected && limitReached ? t("experiments.limitHint", { max: MAX_COMPARE_RUNS }) : undefined}
                              onChange={() => toggleRun(run.id)}
                              aria-label={t("experiments.selectRun", { id: run.id })}
                            />
                          </td>
                          <td>
                            <span className="mono">{run.id.slice(0, 10)}</span>
                            {run.target_node_id && (
                              <span className="muted small exp-target"> {run.target_node_id}</span>
                            )}
                          </td>
                          <td>
                            <span className={`node-status ${run.status}`}>{statusLabel(run.status)}</span>
                          </td>
                          <td className="muted small">{formatTime(run.created_at)}</td>
                          <td className="muted small">{formatDuration(run.duration_seconds)}</td>
                          <td>{model ? model.model_type : formatParam(run.parameters?.model_type)}</td>
                          <td>
                            {Object.entries(run.overall_metrics || {})
                              .slice(0, 3)
                              .map(([key, value]) => (
                                <span key={key} className="exp-metric-chip">
                                  {key}: {metricValue(value)}
                                </span>
                              ))}
                          </td>
                          <td className="muted small">{run.models.length}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              {runs.some((run) => run.error) && (
                <div className="exp-errors">
                  {runs
                    .filter((run) => run.error)
                    .slice(0, 3)
                    .map((run) => (
                      <div key={run.id} className="muted small">
                        <span className="mono">{run.id.slice(0, 10)}</span>: {run.error}
                      </div>
                    ))}
                </div>
              )}
            </div>

            {selectedRuns.length === 0 && (
              <div className="muted small">{t("experiments.pickRuns")}</div>
            )}

            {selectedRuns.length > 0 && (
              <>
                <div className="exp-section">
                  <div className="section-heading">
                    <div className="section-title">{t("experiments.metricsTitle")}</div>
                    <span className="muted small">{t("experiments.diffHint")}</span>
                  </div>
                  {allMetrics.length === 0 && (
                    <div className="muted small">{t("experiments.noMetrics")}</div>
                  )}
                  {allMetrics.length > 0 && (
                    <div className="exp-metric-filter">
                      <div className="exp-metric-filter-head">
                        <span className="muted small">{t("experiments.metricFilterTitle")}</span>
                        <span className="muted small">{t("experiments.metricFilterHint")}</span>
                      </div>
                      <div className="exp-metric-options">
                        {allMetrics.map((key) => {
                          const checked = activeMetrics.includes(key);
                          return (
                            <label
                              key={key}
                              className={`exp-metric-option${checked ? " active" : ""}`}
                            >
                              <input
                                type="checkbox"
                                checked={checked}
                                disabled={checked && activeMetrics.length === 1}
                                onChange={() => toggleMetric(key)}
                              />
                              <span>{key}</span>
                            </label>
                          );
                        })}
                      </div>
                    </div>
                  )}
                  {allMetrics.length > 0 && (
                    <div className="table-scroll exp-table-scroll">
                      <table className="preview-table exp-table exp-compare-table">
                        <thead>
                          <tr>
                            <th>{t("experiments.colMetric")}</th>
                            {selectedRuns.map((run) => (
                              <th key={run.id} title={run.id}>
                                <span className="mono">{run.id.slice(0, 8)}</span>
                                <span className="muted small exp-col-date">{formatTime(run.created_at)}</span>
                              </th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {activeMetrics.map((key) => {
                            const values = selectedRuns.map((run) => metricFor(run, key));
                            const present = values.filter((v): v is number => typeof v === "number");
                            const best = present.length
                              ? lowerIsBetter(key)
                                ? Math.min(...present)
                                : Math.max(...present)
                              : undefined;
                            const base = values[0];
                            return (
                              <tr key={key}>
                                <td>{key}</td>
                                {values.map((value, idx) => {
                                  const diff =
                                    idx > 0 && typeof value === "number" && typeof base === "number"
                                      ? value - base
                                      : undefined;
                                  return (
                                    <td
                                      key={selectedRuns[idx].id}
                                      className={value !== undefined && value === best ? "exp-best" : ""}
                                    >
                                      <span>{value === undefined ? "—" : metricValue(value)}</span>
                                      {diff !== undefined && diff !== 0 && (
                                        <span className="exp-diff">
                                          {diff > 0 ? "+" : ""}
                                          {metricValue(diff)}
                                        </span>
                                      )}
                                      {value !== undefined && value === best && (
                                        <span className="exp-best-tag">{t("experiments.best")}</span>
                                      )}
                                    </td>
                                  );
                                })}
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>

                {allMetrics.length > 0 && (
                  <div className="exp-section">
                    <div className="section-heading">
                      <div className="section-title">{t("experiments.chartTitle")}</div>
                      <select
                        value={chartMetric}
                        onChange={(e) => setChartMetric(e.target.value)}
                        aria-label={t("experiments.chartMetricAria")}
                      >
                        {activeMetrics.map((key) => (
                          <option key={key} value={key}>
                            {key}
                          </option>
                        ))}
                      </select>
                    </div>
                    {chartValues.length > 0 ? (
                      <div className="bar-chart" role="img" aria-label={t("experiments.chartTitle")}>
                        {chartValues.map(({ run, value }) => {
                          const height = 22 + ((value - chartBounds.min) / chartBounds.span) * 130;
                          return (
                            <div className="bar-col" key={run.id} title={`${run.id}: ${value}`}>
                              <span className="bar-value">{metricValue(value)}</span>
                              <div className="bar-track">
                                <div className="bar-fill" style={{ height: `${Math.max(4, height)}px` }} />
                              </div>
                              <span className="bar-label mono">{run.id.slice(0, 8)}</span>
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      <div className="muted small">{t("experiments.noMetrics")}</div>
                    )}
                  </div>
                )}

                {paramKeys.length > 0 && (
                  <div className="exp-section">
                    <div className="section-title">{t("experiments.paramsTitle")}</div>
                    <div className="table-scroll exp-table-scroll">
                      <table className="preview-table exp-table exp-compare-table">
                        <thead>
                          <tr>
                            <th>{t("experiments.colParam")}</th>
                            {selectedRuns.map((run) => (
                              <th key={run.id} className="mono" title={run.id}>
                                {run.id.slice(0, 8)}
                              </th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {paramKeys.map((key) => (
                            <tr key={key}>
                              <td>{key}</td>
                              {selectedRuns.map((run) => (
                                <td key={run.id} className="exp-param-cell">
                                  {formatParam(run.parameters?.[key])}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                <div className="exp-section">
                  <div className="section-title">{t("experiments.modelsTitle")}</div>
                  <div className="exp-models-grid">
                    {selectedRuns.map((run) => (
                      <div className="exp-run-card" key={run.id}>
                        <div className="exp-run-card-head">
                          <span className="mono">{run.id.slice(0, 10)}</span>
                          <span className={`node-status ${run.status}`}>{statusLabel(run.status)}</span>
                        </div>
                        {run.models.length === 0 && (
                          <div className="muted small">{t("experiments.noModels")}</div>
                        )}
                        {run.models.map((model) => (
                          <div className="exp-model-card" key={model.id}>
                            <div className="exp-model-head">
                              <strong>{model.name}</strong>
                              <span className={`stage-badge stage-${model.stage || "development"}`}>
                                {t(`stage.${model.stage || "development"}`)}
                              </span>
                            </div>
                            <div className="muted small">
                              v{model.version ?? 1} · {model.model_type} · {t(`task.${model.task}`)}
                            </div>
                            <div className="muted small">{model.id}</div>
                          </div>
                        ))}
                        {Object.keys(run.node_parameters || {}).length > 0 && (
                          <details className="exp-node-params">
                            <summary>{t("experiments.nodeParams")}</summary>
                            <pre className="exp-json">{JSON.stringify(run.node_parameters, null, 2)}</pre>
                          </details>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              </>
            )}
          </>
        )}
      </div>
    </div>
  );
}
