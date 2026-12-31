import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  ApiError,
  DatasetInfo,
  DatasetPreview,
  deleteDataset,
  errorMessage,
  formatTime,
  listDatasets,
  previewDataset,
  TeamInfo,
  uploadDataset,
} from "../../api";
import { formatCell } from "../../lib/graph";
import { useI18n } from "../../i18n";
import { Icon } from "../ui";

function formatBytes(bytes: number): string {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const idx = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  const value = bytes / 1024 ** idx;
  return `${value.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
}

export default function DatasetsModal({
  onClose,
  onChanged,
}: {
  onClose: () => void;
  onChanged?: () => void;
}) {
  const { t, plural, locale } = useI18n();
  const [datasets, setDatasets] = useState<DatasetInfo[]>([]);
  const [teams, setTeams] = useState<TeamInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [teamFilter, setTeamFilter] = useState("all");
  const [teamId, setTeamId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [uploading, setUploading] = useState(false);
  const [previewId, setPreviewId] = useState("");
  const [preview, setPreview] = useState<DatasetPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);
  const previewReqRef = useRef(0);

  const editableTeams = teams.filter((team) => team.my_role === "owner" || team.my_role === "editor");

  const loadDatasets = useCallback(async () => {
    setLoading(true);
    try {
      const list = await listDatasets();
      setDatasets(list);
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }, []);

  const loadTeams = useCallback(async () => {
    try {
      const list = await api<TeamInfo[]>("/api/teams");
      setTeams(list);
      const editable = list.filter((team) => team.my_role === "owner" || team.my_role === "editor");
      setTeamId((current) =>
        current && editable.some((team) => team.id === current)
          ? current
          : editable.find((team) => team.id === "default")?.id || editable[0]?.id || ""
      );
    } catch {
      setTeams([]);
    }
  }, []);

  useEffect(() => {
    loadTeams();
    loadDatasets();
  }, [loadTeams, loadDatasets]);

  const mapError = (e: unknown, badRequestKey: string, notFoundKey: string): string => {
    if (e instanceof ApiError) {
      if (e.status === 413) return t("datasets.errorTooLarge");
      if (e.status === 403) return t("datasets.errorForbidden");
      if (e.status === 404) return t(notFoundKey);
      if (e.status === 400) return t(badRequestKey);
    }
    return errorMessage(e);
  };

  const upload = async () => {
    setError("");
    setNotice("");
    if (!file) {
      setError(t("datasets.errorEmptyFile"));
      return;
    }
    if (!teamId) return;
    setUploading(true);
    try {
      const created = await uploadDataset(file, { name, teamId });
      setNotice(t("datasets.uploaded", { name: created.name || created.id }));
      setFile(null);
      setName("");
      if (fileRef.current) fileRef.current.value = "";
      await loadDatasets();
      onChanged?.();
    } catch (e) {
      setError(mapError(e, "datasets.errorFormat", "datasets.errorTeamMissing"));
    } finally {
      setUploading(false);
    }
  };

  const openPreview = async (dataset: DatasetInfo) => {
    const requestId = ++previewReqRef.current;
    setPreviewId(dataset.id);
    setPreview(null);
    setPreviewError("");
    setPreviewLoading(true);
    try {
      const result = await previewDataset(dataset.id, 50);
      if (requestId !== previewReqRef.current) return;
      setPreview(result);
    } catch (e) {
      if (requestId !== previewReqRef.current) return;
      setPreviewError(mapError(e, "datasets.previewError", "datasets.errorDatasetMissing"));
    } finally {
      if (requestId === previewReqRef.current) setPreviewLoading(false);
    }
  };

  const closePreview = () => {
    previewReqRef.current += 1;
    setPreviewId("");
    setPreview(null);
    setPreviewError("");
    setPreviewLoading(false);
  };

  const removeDataset = async (dataset: DatasetInfo) => {
    const label = dataset.name || dataset.id;
    if (!window.confirm(t("datasets.deleteConfirm", { name: label }))) return;
    setError("");
    setNotice("");
    try {
      await deleteDataset(dataset.id);
      setNotice(t("datasets.deleted"));
      if (previewId === dataset.id) closePreview();
      await loadDatasets();
      onChanged?.();
    } catch (e) {
      setError(mapError(e, "datasets.errorOperation", "datasets.errorDatasetMissing"));
    }
  };

  const visibleDatasets = datasets.filter(
    (dataset) => teamFilter === "all" || (dataset.team_id || "default") === teamFilter
  );
  const previewInfo = datasets.find((dataset) => dataset.id === previewId);
  const teamName = (dataset: DatasetInfo) =>
    dataset.team_name ||
    teams.find((team) => team.id === (dataset.team_id || "default"))?.name ||
    dataset.team_id ||
    "default";

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal wide datasets-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{t("datasets.title")}</h3>
            <p className="modal-subtitle">{t("datasets.subtitle")}</p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>
            <Icon name="close" size={16} />
          </button>
        </div>

        {(error || loadFailed || notice) && (
          <div className={`box ${error || loadFailed ? "error" : "ok"}`}>
            {error || (loadFailed ? t("datasets.loadError") : notice)}
          </div>
        )}

        <form
          className="dataset-upload"
          onSubmit={(e) => {
            e.preventDefault();
            upload();
          }}
        >
          <label className="field">
            <span className="field-label">{t("datasets.fileLabel")}</span>
            <input
              ref={fileRef}
              type="file"
              accept=".csv,.parquet"
              disabled={uploading}
              onChange={(e) => setFile(e.target.files?.[0] || null)}
            />
          </label>
          <label className="field">
            <span className="field-label">{t("datasets.nameLabel")}</span>
            <input
              value={name}
              disabled={uploading}
              placeholder={t("datasets.namePlaceholder")}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label className="field">
            <span className="field-label">{t("common.team")}</span>
            <select
              value={teamId}
              disabled={uploading || !editableTeams.length}
              onChange={(e) => setTeamId(e.target.value)}
            >
              {editableTeams.map((team) => (
                <option key={team.id} value={team.id}>{team.name}</option>
              ))}
            </select>
          </label>
          <button
            type="submit"
            className="primary"
            disabled={uploading || !file || !teamId}
          >
            <Icon name="upload" size={14} />
            {uploading ? t("datasets.uploading") : t("datasets.upload")}
          </button>
        </form>
        <div className="muted small dataset-upload-hint">
          {editableTeams.length ? t("datasets.uploadHint") : t("datasets.noEditableTeams")}
        </div>

        <div className="datasets-toolbar">
          <div className="section-title">{t("datasets.listTitle")}</div>
          <div className="datasets-toolbar-actions">
            {teams.length > 0 && (
              <select
                value={teamFilter}
                aria-label={t("datasets.filterAria")}
                onChange={(e) => setTeamFilter(e.target.value)}
              >
                <option value="all">{t("datasets.allTeams")}</option>
                {teams.map((team) => (
                  <option key={team.id} value={team.id}>{team.name}</option>
                ))}
              </select>
            )}
            <button
              type="button"
              className="ghost small"
              onClick={() => loadDatasets()}
              disabled={loading}
            >
              <Icon name="refresh" size={14} />
              {t("common.refresh")}
            </button>
          </div>
        </div>

        <div className="datasets-table-wrap">
          <table className="datasets-table">
            <thead>
              <tr>
                <th>{t("datasets.colName")}</th>
                <th>{t("datasets.colTeam")}</th>
                <th>{t("datasets.colFormat")}</th>
                <th>{t("datasets.colRows")}</th>
                <th>{t("datasets.colColumns")}</th>
                <th>{t("datasets.colSize")}</th>
                <th>{t("datasets.colCreated")}</th>
                <th>{t("datasets.colActions")}</th>
              </tr>
            </thead>
            <tbody>
              {visibleDatasets.map((dataset) => (
                <tr key={dataset.id} className={previewId === dataset.id ? "selected" : ""}>
                  <td>
                    <strong>{dataset.name || dataset.id}</strong>
                    <div className="muted small mono">{dataset.id}</div>
                  </td>
                  <td>{teamName(dataset)}</td>
                  <td><span className="pill">{String(dataset.format || "").toUpperCase()}</span></td>
                  <td>{Number(dataset.rows || 0).toLocaleString(locale)}</td>
                  <td>{dataset.columns?.length ?? 0}</td>
                  <td>{formatBytes(dataset.size_bytes)}</td>
                  <td>{formatTime(dataset.created_at)}</td>
                  <td>
                    <div className="datasets-actions">
                      <button
                        type="button"
                        className="ghost small"
                        onClick={() => openPreview(dataset)}
                      >
                        {t("datasets.preview")}
                      </button>
                      {dataset.my_role !== "viewer" && (
                        <button
                          type="button"
                          className="ghost small danger-text"
                          onClick={() => removeDataset(dataset)}
                        >
                          {t("common.delete")}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {loading && !datasets.length && (
            <div className="muted small dataset-empty">{t("common.loading")}</div>
          )}
          {!loading && !loadFailed && !visibleDatasets.length && (
            <div className="muted small dataset-empty">{t("datasets.empty")}</div>
          )}
        </div>

        {previewId && (
          <div className="dataset-preview">
            <div className="dataset-preview-head">
              <div className="section-title">
                {t("datasets.previewTitle", {
                  name: preview?.name || previewInfo?.name || previewId,
                })}
              </div>
              <button type="button" className="ghost small" onClick={closePreview}>
                <Icon name="close" size={13} />
                {t("common.close")}
              </button>
            </div>
            {previewLoading && (
              <div className="muted small"><span className="spinner" /> {t("datasets.previewLoading")}</div>
            )}
            {!previewLoading && previewError && <div className="box error">{previewError}</div>}
            {!previewLoading && !previewError && preview && (
              <>
                <div className="preview-meta">
                  <span className="meta-chip">
                    <Icon name="layers" size={12} /> {plural("rows", preview.total_rows)}
                  </span>
                  <span className="meta-chip">
                    {t("datasets.previewShown", {
                      shown: preview.rows?.length || 0,
                      total: preview.total_rows,
                    })}
                  </span>
                  <span className="meta-chip">
                    {plural("columns", preview.columns?.length || 0)}
                  </span>
                </div>
                {!(preview.rows || []).length ? (
                  <div className="muted small">{t("datasets.previewEmpty")}</div>
                ) : (
                  <div className="table-scroll">
                    <table className="preview-table">
                      <thead>
                        <tr>
                          {(preview.columns || []).map((column) => (
                            <th key={column.name} title={column.type}>{column.name}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {(preview.rows || []).map((row, rowIndex) => (
                          <tr key={rowIndex}>
                            {row.map((value, columnIndex) => (
                              <td
                                key={columnIndex}
                                className={value === null || value === undefined ? "cell-null" : ""}
                              >
                                {formatCell(value)}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
