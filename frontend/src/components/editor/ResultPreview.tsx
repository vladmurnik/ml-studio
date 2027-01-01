import { useEffect, useState } from "react";
import { ApiError, BlockDef, errorMessage, Preview, Run, metricValue, saveDatasetFromRun } from "../../api";
import { Icon } from "../ui";
import { formatCell } from "../../lib/graph";
import { isNoResultMessage, useI18n } from "../../i18n";

export default function ResultPreview({
  projectId,
  preview,
  previewLoading,
  previewError,
  selectedNode,
  selectedDef,
  run,
  onOpenHistory,
  onDatasetSaved,
}: {
  projectId: string;
  preview: Preview | null;
  previewLoading: boolean;
  previewError: string;
  selectedNode: any;
  selectedDef?: BlockDef;
  run: Run | null;
  onOpenHistory: () => void;
  onDatasetSaved?: () => void;
}) {
  const { t, plural, statusLabel, blockLabel } = useI18n();
  const [saveBusy, setSaveBusy] = useState(false);
  const [saveNotice, setSaveNotice] = useState("");
  const [saveError, setSaveError] = useState("");
  const metrics = preview?.metrics || (selectedNode && run?.nodes?.[selectedNode.id]?.metrics) || null;
  const nodeRun = selectedNode ? run?.nodes?.[selectedNode.id] : null;
  const runId = preview?.run_id || run?.id || "";
  const canSaveDataset = Boolean(selectedNode && preview?.kind === "table" && runId);

  useEffect(() => {
    setSaveNotice("");
    setSaveError("");
  }, [selectedNode?.id, preview?.run_id]);

  const saveAsDataset = async () => {
    if (!selectedNode || !preview || !runId) return;
    const suggested = `${selectedNode.id}_${runId.slice(0, 8)}`;
    const input = window.prompt(t("datasets.fromRunPrompt"), suggested);
    if (input === null) return;
    setSaveBusy(true);
    setSaveNotice("");
    setSaveError("");
    try {
      const created = await saveDatasetFromRun({
        project_id: projectId,
        run_id: runId,
        node_id: selectedNode.id,
        ...(input.trim() ? { name: input.trim() } : {}),
      });
      setSaveNotice(t("datasets.fromRunSaved", { name: created.name || created.id }));
      onDatasetSaved?.();
    } catch (e) {
      if (e instanceof ApiError) {
        if (e.status === 413) setSaveError(t("datasets.errorTooLarge"));
        else if (e.status === 403) setSaveError(t("datasets.errorForbidden"));
        else if (e.status === 404) setSaveError(t("datasets.errorRunMissing"));
        else if (e.status === 400) setSaveError(t("datasets.errorNoParquet"));
        else setSaveError(errorMessage(e));
      } else {
        setSaveError(errorMessage(e));
      }
    } finally {
      setSaveBusy(false);
    }
  };
  return (
    <section className="result-panel">
      <div className="result-head">
        <div className="result-title">
          <span className="result-icon"><Icon name="chart" size={15} /></span>
          <span className="result-heading-text">
            {t("result.title")}{selectedDef ? `: ${blockLabel(selectedDef)}` : ""}
          </span>
          {preview?.run_id && <span className="result-run meta-chip">{preview.run_id}</span>}
          {preview?.stale && <span className="badge warn">{t("result.stale")}</span>}
          {nodeRun?.status && <span className={`node-status ${nodeRun.status}`}>{statusLabel(nodeRun.status)}</span>}
        </div>
        <button className="ghost small" onClick={onOpenHistory}>
          <Icon name="history" size={14} />
          {t("result.history")}
        </button>
      </div>
      {!selectedNode && (
        <div className="result-empty result-empty-rich">
          <div className="result-empty-icon"><Icon name="chart" size={22} /></div>
          <div>
            <strong>{t("result.emptyStrong")}</strong>
            <span>{t("result.emptyText")}</span>
          </div>
        </div>
      )}
      {selectedNode && previewLoading && (
        <div className="result-empty muted result-loading"><span className="spinner" /> {t("result.loading")}</div>
      )}
      {selectedNode && !previewLoading && previewError && (
        <div className={nodeRun?.status === "failed" ? "result-empty error-text" : "result-empty muted"}>
          {nodeRun?.status === "failed"
            ? nodeRun.error || t("result.nodeFailed")
            : nodeRun?.status === "running" || nodeRun?.status === "pending"
            ? t("result.nodeRunning")
            : isNoResultMessage(previewError)
            ? t("result.noResultYet")
            : previewError}
        </div>
      )}
      {selectedNode && !previewLoading && !previewError && preview && (
        <div className="result-body">
          {metrics && (
            <div className="metrics-row">
              {Object.entries(metrics).map(([k, v]) => (
                <div className="metric-card" key={k}>
                  <div className="metric-name">{k}</div>
                  <div className="metric-value">{metricValue(v)}</div>
                </div>
              ))}
            </div>
          )}
          {preview.kind === "table" && preview.columns && (
            <div className="preview-wrap">
              <div className="preview-meta">
                <span className="meta-chip"><Icon name="layers" size={12} /> {plural("rows", preview.total_rows)}</span>
                <span className="meta-chip">{t("result.shown", { count: preview.rows?.length || 0 })}</span>
                <span className="meta-chip">{t("result.port", { port: preview.port ?? "" })}</span>
                <a
                  className="ghost-link small"
                  href={`/api/projects/${projectId}/nodes/${encodeURIComponent(selectedNode.id)}/preview.csv${
                    preview.run_id ? `?run_id=${encodeURIComponent(preview.run_id)}` : ""
                  }`}
                  download
                >
                  {t("result.downloadCsv")}
                </a>
                {canSaveDataset && (
                  <button
                    type="button"
                    className="small"
                    onClick={saveAsDataset}
                    disabled={saveBusy}
                  >
                    <Icon name="save" size={13} />
                    {saveBusy ? t("datasets.saving") : t("datasets.saveFromRun")}
                  </button>
                )}
              </div>
              {saveNotice && <div className="box ok">{saveNotice}</div>}
              {saveError && <div className="box error">{saveError}</div>}
              <div className="table-scroll">
                <table className="preview-table">
                  <thead>
                    <tr>
                      {preview.columns.map((c) => (
                        <th key={c.name} title={c.type}>
                          {c.name}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {(preview.rows || []).map((row, i) => (
                      <tr key={i}>
                        {row.map((v, j) => (
                          <td key={j} className={v === null || v === undefined ? "cell-null" : ""}>
                            {formatCell(v)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {(preview.summary || []).length > 0 && (
                <details className="preview-summary">
                  <summary>{t("result.columnProfile")}</summary>
                  <div className="table-scroll">
                    <table className="preview-table">
                      <thead>
                        <tr>
                          <th>{t("result.colColumn")}</th>
                          <th>{t("result.colType")}</th>
                          <th>{t("result.colUnique")}</th>
                          <th>{t("result.colNulls")}</th>
                          <th>{t("result.colMin")}</th>
                          <th>{t("result.colMax")}</th>
                          <th>{t("result.colAvg")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {(preview.summary || []).map((s, i) => (
                          <tr key={String(s.column_name ?? i)}>
                            <td>{formatCell(s.column_name)}</td>
                            <td>{formatCell(s.column_type)}</td>
                            <td>{formatCell(s.approx_unique)}</td>
                            <td>{s.null_percentage === null || s.null_percentage === undefined ? "—" : `${Number(s.null_percentage).toFixed(1)}%`}</td>
                            <td>{formatCell(s.min)}</td>
                            <td>{formatCell(s.max)}</td>
                            <td>{s.avg === null || s.avg === undefined ? "—" : formatCell(Number(s.avg))}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </details>
              )}
            </div>
          )}
          {preview.kind === "model" && (
            <div className="model-preview">
              <div className="model-preview-title"><span className="block-icon"><Icon name="cpu" size={15} /></span> {t("result.trainedModel")}</div>
              {preview.meta && (
                <div className="kv">
                  <div><span className="muted">{t("result.type")}</span> {preview.meta.model_type}</div>
                  <div><span className="muted">{t("result.task")}</span> {preview.meta.task === "classification" || preview.meta.task === "regression" ? t(`task.${preview.meta.task}`) : preview.meta.task}</div>
                  <div><span className="muted">{t("result.target")}</span> {preview.meta.target}</div>
                  <div><span className="muted">{t("result.features")}</span> {(preview.meta.features || []).join(", ")}</div>
                </div>
              )}
            </div>
          )}
          {preview.kind === "none" && <div className="muted">{t("result.noTable")}</div>}
        </div>
      )}
    </section>
  );
}
