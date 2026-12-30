import { useMemo } from "react";
import { RunSummary, formatTime, metricValue } from "../../api";
import { Icon } from "../ui";
import { statusLabel } from "../../lib/graph";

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
  const getters = useMemo(() => UnionMetrics(history), [history]);
  const metricKeys = Object.keys(getters);
  return (
    <div className="history-wrap">
      <div className="modal-toolbar">
        <button className="small" onClick={() => onReload()}>Обновить</button>
        <span className="muted small">
          {busy
            ? "Идёт выполнение запуска: выбор другого запуска станет доступен после его завершения или отмены."
            : "Клик по строке откроет результаты запуска на холсте."}
        </span>
      </div>
      {history.length === 0 && <div className="muted result-empty">Запусков ещё нет.</div>}
      {history.length > 0 && (
        <div className="table-scroll history-scroll">
          <table className="preview-table history-table">
            <thead>
              <tr>
                <th>Запуск</th>
                <th>Статус</th>
                <th>Цель</th>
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
                  <td>{h.target_node_id || "весь граф"}</td>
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
                        title="Скачать Python-скрипт запуска"
                        onClick={(e) => e.stopPropagation()}
                      >
                        Скрипт
                      </a>
                      <a
                        className="ghost-link small"
                        href={`/api/runs/${h.id}/log`}
                        target="_blank"
                        rel="noreferrer"
                        title="Открыть лог worker-процесса"
                        onClick={(e) => e.stopPropagation()}
                      >
                        Лог
                      </a>
                      <button
                        type="button"
                        className="ghost danger-text small"
                        disabled={busy}
                        title="Удалить запуск из истории"
                        aria-label="Удалить запуск из истории"
                        onClick={(e) => {
                          e.stopPropagation();
                          onDelete(h.id);
                        }}
                      >
                        Удалить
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
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal wide" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>История запусков и метрики</h3>
            <p className="modal-subtitle">Сравнивайте запуски и открывайте результаты прошлых вычислений.</p>
          </div>
          <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>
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
