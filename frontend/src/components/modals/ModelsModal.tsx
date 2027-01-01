import { useEffect, useState } from "react";
import { api, csrfHeaders, errorFromText, errorMessage, formatTime, LineageItem, ModelLineage, readError, SavedModel, ServiceTokenInfo } from "../../api";
import { Icon } from "../ui";
import { useI18n } from "../../i18n";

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
  const { t } = useI18n();
  const [selectedId, setSelectedId] = useState<string>(models[0]?.id || "");
  const [stageBusy, setStageBusy] = useState(false);
  const [lineageOpen, setLineageOpen] = useState(false);
  const [lineage, setLineage] = useState<ModelLineage | null>(null);
  const [lineageLoading, setLineageLoading] = useState(false);
  const [lineageErr, setLineageErr] = useState("");
  const [serviceTokens, setServiceTokens] = useState<ServiceTokenInfo[]>([]);
  const [svcName, setSvcName] = useState("");
  const [svcScope, setSvcScope] = useState<"team" | "model">("team");
  const [svcDays, setSvcDays] = useState("");
  const [svcBusy, setSvcBusy] = useState(false);
  const [svcErr, setSvcErr] = useState("");
  const [svcNotice, setSvcNotice] = useState("");
  const [createdSvcToken, setCreatedSvcToken] = useState("");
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
    setLineage(null);
    setLineageOpen(false);
    setLineageErr("");
    setSvcErr("");
    setSvcNotice("");
    setCreatedSvcToken("");
    setSvcName("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected?.id]);

  useEffect(() => {
    if (!selected) {
      setServiceTokens([]);
      return;
    }
    let cancelled = false;
    const teamId = selected.team_id || "default";
    api<ServiceTokenInfo[]>(`/api/service-tokens?team_id=${encodeURIComponent(teamId)}`)
      .then((list) => {
        if (!cancelled) setServiceTokens(list);
      })
      .catch((e) => {
        if (!cancelled) {
          setServiceTokens([]);
          setSvcErr(errorMessage(e));
        }
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected?.id, selected?.team_id]);

  async function loadServiceTokens() {
    if (!selected) return;
    const teamId = selected.team_id || "default";
    try {
      setServiceTokens(await api<ServiceTokenInfo[]>(`/api/service-tokens?team_id=${encodeURIComponent(teamId)}`));
    } catch (e) {
      setSvcErr(errorMessage(e));
    }
  }

  async function createServiceToken() {
    if (!selected || !svcName.trim()) return;
    setSvcBusy(true);
    setSvcErr("");
    setSvcNotice("");
    setCreatedSvcToken("");
    try {
      const payload: Record<string, unknown> = {
        team_id: selected.team_id || "default",
        name: svcName.trim(),
      };
      if (svcScope === "model") payload.model_id = selected.id;
      if (svcDays) payload.expires_in_days = Number(svcDays);
      const res = await api<{ token: string; service_token: ServiceTokenInfo; id: string }>("/api/service-tokens", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setCreatedSvcToken(res.token);
      setSvcName("");
      await loadServiceTokens();
    } catch (e) {
      setSvcErr(errorMessage(e));
    } finally {
      setSvcBusy(false);
    }
  }

  async function revokeServiceToken(token: ServiceTokenInfo) {
    if (!token.revoked_at && !window.confirm(t("model.svcRevokeConfirm", { name: token.name }))) return;
    setSvcBusy(true);
    setSvcErr("");
    setSvcNotice("");
    try {
      await api(`/api/service-tokens/${token.id}`, { method: "DELETE" });
      if (createdSvcToken) setCreatedSvcToken("");
      setSvcNotice(t("model.svcRevoked"));
      await loadServiceTokens();
    } catch (e) {
      setSvcErr(errorMessage(e));
    } finally {
      setSvcBusy(false);
    }
  }

  async function copyServiceToken() {
    if (!createdSvcToken) return;
    try {
      if (!navigator.clipboard?.writeText) throw new Error(t("common.clipboardUnavailable"));
      await navigator.clipboard.writeText(createdSvcToken);
      setSvcNotice(t("model.svcCopied"));
    } catch (e) {
      setSvcNotice(t("common.copyFailed", { msg: errorMessage(e) }));
    }
  }

  async function changeStage(stage: string) {
    if (!selected) return;
    setStageBusy(true);
    setErr("");
    try {
      await api(`/api/models/${selected.id}`, {
        method: "PATCH",
        body: JSON.stringify({ stage }),
      });
      await onRefresh();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setStageBusy(false);
    }
  }

  async function toggleLineage() {
    if (!selected) return;
    if (lineageOpen) {
      setLineageOpen(false);
      return;
    }
    setLineageOpen(true);
    setLineageLoading(true);
    setLineageErr("");
    try {
      setLineage(await api<ModelLineage>(`/api/models/${selected.id}/lineage`));
    } catch (e) {
      setLineage(null);
      setLineageErr(errorMessage(e));
    } finally {
      setLineageLoading(false);
    }
  }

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
    const next = window.prompt(t("model.promptDescription"), selected.description || "");
    if (next === null) return;
    await patchModel({ description: next });
  }

  async function editTags() {
    if (!selected) return;
    const next = window.prompt(t("model.promptTags"), (selected.tags || []).join(", "));
    if (next === null) return;
    const tags = next
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);
    await patchModel({ tags });
  }

  async function renameSelected() {
    if (!selected) return;
    const next = window.prompt(t("model.promptName"), selected.name);
    if (next === null) return;
    const name = next.trim();
    if (!name) {
      setErr(t("model.nameEmpty"));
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
    const isProduction = (selected.stage || "development") === "production";
    const message = isProduction
      ? t("model.deleteProductionConfirm", { name: selected.name })
      : t("model.deleteConfirm", { name: selected.name });
    if (!window.confirm(message)) return;
    setErr("");
    try {
      await api(`/api/models/${selected.id}${isProduction ? "?confirm_production=true" : ""}`, { method: "DELETE" });
      await onRefresh();
      setResult("");
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  const stageLabel = (stage?: string | null) => t(`stage.${stage || "development"}`);
  const lineageNode = (item: LineageItem) => (
    <button
      type="button"
      key={item.id}
      className={`lineage-node${selected?.id === item.id ? " current" : ""}`}
      onClick={() => {
        if (models.some((m) => m.id === item.id)) {
          setQuery("");
          setSelectedId(item.id);
        }
      }}
    >
      <strong>{item.name}</strong>
      <span className="muted small">v{item.version} · {stageLabel(item.stage)}</span>
      <span className="muted small">{formatTime(item.created_at)}</span>
    </button>
  );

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
      if (!res.ok) throw new Error(errorFromText(text, res.status));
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
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  async function copyText(text: string, label: string) {
    try {
      if (!navigator.clipboard?.writeText) throw new Error(t("common.clipboardUnavailable"));
      await navigator.clipboard.writeText(text);
      setCopyStatus(t("model.copyStatus", { label }));
    } catch (e) {
      setCopyStatus(t("common.copyFailed", { msg: errorMessage(e) }));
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
        ? t("model.predictionsSummary", { count: predictions.length, preview, more: predictions.length > 3 ? "…" : "" })
        : t("model.responseReceived");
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
            <h3>{t("model.title")}</h3>
            <p className="modal-subtitle">
              {t("model.subtitle")}
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>
            <Icon name="close" size={16} />
          </button>
        </div>
        {!models.length ? (
          <div className="muted">
            {t("model.empty")}
          </div>
        ) : (
          <div className="models-layout">
            <div className="models-list">
              <input
                className="models-search"
                type="search"
                placeholder={t("model.searchPlaceholder")}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <a
                className="ghost-link small"
                href="/api/models/export/json"
                download="mlstudio_models.json"
              >
                {t("model.exportMetadata")}
              </a>
              {visible.length === 0 && <div className="muted small">{t("model.notFound")}</div>}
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
                    <span className={`stage-badge stage-${m.stage || "development"}`}>{stageLabel(m.stage)}</span>{" "}
                    {m.task === "classification" ? t("task.classification") : t("task.regression")} · {m.created_at?.slice(0, 16).replace("T", " ")}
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
                      {selected.parent_model_id ? t("model.parentSuffix", { id: selected.parent_model_id }) : ""} · → {selected.target}
                      {selected.team_name ? t("model.teamSuffix", { team: selected.team_name }) : ""}
                    </span>
                    <label className="stage-select">
                      <span className="muted small">{t("model.stageLabel")}</span>
                      <select
                        value={selected.stage || "development"}
                        disabled={stageBusy}
                        onChange={(e) => changeStage(e.target.value)}
                      >
                        <option value="development">{stageLabel("development")}</option>
                        <option value="staging">{stageLabel("staging")}</option>
                        <option value="production">{stageLabel("production")}</option>
                      </select>
                    </label>
                    <button
                      type="button"
                      className="ghost small"
                      onClick={toggleLineage}
                      title={t("model.lineageTitle")}
                    >
                      {t("model.lineageButton")}
                    </button>
                    <a
                      className="ghost-link small"
                      href={`/api/models/${selected.id}/download`}
                      download
                      title={t("model.downloadTitle")}
                    >
                      {t("common.download")}
                    </a>
                    <button type="button" className="ghost small" onClick={renameSelected}>
                      {t("model.rename")}
                    </button>
                    <button type="button" className="ghost small" onClick={editDescription}>
                      {t("model.description")}
                    </button>
                    <button type="button" className="ghost small" onClick={editTags}>
                      {t("model.tags")}
                    </button>
                    <button type="button" className="ghost small" onClick={duplicateSelected}>
                      {t("model.duplicate")}
                    </button>
                    <button type="button" className="ghost danger-text small" onClick={deleteSelected}>
                      {t("common.delete")}
                    </button>
                  </div>
                </div>
                {lineageOpen && (
                  <div className="lineage-panel">
                    <div className="section-heading">
                      <div className="section-title">{t("model.lineageTitle")}</div>
                      <button type="button" className="ghost small" onClick={() => setLineageOpen(false)}>
                        {t("common.close")}
                      </button>
                    </div>
                    {lineageLoading && <div className="muted small">{t("common.loading")}</div>}
                    {lineageErr && <div className="box error">{lineageErr}</div>}
                    {lineage && !lineageLoading && (
                      <div className="lineage-tree">
                        {lineage.ancestors.length > 0 && (
                          <div className="lineage-group">
                            <span className="lineage-label">{t("model.lineageAncestors")}</span>
                            <div className="lineage-row">
                              {lineage.ancestors.map((item) => lineageNode(item))}
                            </div>
                          </div>
                        )}
                        <div className="lineage-group">
                          <span className="lineage-label">{t("model.lineageCurrent")}</span>
                          <div className="lineage-row">{lineageNode(lineage.model)}</div>
                        </div>
                        {lineage.children.length > 0 && (
                          <div className="lineage-group">
                            <span className="lineage-label">{t("model.lineageChildren")}</span>
                            <div className="lineage-row">
                              {lineage.children.map((item) => lineageNode(item))}
                            </div>
                          </div>
                        )}
                        {lineage.descendants.length > lineage.children.length && (
                          <div className="lineage-group">
                            <span className="lineage-label">{t("model.lineageDescendants")}</span>
                            <div className="lineage-row">
                              {lineage.descendants.map((item) => lineageNode(item))}
                            </div>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}
                {selected.description && (
                  <div className="model-description">{selected.description}</div>
                )}
                {(selected.tags || []).length > 0 && (
                  <div className="model-features">
                    <span className="muted small">{t("model.tagsLabel")}</span>
                    {(selected.tags || []).map((t) => (
                      <span className="tag-chip" key={t}>{t}</span>
                    ))}
                  </div>
                )}
                <div className="model-features">
                  <span className="muted small">{t("model.features")}</span>
                  {(selected.features || []).map((f) => (
                    <span className="feature-chip" key={f}>{f}</span>
                  ))}
                </div>
                {((selected.seed !== undefined && selected.seed !== null) ||
                  Object.keys(selected.hyperparams || {}).length > 0) && (
                  <div className="model-features">
                    <span className="muted small">{t("model.training")}</span>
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
                    <div className="muted small">{t("model.evalMetrics")}</div>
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
                    <div className="muted small">{t("model.oofMetrics")}</div>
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
                    <div className="muted small">{t("model.featureImportance")}</div>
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
                    onClick={() => copyText(endpoint, t("model.copyEndpoint"))}
                  >
                    {t("model.copyUrl")}
                  </button>
                </div>
                <div className="muted small">
                  {t("model.requestBodyBefore")}<code>{'{"records": [...]}'}</code>{t("model.requestBodyMiddle")}<code>predictions</code>
                  {selected.task === "classification" ? t("model.requestBodyClassSuffix") : ""}.
                </div>
                <div className="api-endpoint">
                  <code>POST {endpoint}/csv</code>
                  <button
                    type="button"
                    className="ghost small"
                    onClick={() => copyText(endpoint + "/csv", t("model.copyCsvEndpoint"))}
                  >
                    {t("model.copyCsvUrl")}
                  </button>
                </div>
                <div className="muted small">
                  {t("model.batchIntroBefore")}<code>file</code>{t("model.batchIntroAfterField")}
                  <code>Content-Type: text/csv</code> / <code>application/x-ndjson</code>{t("model.batchResponseBefore")}<code>prediction</code>
                  {selected.task === "classification" ? <>{t("model.batchAnd")}<code>{t("model.batchProba")}</code></> : ""}.
                </div>
                <label className="field">
                  <span className="field-label">{t("model.requestBodyLabel")}</span>
                  <textarea
                    className="mono"
                    rows={5}
                    value={bodyText}
                    onChange={(e) => setBodyText(e.target.value)}
                  />
                </label>
                <div className="modal-actions model-actions-row">
                  {copyStatus && <span className="muted small">{copyStatus}</span>}
                  <button type="button" className="small" onClick={() => copyText(curl, t("model.copyCurl"))}>
                    {t("export.copy")} {t("model.copyCurl")}
                  </button>
                  <button type="button" className="primary small" onClick={testApi} disabled={busy}>
                    {busy ? t("model.testing") : t("model.testApi")}
                  </button>
                </div>
                {err && <div className="box error">{err}</div>}
                {result && <pre className="code-block model-api-result">{result}</pre>}
                {historyEntries.length > 0 && (
                  <div className="prediction-history">
                    <div className="section-title">{t("model.historyTitle")}</div>
                    {historyEntries.map((h, idx) => (
                      <button
                        type="button"
                        key={`${h.time}-${idx}`}
                        className="prediction-history-row"
                        title={t("model.historyRowTitle")}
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
                  <div className="section-title">{t("model.batchTitle")}</div>
                  <div className="muted small">
                    {t("model.batchHint")}
                  </div>
                  <div className="modal-actions">
                    <label className="ghost-link small model-upload">
                      {batchBusy ? t("model.batchProcessing") : t("model.batchChoose")}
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
                        {t("common.downloadCsv")}
                      </button>
                    )}
                  </div>
                  {batchErr && <div className="box error">{batchErr}</div>}
                  {batchText && <pre className="code-block model-api-result">{batchText}</pre>}
                </div>
                <div className="model-service-tokens">
                  <div className="section-title">{t("model.svcTitle")}</div>
                  <div className="muted small">{t("model.svcHint")}</div>
                  {svcErr && <div className="box error">{svcErr}</div>}
                  {svcNotice && <div className="box ok">{svcNotice}</div>}
                  {createdSvcToken && (
                    <div className="token-created">
                      <div className="muted small">{t("model.svcCreatedHint")}</div>
                      <div className="token-created-row">
                        <input
                          readOnly
                          value={createdSvcToken}
                          onFocus={(e) => e.target.select()}
                          aria-label={t("model.svcTokenAria")}
                        />
                        <button type="button" className="primary small" onClick={copyServiceToken}>
                          {t("account.copy")}
                        </button>
                      </div>
                    </div>
                  )}
                  <div className="svc-create">
                    <input
                      value={svcName}
                      maxLength={80}
                      placeholder={t("model.svcNamePlaceholder")}
                      onChange={(e) => setSvcName(e.target.value)}
                      aria-label={t("model.svcNameAria")}
                    />
                    <select value={svcScope} onChange={(e) => setSvcScope(e.target.value as "team" | "model")}>
                      <option value="team">{t("model.svcScopeTeam")}</option>
                      <option value="model">{t("model.svcScopeModel")}</option>
                    </select>
                    <select value={svcDays} onChange={(e) => setSvcDays(e.target.value)}>
                      <option value="">{t("model.svcTtlNone")}</option>
                      <option value="30">{t("account.ttl30")}</option>
                      <option value="90">{t("account.ttl90")}</option>
                      <option value="365">{t("account.ttl365")}</option>
                    </select>
                    <button
                      type="button"
                      className="primary small"
                      disabled={svcBusy || !svcName.trim()}
                      onClick={createServiceToken}
                    >
                      {t("model.svcCreate")}
                    </button>
                  </div>
                  <div className="muted small">
                    {t("model.svcUsageBefore")}<code>Authorization: Bearer &lt;{t("model.svcTokenWord")}&gt;</code>
                  </div>
                  <div className="member-list">
                    {!serviceTokens.length && <div className="muted small">{t("model.svcEmpty")}</div>}
                    {serviceTokens.map((tok) => (
                      <div className={`member-row${tok.revoked_at ? " revoked" : ""}`} key={tok.id}>
                        <div className="member-who">
                          <span>{tok.name}</span>
                          <span className="muted small">
                            {tok.model_id
                              ? t("model.svcForModel", { id: tok.model_id })
                              : t("model.svcForTeam")}
                          </span>
                          {tok.revoked_at ? (
                            <span className="role-badge">{t("account.revoked")}</span>
                          ) : tok.expires_at ? (
                            <span className="muted small">{t("model.svcExpires", { time: formatTime(tok.expires_at) })}</span>
                          ) : (
                            <span className="muted small">{t("model.svcNoExpiry")}</span>
                          )}
                        </div>
                        <span className="muted small">
                          {tok.last_used_at
                            ? t("model.svcLastUsed", { time: formatTime(tok.last_used_at) })
                            : t("model.svcNeverUsed")}
                        </span>
                        {!tok.revoked_at && (
                          <button
                            type="button"
                            className="ghost small danger-text"
                            disabled={svcBusy}
                            onClick={() => revokeServiceToken(tok)}
                          >
                            {t("account.revoke")}
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
                <details className="model-curl">
                  <summary>{t("model.curlExample")}</summary>
                  <div className="code-example">
                    <button type="button" className="ghost small" onClick={() => copyText(curl, t("model.copyCurl"))}>
                      {t("export.copy")}
                    </button>
                    <pre className="code-block">{curl}</pre>
                  </div>
                </details>
                <details className="model-curl">
                  <summary>{t("model.pythonExample")}</summary>
                  <div className="code-example">
                    <button type="button" className="ghost small" onClick={() => copyText(pythonCode, t("model.copyPython"))}>
                      {t("export.copy")}
                    </button>
                    <pre className="code-block">{pythonCode}</pre>
                  </div>
                </details>
                <details className="model-curl">
                  <summary>{t("model.jsExample")}</summary>
                  <div className="code-example">
                    <button type="button" className="ghost small" onClick={() => copyText(jsCode, t("model.copyJs"))}>
                      {t("export.copy")}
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
