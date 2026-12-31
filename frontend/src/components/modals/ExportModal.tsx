import { errorMessage } from "../../api";
import { Icon } from "../ui";
import { useI18n } from "../../i18n";

export default function ExportModal({
  projectId,
  exportCode,
  exportCopyStatus,
  exportFailed,
  setExportCopyStatus,
  onClose,
}: {
  projectId: string;
  exportCode: string;
  exportCopyStatus: string;
  exportFailed: boolean;
  setExportCopyStatus: (value: string) => void;
  onClose: () => void;
}) {
  const { t } = useI18n();
  return (
        <div className="modal-backdrop" onClick={onClose}>
          <div className="modal wide" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <div>
                <h3>{t("export.title")}</h3>
                <p className="modal-subtitle">{t("export.subtitle")}</p>
              </div>
              <div className="modal-actions">
                {exportCopyStatus && <span className="muted small">{exportCopyStatus}</span>}
                <button
                  disabled={exportCode === t("common.loading") || exportFailed}
                  onClick={async () => {
                    try {
                      if (!navigator.clipboard?.writeText) throw new Error(t("common.clipboardUnavailable"));
                      await navigator.clipboard.writeText(exportCode);
                      setExportCopyStatus(t("export.copyCode"));
                    } catch (e) {
                      setExportCopyStatus(t("common.copyFailed", { msg: errorMessage(e) }));
                    }
                  }}
                >
                  <Icon name="layers" size={14} />
                  {t("export.copy")}
                </button>
                <button
                  className="primary"
                  disabled={exportCode === t("common.loading") || exportFailed}
                  onClick={() => {
                    const blob = new Blob([exportCode], { type: "text/x-python" });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement("a");
                    a.href = url;
                    a.download = `ml_pipeline_${projectId}.py`;
                    a.click();
                    setTimeout(() => URL.revokeObjectURL(url), 0);
                  }}
                >
                  {t("export.downloadPy")}
                </button>
                <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>
                  <Icon name="close" size={16} />
                </button>
              </div>
            </div>
            <pre className="code-block">{exportCode}</pre>
          </div>
        </div>
  );
}
