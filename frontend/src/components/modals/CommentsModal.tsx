import { useCallback, useEffect, useState } from "react";
import { api, errorMessage, formatTime, ProjectComment } from "../../api";
import { useI18n } from "../../i18n";

export default function CommentsModal({
  projectId,
  projectName,
  currentUserId,
  canModerate,
  onClose,
}: {
  projectId: string;
  projectName: string;
  currentUserId?: string;
  canModerate: boolean;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const [comments, setComments] = useState<ProjectComment[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setComments(await api<ProjectComment[]>(`/api/projects/${projectId}/comments`));
  }, [projectId]);

  useEffect(() => {
    load()
      .catch((e) => setError(errorMessage(e)))
      .finally(() => setLoading(false));
  }, [load]);

  const send = async () => {
    const value = text.trim();
    if (!value) return;
    setBusy(true);
    setError("");
    try {
      await api(`/api/projects/${projectId}/comments`, {
        method: "POST",
        body: JSON.stringify({ text: value }),
      });
      setText("");
      await load();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (id: number) => {
    if (!window.confirm(t("comments.deleteConfirm"))) return;
    setBusy(true);
    setError("");
    try {
      await api(`/api/projects/${projectId}/comments/${id}`, { method: "DELETE" });
      await load();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal comments-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{t("comments.title")}</h3>
            <p className="modal-subtitle">{t("comments.subtitle", { project: projectName })}</p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>×</button>
        </div>
        {error && <div className="box error">{error}</div>}
        <div className="comments-list">
          {loading && <div className="muted small">{t("common.loading")}</div>}
          {!loading && !comments.length && <div className="muted small">{t("comments.empty")}</div>}
          {comments.map((c) => {
            const mine = Boolean(currentUserId && c.user_id === currentUserId);
            return (
              <div className={`comment-row ${mine ? "mine" : ""}`} key={c.id}>
                <div className="comment-head">
                  <span className="user-avatar small">{c.author.slice(0, 1).toUpperCase()}</span>
                  <span className="comment-author">{c.author}</span>
                  <span className="comment-time">{formatTime(c.created_at)}</span>
                  {(mine || canModerate) && (
                    <button className="ghost small danger-text comment-delete" disabled={busy} onClick={() => remove(c.id)}>
                      {t("common.delete")}
                    </button>
                  )}
                </div>
                <div className="comment-text">{c.text}</div>
              </div>
            );
          })}
        </div>
        <div className="comment-compose">
          <textarea
            value={text}
            rows={3}
            maxLength={2000}
            placeholder={t("comments.placeholder")}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send();
            }}
          />
          <div className="comment-compose-foot">
            <span className="muted small">{t("comments.hint", { count: text.length })}</span>
            <button className="primary small" disabled={busy || !text.trim()} onClick={send}>{t("comments.send")}</button>
          </div>
        </div>
      </div>
    </div>
  );
}
