import { useCallback, useEffect, useState } from "react";
import { api, errorMessage, formatTime, setCsrfToken } from "../../api";
import { useAuth } from "../../AuthGate";

type SessionInfo = {
  id: string;
  created_at: string;
  expires_at: string;
  last_seen_at?: string | null;
  ip?: string | null;
  user_agent?: string;
  is_current: boolean;
};

type ApiTokenInfo = {
  id: string;
  name: string;
  created_at: string;
  expires_at?: string | null;
  last_used_at?: string | null;
  revoked_at?: string | null;
};

export default function AccountModal({ onClose }: { onClose: () => void }) {
  const { user, logout } = useAuth();
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [sessionsError, setSessionsError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [passwordError, setPasswordError] = useState("");
  const [passwordNotice, setPasswordNotice] = useState("");
  const [tokens, setTokens] = useState<ApiTokenInfo[]>([]);
  const [tokenName, setTokenName] = useState("");
  const [tokenDays, setTokenDays] = useState("");
  const [createdToken, setCreatedToken] = useState("");
  const [tokenError, setTokenError] = useState("");
  const [tokenNotice, setTokenNotice] = useState("");

  const loadSessions = useCallback(async () => {
    setSessionsError("");
    try {
      setSessions(await api<SessionInfo[]>("/api/auth/sessions"));
    } catch (e) {
      setSessionsError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, []);

  const loadTokens = useCallback(async () => {
    setTokenError("");
    try {
      setTokens(await api<ApiTokenInfo[]>("/api/auth/tokens"));
    } catch (e) {
      setTokenError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    loadSessions();
    loadTokens();
  }, [loadSessions, loadTokens]);

  const createToken = async () => {
    setTokenError("");
    setTokenNotice("");
    setCreatedToken("");
    setBusy(true);
    try {
      const payload: Record<string, unknown> = { name: tokenName.trim() };
      if (tokenDays) payload.expires_days = Number(tokenDays);
      const res = await api<{ token: string; api_token: ApiTokenInfo }>("/api/auth/tokens", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setCreatedToken(res.token);
      setTokenName("");
      await loadTokens();
    } catch (e) {
      setTokenError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const copyToken = async () => {
    if (!createdToken) return;
    try {
      if (!navigator.clipboard?.writeText) throw new Error("буфер обмена недоступен");
      await navigator.clipboard.writeText(createdToken);
      setTokenNotice("Токен скопирован в буфер обмена");
    } catch (e) {
      setTokenNotice("Не удалось скопировать: " + errorMessage(e));
    }
  };

  const revokeToken = async (token: ApiTokenInfo) => {
    if (!window.confirm(`Отозвать API-токен «${token.name}»? Скрипты с ним перестанут работать.`)) return;
    setTokenError("");
    setBusy(true);
    try {
      await api(`/api/auth/tokens/${token.id}`, { method: "DELETE" });
      await loadTokens();
    } catch (e) {
      setTokenError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (session: SessionInfo) => {
    if (session.is_current) {
      if (!window.confirm("Завершить текущий сеанс? Потребуется снова войти.")) return;
    }
    setBusy(true);
    setSessionsError("");
    try {
      await api<{ ok: boolean; current: boolean }>(`/api/auth/sessions/${session.id}`, { method: "DELETE" });
      if (session.is_current) {
        onClose();
        await logout();
        return;
      }
      await loadSessions();
    } catch (e) {
      setSessionsError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const revokeOthers = async () => {
    setBusy(true);
    setSessionsError("");
    try {
      await api("/api/auth/sessions/revoke-others", { method: "POST" });
      await loadSessions();
    } catch (e) {
      setSessionsError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const changePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setPasswordError("");
    setPasswordNotice("");
    if (newPassword !== confirmPassword) {
      setPasswordError("Новый пароль и подтверждение не совпадают");
      return;
    }
    setBusy(true);
    try {
      const res = await api<{ ok: boolean; csrf_token: string }>("/api/auth/change-password", {
        method: "POST",
        body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
      });
      setCsrfToken(res.csrf_token);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setPasswordNotice("Пароль изменён. Остальные сеансы завершены.");
      await loadSessions();
    } catch (err) {
      setPasswordError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const hasOthers = sessions.some((s) => !s.is_current);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal account-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>Аккаунт</h3>
            <p className="modal-subtitle">
              {user?.username}{user?.role === "admin" ? " · администратор" : ""}
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>×</button>
        </div>

        <div className="account-section">
          <div className="section-heading">
            <div className="section-title">Активные сеансы</div>
            <button className="ghost small" onClick={revokeOthers} disabled={busy || !hasOthers}>
              Завершить другие сеансы
            </button>
          </div>
          {sessionsError && <div className="box error">{sessionsError}</div>}
          <div className="session-list">
            {loading && <div className="muted small">Загрузка…</div>}
            {!loading && !sessions.length && <div className="muted small">Активных сеансов нет.</div>}
            {sessions.map((s) => (
              <div className={`session-row ${s.is_current ? "current" : ""}`} key={s.id}>
                <div className="session-info">
                  <div className="session-title">
                    <span className="session-ip">{s.ip || "IP неизвестен"}</span>
                    {s.is_current && <span className="role-badge">текущий</span>}
                  </div>
                  <div className="muted small">
                    Вход: {formatTime(s.created_at)} · Активность: {s.last_seen_at ? formatTime(s.last_seen_at) : "—"}
                  </div>
                  {s.user_agent && (
                    <div className="session-agent muted small" title={s.user_agent}>{s.user_agent}</div>
                  )}
                </div>
                <button className="ghost danger-text small" disabled={busy} onClick={() => revoke(s)}>
                  Завершить
                </button>
              </div>
            ))}
          </div>
        </div>

        <div className="account-section">
          <div className="section-title">API-токены для скриптов</div>
          <div className="muted small">
            Токен передаётся как <code>Authorization: Bearer &lt;токен&gt;</code>. Секрет показывается один раз; в базе хранится только хеш.
          </div>
          {tokenError && <div className="box error">{tokenError}</div>}
          {tokenNotice && <div className="box success">{tokenNotice}</div>}
          {createdToken && (
            <div className="token-created">
              <div className="muted small">Новый токен — скопируйте сейчас, повторно он не отображается:</div>
              <div className="token-created-row">
                <input readOnly value={createdToken} onFocus={(e) => e.target.select()} aria-label="Новый API-токен" />
                <button className="primary small" type="button" onClick={copyToken}>Скопировать</button>
              </div>
            </div>
          )}
          <div className="token-create">
            <input
              value={tokenName}
              maxLength={80}
              placeholder="Например, CI nightly"
              onChange={(e) => setTokenName(e.target.value)}
              aria-label="Название API-токена"
            />
            <select value={tokenDays} onChange={(e) => setTokenDays(e.target.value)} aria-label="Срок действия токена">
              <option value="">Без срока</option>
              <option value="30">30 дней</option>
              <option value="90">90 дней</option>
              <option value="365">365 дней</option>
            </select>
            <button
              className="primary small"
              type="button"
              disabled={busy || !tokenName.trim()}
              onClick={createToken}
            >
              Создать токен
            </button>
          </div>
          <div className="session-list">
            {!tokens.length && <div className="muted small">Токенов пока нет.</div>}
            {tokens.map((t) => (
              <div className={`session-row ${t.revoked_at ? "revoked" : ""}`} key={t.id}>
                <div className="session-info">
                  <div className="session-title">
                    <span className="session-ip">{t.name}</span>
                    {t.revoked_at ? (
                      <span className="role-badge">отозван</span>
                    ) : t.expires_at ? (
                      <span className="muted small">до {formatTime(t.expires_at)}</span>
                    ) : (
                      <span className="muted small">без срока</span>
                    )}
                  </div>
                  <div className="muted small">
                    Создан: {formatTime(t.created_at)} · Последнее использование:{" "}
                    {t.last_used_at ? formatTime(t.last_used_at) : "не использовался"}
                  </div>
                </div>
                {!t.revoked_at && (
                  <button className="ghost danger-text small" disabled={busy} onClick={() => revokeToken(t)}>
                    Отозвать
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>

        <div className="account-section">
          <div className="section-title">Смена пароля</div>
          {passwordError && <div className="box error">{passwordError}</div>}
          {passwordNotice && <div className="box success">{passwordNotice}</div>}
          <form className="password-form" onSubmit={changePassword}>
            <label className="field">
              <span className="field-label">Текущий пароль</span>
              <input
                type="password"
                autoComplete="current-password"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                required
              />
            </label>
            <label className="field">
              <span className="field-label">Новый пароль (от 10 символов)</span>
              <input
                type="password"
                autoComplete="new-password"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                minLength={10}
                required
              />
            </label>
            <label className="field">
              <span className="field-label">Повторите новый пароль</span>
              <input
                type="password"
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                minLength={10}
                required
              />
            </label>
            <div className="modal-actions">
              <button
                type="submit"
                className="primary small"
                disabled={busy || !currentPassword || !newPassword || !confirmPassword}
              >
                Изменить пароль
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>
  );
}
