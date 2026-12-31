import { useMemo } from "react";
import { RunSummary, formatTime, metricValue } from "../../api";
import { Icon } from "../ui";
import { useI18n } from "../../i18n";

function UnionMetrics(history: RunSummary[]): Record<string, (h: RunSummary) => number | undefined> {
  const keys = new Set<string>();
  for (const h of history) {
    for (const m of Object.values(h.metrics || {})) for (const k of Object.keys(m)) keys.add(k);
  }
  const out: Record<string, (h: RunSummary) => number | undefined> = {};
  for (const k of keys) {
    out[k] = (h: RunSummary) => {
      for (const m of Object.values(h.metrics || {})) {
        if (m[k] !== undefined) return m[k];
      }
      return undefined;
    };
  }
  return out;
}

function HistoryTable({
  history,
  activeRunId,
  busy,
  onReload,
  onSelect,
  onDelete,
}: {
  history: RunSummary[];
  activeRunId: string | null;
  busy: boolean;
  onReload: () => Promise<any>;
  onSelect: (id: string) => void;
  onDelete: (id: string) => void;
}) {
  const { t, statusLabel } = useI18n();
  const getters = useMemo(() => UnionMetrics(history), [history]);
  const metricKeys = Object.keys(getters);
  return (
    <div className="history-wrap">
      <div className="modal-toolbar">
        <button className="small" onClick={() => onReload()}>{t("common.refresh")}</button>
        <span className="muted small">
          {busy
            ? t("runs.busyHint")
            : t("runs.selectHint")}
        </span>
      </div>
      {history.length === 0 && <div className="muted result-empty">{t("runs.empty")}</div>}
      {history.length > 0 && (
        <div className="table-scroll history-scroll">
          <table className="preview-table history-table">
            <thead>
              <tr>
                <th>{t("runs.colRun")}</th>
                <th>{t("runs.colStatus")}</th>
                <th>{t("runs.colTarget")}</th>
                {metricKeys.map((k) => (
                  <th key={k}>{k}</th>
                ))}
                <th />
              </tr>
            </thead>
            <tbody>
              {history.map((h) => (
                <tr
                  key={h.id}
                  className={`${h.id === activeRunId ? "active-row" : ""} ${busy ? "disabled-row" : ""}`}
                  onClick={() => {
                    if (!busy) onSelect(h.id);
                  }}
                >
                  <td title={h.id}>{formatTime(h.created_at)}</td>
                  <td>
                    <span className={`node-status ${h.status}`}>{statusLabel(h.status)}</span>
                  </td>
                  <td>{h.target_node_id || t("runs.wholeGraph")}</td>
                  {metricKeys.map((k) => {
                    const v = getters[k](h);
                    return <td key={k}>{v === undefined ? "—" : metricValue(v)}</td>;
                  })}
                  <td>
                    <div className="history-actions">
                      <a
                        className="ghost-link small"
                        href={`/api/runs/${h.id}/script`}
                        download
                        title={t("runs.scriptTitle")}
                        onClick={(e) => e.stopPropagation()}
                      >
                        {t("runs.script")}
                      </a>
                      <a
                        className="ghost-link small"
                        href={`/api/runs/${h.id}/log`}
                        target="_blank"
                        rel="noreferrer"
                        title={t("runs.logTitle")}
                        onClick={(e) => e.stopPropagation()}
                      >
                        {t("runs.log")}
                      </a>
                      <button
                        type="button"
                        className="ghost danger-text small"
                        disabled={busy}
                        title={t("runs.deleteTitle")}
                        aria-label={t("runs.deleteTitle")}
                        onClick={(e) => {
                          e.stopPropagation();
                          onDelete(h.id);
                        }}
                      >
                        {t("common.delete")}
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {history.some((h) => h.error) && (
        <div className="history-errors">
          {history.filter((h) => h.error).slice(0, 5).map((h) => (
            <div key={h.id} className="error-item">
              {formatTime(h.created_at)}: {h.error}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export default function RunsPanel({
  history,
  activeRunId,
  busy,
  onReload,
  onDelete,
  onSelect,
  onClose,
}: {
  history: RunSummary[];
  activeRunId: string | null;
  busy: boolean;
  onReload: () => Promise<any>;
  onDelete: (id: string) => void;
  onSelect: (id: string) => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal wide" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{t("runs.modalTitle")}</h3>
            <p className="modal-subtitle">{t("runs.modalSubtitle")}</p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>
            <Icon name="close" size={16} />
          </button>
        </div>
        <HistoryTable
          history={history}
          activeRunId={activeRunId}
          busy={busy}
          onReload={onReload}
          onDelete={onDelete}
          onSelect={onSelect}
        />
      </div>
    </div>
  );
}
