import { errorMessage } from "../../api";
import { Icon } from "../ui";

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
  return (
        <div className="modal-backdrop" onClick={onClose}>
          <div className="modal wide" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <div>
                <h3>Экспорт Python</h3>
                <p className="modal-subtitle">Тот же код, который выполняет runtime. Запускается без ML Studio.</p>
              </div>
              <div className="modal-actions">
                {exportCopyStatus && <span className="muted small">{exportCopyStatus}</span>}
                <button
                  disabled={exportCode === "Загрузка…" || exportFailed}
                  onClick={async () => {
                    try {
                      if (!navigator.clipboard?.writeText) throw new Error("буфер обмена недоступен");
                      await navigator.clipboard.writeText(exportCode);
                      setExportCopyStatus("Код скопирован");
                    } catch (e) {
                      setExportCopyStatus("Не удалось скопировать: " + errorMessage(e));
                    }
                  }}
                >
                  <Icon name="layers" size={14} />
                  Копировать
                </button>
                <button
                  className="primary"
                  disabled={exportCode === "Загрузка…" || exportFailed}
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
                  Скачать .py
                </button>
                <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>
                  <Icon name="close" size={16} />
                </button>
              </div>
            </div>
            <pre className="code-block">{exportCode}</pre>
          </div>
        </div>
  );
}
