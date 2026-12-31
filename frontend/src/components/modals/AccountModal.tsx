import { useCallback, useEffect, useState } from "react";
import { api, errorMessage, formatTime, MaintenanceResult, setCsrfToken } from "../../api";
import { useAuth } from "../../AuthGate";
import { useI18n } from "../../i18n";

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
  const { t } = useI18n();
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
  const [cleanupResult, setCleanupResult] = useState<MaintenanceResult | null>(null);
  const [cleanupError, setCleanupError] = useState("");
  const [cleanupBusy, setCleanupBusy] = useState(false);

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
      if (!navigator.clipboard?.writeText) throw new Error(t("common.clipboardUnavailable"));
      await navigator.clipboard.writeText(createdToken);
      setTokenNotice(t("account.tokenCopied"));
    } catch (e) {
      setTokenNotice(t("common.copyFailed", { msg: errorMessage(e) }));
    }
  };

  const revokeToken = async (token: ApiTokenInfo) => {
    if (!window.confirm(t("account.revokeTokenConfirm", { name: token.name }))) return;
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
      if (!window.confirm(t("account.endCurrentConfirm"))) return;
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
      setPasswordError(t("account.passwordMismatch"));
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
      setPasswordNotice(t("account.passwordChanged"));
      await loadSessions();
    } catch (err) {
      setPasswordError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const hasOthers = sessions.some((s) => !s.is_current);

  const formatBytes = (bytes: number): string => {
    if (!bytes) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    const idx = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
    const value = bytes / 1024 ** idx;
    return `${value.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
  };

  const runCleanup = async (dryRun: boolean) => {
    if (!dryRun && !window.confirm(t("maintenance.confirm"))) return;
    setCleanupBusy(true);
    setCleanupError("");
    setCleanupResult(null);
    try {
      const res = await api<MaintenanceResult>(
        `/api/maintenance/cleanup?dry_run=${dryRun ? "true" : "false"}`,
        { method: "POST" }
      );
      setCleanupResult(res);
    } catch (e) {
      setCleanupError(errorMessage(e));
    } finally {
      setCleanupBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal account-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{t("account.title")}</h3>
            <p className="modal-subtitle">
              {user?.username}{user?.role === "admin" ? t("account.adminSuffix") : ""}
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>×</button>
        </div>

        <div className="account-section">
          <div className="section-heading">
            <div className="section-title">{t("account.sessions")}</div>
            <button className="ghost small" onClick={revokeOthers} disabled={busy || !hasOthers}>
              {t("account.revokeOthers")}
            </button>
          </div>
          {sessionsError && <div className="box error">{sessionsError}</div>}
          <div className="session-list">
            {loading && <div className="muted small">{t("common.loading")}</div>}
            {!loading && !sessions.length && <div className="muted small">{t("account.noSessions")}</div>}
            {sessions.map((s) => (
              <div className={`session-row ${s.is_current ? "current" : ""}`} key={s.id}>
                <div className="session-info">
                  <div className="session-title">
                    <span className="session-ip">{s.ip || t("account.unknownIp")}</span>
                    {s.is_current && <span className="role-badge">{t("account.current")}</span>}
                  </div>
                  <div className="muted small">
                    {t("account.loginMeta", { time: formatTime(s.created_at), last: s.last_seen_at ? formatTime(s.last_seen_at) : "—" })}
                  </div>
                  {s.user_agent && (
                    <div className="session-agent muted small" title={s.user_agent}>{s.user_agent}</div>
                  )}
                </div>
                <button className="ghost danger-text small" disabled={busy} onClick={() => revoke(s)}>
                  {t("account.end")}
                </button>
              </div>
            ))}
          </div>
        </div>

        <div className="account-section">
          <div className="section-title">{t("account.tokensTitle")}</div>
          <div className="muted small">
            {t("account.tokensHintBefore")}<code>{t("account.tokenExample")}</code>{t("account.tokensHintAfter")}
          </div>
          {tokenError && <div className="box error">{tokenError}</div>}
          {tokenNotice && <div className="box success">{tokenNotice}</div>}
          {createdToken && (
            <div className="token-created">
              <div className="muted small">{t("account.newTokenHint")}</div>
              <div className="token-created-row">
                <input readOnly value={createdToken} onFocus={(e) => e.target.select()} aria-label={t("account.newTokenAria")} />
                <button className="primary small" type="button" onClick={copyToken}>{t("account.copy")}</button>
              </div>
            </div>
          )}
          <div className="token-create">
            <input
              value={tokenName}
              maxLength={80}
              placeholder={t("account.tokenNamePlaceholder")}
              onChange={(e) => setTokenName(e.target.value)}
              aria-label={t("account.tokenNameAria")}
            />
            <select value={tokenDays} onChange={(e) => setTokenDays(e.target.value)} aria-label={t("account.tokenTtlAria")}>
              <option value="">{t("account.ttlNone")}</option>
              <option value="30">{t("account.ttl30")}</option>
              <option value="90">{t("account.ttl90")}</option>
              <option value="365">{t("account.ttl365")}</option>
            </select>
            <button
              className="primary small"
              type="button"
              disabled={busy || !tokenName.trim()}
              onClick={createToken}
            >
              {t("account.createToken")}
            </button>
          </div>
          <div className="session-list">
            {!tokens.length && <div className="muted small">{t("account.noTokens")}</div>}
            {tokens.map((tok) => (
              <div className={`session-row ${tok.revoked_at ? "revoked" : ""}`} key={tok.id}>
                <div className="session-info">
                  <div className="session-title">
                    <span className="session-ip">{tok.name}</span>
                    {tok.revoked_at ? (
                      <span className="role-badge">{t("account.revoked")}</span>
                    ) : tok.expires_at ? (
                      <span className="muted small">{t("account.expiresAt", { time: formatTime(tok.expires_at) })}</span>
                    ) : (
                      <span className="muted small">{t("account.noExpiry")}</span>
                    )}
                  </div>
                  <div className="muted small">
                    {t("account.createdMeta", { time: formatTime(tok.created_at) })}
                    {tok.last_used_at ? formatTime(tok.last_used_at) : t("account.neverUsed")}
                  </div>
                </div>
                {!tok.revoked_at && (
                  <button className="ghost danger-text small" disabled={busy} onClick={() => revokeToken(tok)}>
                    {t("account.revoke")}
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>

        {user?.role === "admin" && (
          <div className="account-section">
            <div className="section-heading">
              <div className="section-title">{t("maintenance.title")}</div>
            </div>
            <div className="muted small">{t("maintenance.hint")}</div>
            {cleanupError && <div className="box error">{cleanupError}</div>}
            <div className="modal-actions maintenance-actions">
              <button
                type="button"
                className="ghost small"
                disabled={cleanupBusy}
                onClick={() => runCleanup(true)}
              >
                {cleanupBusy ? t("common.loading") : t("maintenance.dryRun")}
              </button>
              <button
                type="button"
                className="danger small"
                disabled={cleanupBusy}
                onClick={() => runCleanup(false)}
              >
                {t("maintenance.run")}
              </button>
            </div>
            {cleanupResult && (
              <div className="cleanup-result">
                <div className="cleanup-result-title">
                  {cleanupResult.dry_run ? t("maintenance.resultDry") : t("maintenance.resultDone")}
                </div>
                <div className="cleanup-grid">
                  <span>{t("maintenance.runsDeleted")}</span>
                  <strong>{cleanupResult.runs_deleted}</strong>
                  <span>{t("maintenance.cacheDirs")}</span>
                  <strong>{cleanupResult.cache_dirs_deleted}</strong>
                  <span>{t("maintenance.cacheFiles")}</span>
                  <strong>{cleanupResult.cache_files_deleted}</strong>
                  <span>{t("maintenance.cacheFreed")}</span>
                  <strong>{formatBytes(cleanupResult.cache_bytes_freed)}</strong>
                  <span>{t("maintenance.logsTruncated")}</span>
                  <strong>{cleanupResult.logs_truncated}</strong>
                  <span>{t("maintenance.logFreed")}</span>
                  <strong>{formatBytes(cleanupResult.log_bytes_freed)}</strong>
                  <span>{t("maintenance.totalFreed")}</span>
                  <strong>{formatBytes(cleanupResult.bytes_freed)}</strong>
                </div>
                {cleanupResult.run_ids?.length > 0 && (
                  <div className="muted small cleanup-run-ids">
                    {t("maintenance.runIds")}: {cleanupResult.run_ids.join(", ")}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        <div className="account-section">
          <div className="section-title">{t("account.changePassword")}</div>
          {passwordError && <div className="box error">{passwordError}</div>}
          {passwordNotice && <div className="box success">{passwordNotice}</div>}
          <form className="password-form" onSubmit={changePassword}>
            <label className="field">
              <span className="field-label">{t("account.currentPassword")}</span>
              <input
                type="password"
                autoComplete="current-password"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                required
              />
            </label>
            <label className="field">
              <span className="field-label">{t("account.newPassword")}</span>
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
              <span className="field-label">{t("account.confirmPassword")}</span>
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
                {t("account.changePasswordSubmit")}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>
  );
}
