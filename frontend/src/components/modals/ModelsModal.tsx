import { useEffect, useState } from "react";
import { api, csrfHeaders, errorMessage, formatTime, readError, SavedModel } from "../../api";
import { Icon } from "../ui";

type PredictionHistoryEntry = {
  time: string;
  request: string;
  response: string;
  summary: string;
};

const PREDICTION_HISTORY_LIMIT = 5;
const PREDICTION_HISTORY = new Map<string, PredictionHistoryEntry[]>();

export default function ModelsModal({
  models,
  onClose,
  onRefresh,
}: {
  models: SavedModel[];
  onClose: () => void;
  onRefresh: () => Promise<void>;
}) {
  const [selectedId, setSelectedId] = useState<string>(models[0]?.id || "");
  const [bodyText, setBodyText] = useState("");
  const [result, setResult] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [copyStatus, setCopyStatus] = useState("");
  const [historyEntries, setHistoryEntries] = useState<PredictionHistoryEntry[]>([]);
  const [query, setQuery] = useState("");
  const [batchText, setBatchText] = useState("");
  const [batchName, setBatchName] = useState("");
  const [batchErr, setBatchErr] = useState("");
  const [batchBusy, setBatchBusy] = useState(false);

  const needle = query.trim().toLowerCase();
  const visible = needle
    ? models.filter((m) =>
        [m.name, m.id, m.model_type, m.task, m.description || "", ...(m.tags || [])]
          .join(" ")
          .toLowerCase()
          .includes(needle)
      )
    : models;
  const selected = visible.find((m) => m.id === selectedId) || visible[0] || null;

  useEffect(() => {
    if (models.length && !models.some((m) => m.id === selectedId)) {
      setSelectedId(models[0].id);
    }
  }, [models, selectedId]);

  useEffect(() => {
    if (!selected) {
      setBodyText("");
      return;
    }
    const record: Record<string, number> = {};
    for (const feature of selected.features || []) record[feature] = 0;
    setBodyText(JSON.stringify({ records: [record] }, null, 2));
    setResult("");
    setErr("");
    setCopyStatus("");
    setBatchText("");
    setBatchName("");
    setBatchErr("");
    setHistoryEntries([...(PREDICTION_HISTORY.get(selected.id) || [])]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected?.id]);

  async function patchModel(body: Record<string, unknown>) {
    if (!selected) return;
    setErr("");
    try {
      await api(`/api/models/${selected.id}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      });
      await onRefresh();
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  async function editDescription() {
    if (!selected) return;
    const next = window.prompt("Описание модели", selected.description || "");
    if (next === null) return;
    await patchModel({ description: next });
  }

  async function editTags() {
    if (!selected) return;
    const next = window.prompt("Теги через запятую", (selected.tags || []).join(", "));
    if (next === null) return;
    const tags = next
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);
    await patchModel({ tags });
  }

  async function renameSelected() {
    if (!selected) return;
    const next = window.prompt("Новое имя модели", selected.name);
    if (next === null) return;
    const name = next.trim();
    if (!name) {
      setErr("Имя модели не может быть пустым");
      return;
    }
    setErr("");
    try {
      await patchModel({ name });
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  async function duplicateSelected() {
    if (!selected) return;
    setErr("");
    try {
      const res = await api<{ model: { id: string; name: string } }>(
        `/api/models/${selected.id}/duplicate`,
        { method: "POST" }
      );
      await onRefresh();
      if (res?.model?.id) {
        setQuery("");
        setSelectedId(res.model.id);
      }
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  async function deleteSelected() {
    if (!selected) return;
    if (!window.confirm(`Удалить модель «${selected.name}»? Артефакт модели будет удалён без возможности восстановления.`)) return;
    setErr("");
    try {
      await api(`/api/models/${selected.id}`, { method: "DELETE" });
      await onRefresh();
      setResult("");
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  const endpoint = selected
    ? `${window.location.origin}/api/models/${selected.id}/predict`
    : "";
  const curl = selected
    ? `curl -X POST '${endpoint}' \\\n  -H 'Content-Type: application/json' \\\n  -d '${bodyText.replace(/\n/g, " ")}'`
    : "";
  const pythonCode = selected
    ? `import json
import requests

payload = json.loads(${JSON.stringify(bodyText)})
response = requests.post(${JSON.stringify(endpoint)}, json=payload, timeout=30)
response.raise_for_status()
print(response.json())`
    : "";
  const jsCode = selected
    ? `const res = await fetch(${JSON.stringify(endpoint)}, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(${bodyText.trim()}),
});
console.log(await res.json());`
    : "";

  async function testBatch(file: File) {
    if (!selected) return;
    setBatchBusy(true);
    setBatchErr("");
    setBatchText("");
    setBatchName(file.name);
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await fetch(endpoint + "/csv", { method: "POST", body: form, headers: csrfHeaders() });
      const text = await res.text();
      if (!res.ok) {
        let message = text || `HTTP ${res.status}`;
        try {
          const parsed = JSON.parse(text);
          message = typeof parsed?.detail === "string" ? parsed.detail : parsed?.detail?.message || message;
        } catch {
          // keep raw text
        }
        throw new Error(message);
      }
      setBatchText(text);
    } catch (e) {
      setBatchErr(errorMessage(e));
    } finally {
      setBatchBusy(false);
    }
  }

  function downloadBatch() {
    if (!batchText) return;
    const blob = new Blob([batchText], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = (batchName.replace(/\.[^.]+$/, "") || "predictions") + "_predictions.csv";
    a.click();
    URL.revokeObjectURL(url);
  }

  async function copyText(text: string, label: string) {
    try {
      if (!navigator.clipboard?.writeText) throw new Error("буфер обмена недоступен");
      await navigator.clipboard.writeText(text);
      setCopyStatus(label + " скопирован");
    } catch (e) {
      setCopyStatus("Не удалось скопировать: " + errorMessage(e));
    }
  }

  async function testApi() {
    if (!selected) return;
    setBusy(true);
    setErr("");
    setResult("");
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...csrfHeaders() },
        body: bodyText,
      });
      if (!res.ok) throw new Error(await readError(res));
      const data = await res.json();
      const text = JSON.stringify(data, null, 2);
      setResult(text);
      const predictions = Array.isArray(data?.predictions) ? data.predictions : [];
      const preview = predictions.slice(0, 3).map(String).join(", ");
      const summary = predictions.length
        ? `${predictions.length} предсказ.: ${preview}${predictions.length > 3 ? "…" : ""}`
        : "ответ получен";
      const entry: PredictionHistoryEntry = {
        time: new Date().toISOString(),
        request: bodyText,
        response: text,
        summary,
      };
      const next = [entry, ...(PREDICTION_HISTORY.get(selected.id) || [])].slice(
        0,
        PREDICTION_HISTORY_LIMIT
      );
      PREDICTION_HISTORY.set(selected.id, next);
      setHistoryEntries(next);
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal wide" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>Модели и API</h3>
            <p className="modal-subtitle">
              Сохранённые модели из истории запусков и готовый REST-эндпоинт для инференса.
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>
            <Icon name="close" size={16} />
          </button>
        </div>
        {!models.length ? (
          <div className="muted">
            Моделей пока нет. Запустите граф с блоком «Обучение модели», «Метамодель» или «Дообучение модели».
          </div>
        ) : (
          <div className="models-layout">
            <div className="models-list">
              <input
                className="models-search"
                type="search"
                placeholder="Поиск по имени, тегу, типу…"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <a
                className="ghost-link small"
                href="/api/models/export/json"
                download="mlstudio_models.json"
              >
                Экспорт метаданных JSON
              </a>
              {visible.length === 0 && <div className="muted small">Модели не найдены</div>}
              {visible.map((m) => (
                <button
                  key={m.id}
                  type="button"
                  className={`model-row${selected?.id === m.id ? " active" : ""}`}
                  onClick={() => setSelectedId(m.id)}
                >
                  <strong>{m.name}</strong>
                  <span className="muted small">{m.id}</span>
                  <span className="model-row-meta">
                    {m.task === "classification" ? "классификация" : "регрессия"} · {m.created_at?.slice(0, 16).replace("T", " ")}
                  </span>
                  {(m.tags || []).length > 0 && (
                    <span className="model-row-tags">
                      {(m.tags || []).map((t) => (
                        <span className="tag-chip" key={t}>{t}</span>
                      ))}
                    </span>
                  )}
                </button>
              ))}
            </div>
            {selected && (
              <div className="model-detail">
                <div className="model-detail-head">
                  <div>
                    <strong>{selected.name}</strong>
                    <div className="muted small">
                      {selected.id} · {selected.model_type} · {selected.task}
                    </div>
                  </div>
                  <div className="model-detail-actions">
                    <span className="meta-chip">
                      v{selected.version ?? 1}
                      {selected.parent_model_id ? ` · от ${selected.parent_model_id}` : ""} · → {selected.target}
                      {selected.team_name ? ` · команда ${selected.team_name}` : ""}
                    </span>
                    <a
                      className="ghost-link small"
                      href={`/api/models/${selected.id}/download`}
                      download
                      title="Скачать артефакт .joblib"
                    >
                      Скачать
                    </a>
                    <button type="button" className="ghost small" onClick={renameSelected}>
                      Переименовать
                    </button>
                    <button type="button" className="ghost small" onClick={editDescription}>
                      Описание
                    </button>
                    <button type="button" className="ghost small" onClick={editTags}>
                      Теги
                    </button>
                    <button type="button" className="ghost small" onClick={duplicateSelected}>
                      Дублировать
                    </button>
                    <button type="button" className="ghost danger-text small" onClick={deleteSelected}>
                      Удалить
                    </button>
                  </div>
                </div>
                {selected.description && (
                  <div className="model-description">{selected.description}</div>
                )}
                {(selected.tags || []).length > 0 && (
                  <div className="model-features">
                    <span className="muted small">Теги:</span>
                    {(selected.tags || []).map((t) => (
                      <span className="tag-chip" key={t}>{t}</span>
                    ))}
                  </div>
                )}
                <div className="model-features">
                  <span className="muted small">Признаки:</span>
                  {(selected.features || []).map((f) => (
                    <span className="feature-chip" key={f}>{f}</span>
                  ))}
                </div>
                {((selected.seed !== undefined && selected.seed !== null) ||
                  Object.keys(selected.hyperparams || {}).length > 0) && (
                  <div className="model-features">
                    <span className="muted small">Обучение:</span>
                    {selected.seed !== undefined && selected.seed !== null && (
                      <span className="feature-chip">seed: {String(selected.seed)}</span>
                    )}
                    {Object.entries(selected.hyperparams || {}).map(([key, value]) => (
                      <span className="feature-chip" key={key}>
                        {key}: {typeof value === "object" ? JSON.stringify(value) : String(value)}
                      </span>
                    ))}
                  </div>
                )}
                {Object.keys(selected.metrics || {}).length > 0 && (
                  <div className="model-importance">
                    <div className="muted small">Метрики оценки</div>
                    <div className="model-row-tags">
                      {Object.entries(selected.metrics || {}).map(([key, value]) => (
                        <span className="tag-chip" key={key}>
                          {key}: {value === null || value === undefined ? "—" : Number(value).toFixed(4)}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
                {Object.keys(selected.oof_metrics || {}).length > 0 && (
                  <div className="model-importance">
                    <div className="muted small">OOF-метрики ансамбля</div>
                    <div className="model-row-tags">
                      {Object.entries(selected.oof_metrics || {}).map(([key, value]) => (
                        <span className="tag-chip" key={key}>
                          {key}: {value === null || value === undefined ? "—" : Number(value).toFixed(4)}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
                {(selected.feature_importance || []).length > 0 && (
                  <div className="model-importance">
                    <div className="muted small">Важность признаков</div>
                    {(selected.feature_importance || []).map((item) => (
                      <div className="importance-row" key={item.feature}>
                        <span className="importance-name">{item.feature}</span>
                        <span className="importance-bar">
                          <span
                            className="importance-fill"
                            style={{ width: `${Math.max(2, Math.min(100, item.importance * 100))}%` }}
                          />
                        </span>
                        <span className="importance-value">{item.importance.toFixed(3)}</span>
                      </div>
                    ))}
                  </div>
                )}
                <div className="api-endpoint">
                  <code>POST {endpoint}</code>
                  <button
                    type="button"
                    className="ghost small"
                    onClick={() => copyText(endpoint, "Endpoint")}
                  >
                    Копировать URL
                  </button>
                </div>
                <div className="muted small">
                  Тело запроса: один объект-признак, список объектов или{' '}
                  <code>{'{"records": [...]}'}</code>. Ответ содержит <code>predictions</code>
                  {selected.task === "classification" ? ', probabilities и classes' : ''}.
                </div>
                <div className="api-endpoint">
                  <code>POST {endpoint}/csv</code>
                  <button
                    type="button"
                    className="ghost small"
                    onClick={() => copyText(endpoint + "/csv", "CSV endpoint")}
                  >
                    Копировать CSV URL
                  </button>
                </div>
                <div className="muted small">
                  Пакетный CSV или JSONL: отправьте файл в поле <code>file</code> (multipart) или
                  текстом с <code>Content-Type: text/csv</code> / <code>application/x-ndjson</code>.
                  В ответе — исходные колонки, <code>prediction</code>
                  {selected.task === "classification" ? ' и <code>proba_&lt;класс&gt;</code>' : ''}.
                </div>
                <label className="field">
                  <span className="field-label">Тело запроса (JSON)</span>
                  <textarea
                    className="mono"
                    rows={5}
                    value={bodyText}
                    onChange={(e) => setBodyText(e.target.value)}
                  />
                </label>
                <div className="modal-actions model-actions-row">
                  {copyStatus && <span className="muted small">{copyStatus}</span>}
                  <button type="button" className="small" onClick={() => copyText(curl, "curl")}>
                    Копировать curl
                  </button>
                  <button type="button" className="primary small" onClick={testApi} disabled={busy}>
                    {busy ? "Проверка…" : "Проверить API"}
                  </button>
                </div>
                {err && <div className="box error">{err}</div>}
                {result && <pre className="code-block model-api-result">{result}</pre>}
                {historyEntries.length > 0 && (
                  <div className="prediction-history">
                    <div className="section-title">Последние предсказания (в памяти)</div>
                    {historyEntries.map((h, idx) => (
                      <button
                        type="button"
                        key={`${h.time}-${idx}`}
                        className="prediction-history-row"
                        title="Показать этот запрос и ответ"
                        onClick={() => {
                          setBodyText(h.request);
                          setResult(h.response);
                        }}
                      >
                        <span className="muted small">{formatTime(h.time)}</span>
                        <span>{h.summary}</span>
                      </button>
                    ))}
                  </div>
                )}
                <div className="model-batch">
                  <div className="section-title">Пакетный инференс файлом</div>
                  <div className="muted small">
                    Загрузите CSV или JSONL (до 5 МБ и 10000 строк) — ответ можно скачать как CSV.
                  </div>
                  <div className="modal-actions">
                    <label className="ghost-link small model-upload">
                      {batchBusy ? "Обработка…" : "Выбрать CSV / JSONL"}
                      <input
                        type="file"
                        accept=".csv,.jsonl,.ndjson,text/csv,application/x-ndjson"
                        disabled={batchBusy}
                        onChange={(e) => {
                          const file = e.target.files?.[0];
                          e.target.value = "";
                          if (file) void testBatch(file);
                        }}
                      />
                    </label>
                    {batchText && (
                      <button type="button" className="ghost small" onClick={downloadBatch}>
                        Скачать CSV
                      </button>
                    )}
                  </div>
                  {batchErr && <div className="box error">{batchErr}</div>}
                  {batchText && <pre className="code-block model-api-result">{batchText}</pre>}
                </div>
                <details className="model-curl">
                  <summary>Пример curl</summary>
                  <div className="code-example">
                    <button type="button" className="ghost small" onClick={() => copyText(curl, "curl")}>
                      Копировать
                    </button>
                    <pre className="code-block">{curl}</pre>
                  </div>
                </details>
                <details className="model-curl">
                  <summary>Пример Python (requests)</summary>
                  <div className="code-example">
                    <button type="button" className="ghost small" onClick={() => copyText(pythonCode, "Python-пример")}>
                      Копировать
                    </button>
                    <pre className="code-block">{pythonCode}</pre>
                  </div>
                </details>
                <details className="model-curl">
                  <summary>Пример JavaScript (fetch)</summary>
                  <div className="code-example">
                    <button type="button" className="ghost small" onClick={() => copyText(jsCode, "JS-пример")}>
                      Копировать
                    </button>
                    <pre className="code-block">{jsCode}</pre>
                  </div>
                </details>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
