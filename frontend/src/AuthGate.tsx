import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, ApiError, AuthStatus, AuthUser, errorMessage, formatTime, InviteInfo, setCsrfToken } from "./api";
import { ThemeSwitcher } from "./theme";
import { LanguageSwitcher, useI18n } from "./i18n";

function readInviteToken(): string {
  try {
    const params = new URLSearchParams(window.location.search);
    const queryToken = params.get("invite");
    if (queryToken && queryToken.trim()) return queryToken.trim();
    const hash = window.location.hash || "";
    const hashMatch = hash.match(/^#\/?invite\/([^/?#]+)/);
    if (hashMatch) return decodeURIComponent(hashMatch[1]);
    const pathMatch = window.location.pathname.match(/^\/invite\/([^/?#]+)/);
    if (pathMatch) return decodeURIComponent(pathMatch[1]);
  } catch {
    // ignore malformed URLs
  }
  return "";
}

function clearInviteFromUrl() {
  try {
    const url = new URL(window.location.href);
    url.searchParams.delete("invite");
    if (/^#\/?invite\//.test(url.hash)) url.hash = "";
    if (/^\/invite\//.test(url.pathname)) url.pathname = "/";
    window.history.replaceState({}, "", url.pathname + url.search + url.hash);
  } catch {
    // ignore
  }
}

type InviteAccepted = { teamName: string; role: string };

type AuthContextValue = {
  user: AuthUser | null;
  authRequired: boolean;
  logout: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue>({
  user: null,
  authRequired: false,
  logout: async () => {},
});

export function useAuth(): AuthContextValue {
  return useContext(AuthContext);
}

type Mode = "checking" | "setup" | "login" | "ready";

export default function AuthGate({ children }: { children: ReactNode }) {
  const { t, lang, roleLabel } = useI18n();
  const [mode, setMode] = useState<Mode>("checking");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [authRequired, setAuthRequired] = useState(true);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [bootstrap, setBootstrap] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [inviteToken, setInviteToken] = useState<string>(() => readInviteToken());
  const [inviteInfo, setInviteInfo] = useState<InviteInfo | null>(null);
  const [inviteLoading, setInviteLoading] = useState(Boolean(readInviteToken()));
  const [inviteError, setInviteError] = useState("");
  const [inviteBusy, setInviteBusy] = useState(false);
  const [inviteAccepted, setInviteAccepted] = useState<InviteAccepted | null>(null);
  const [inviteRegisterMode, setInviteRegisterMode] = useState(false);
  const [registerUsername, setRegisterUsername] = useState("");
  const [registerPassword, setRegisterPassword] = useState("");

  useEffect(() => {
    if (!inviteToken) return;
    let stopped = false;
    setInviteLoading(true);
    api<InviteInfo>(`/api/invites/${encodeURIComponent(inviteToken)}`)
      .then((info) => {
        if (stopped) return;
        setInviteInfo(info);
        setInviteError("");
      })
      .catch((e) => {
        if (stopped) return;
        setInviteInfo(null);
        setInviteError(e instanceof ApiError && e.status === 404 ? t("invite.notFound") : errorMessage(e));
      })
      .finally(() => {
        if (!stopped) setInviteLoading(false);
      });
    return () => {
      stopped = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [inviteToken, lang]);

  const check = useCallback(async () => {
    try {
      const status = await api<AuthStatus>("/api/auth/status");
      setAuthRequired(status.auth_required);
      if (!status.auth_required) {
        setUser({ id: "local", username: "local", role: "admin" });
        setMode("ready");
        return;
      }
      if (status.setup_required) {
        setMode("setup");
        return;
      }
      try {
        const me = await api<{ user: AuthUser; csrf_token: string }>("/api/auth/me");
        setCsrfToken(me.csrf_token);
        setUser(me.user);
        setMode("ready");
      } catch {
        setMode("login");
      }
    } catch (e) {
      setError(errorMessage(e));
      setMode("login");
    }
  }, []);

  useEffect(() => {
    check();
  }, [check]);

  useEffect(() => {
    const onUnauthorized = () => {
      setCsrfToken("");
      setUser(null);
      setMode("login");
    };
    window.addEventListener("mlstudio-unauthorized", onUnauthorized);
    return () => window.removeEventListener("mlstudio-unauthorized", onUnauthorized);
  }, []);

  const inviteFailureMessage = (e: unknown, fallbackKey: string): string => {
    if (e instanceof ApiError) {
      if (e.status === 404) return t("invite.notFound");
      if (e.status === 410) return t("invite.gone");
      if (e.status === 403) return t("invite.noAccess");
      if (e.status === 409) return t("invite.usernameTaken");
      if (e.status === 400) return t(fallbackKey);
    }
    return errorMessage(e);
  };

  const acceptInvite = async () => {
    if (!inviteToken) return;
    setInviteBusy(true);
    setInviteError("");
    try {
      const res = await api<{ ok: boolean; team: { id: string; name: string }; role: string }>(
        "/api/invites/accept",
        { method: "POST", body: JSON.stringify({ token: inviteToken }) }
      );
      setInviteAccepted({
        teamName: res.team?.name || inviteInfo?.team_name || inviteInfo?.team_id || "",
        role: res.role || inviteInfo?.role || "",
      });
      clearInviteFromUrl();
    } catch (e) {
      setInviteError(inviteFailureMessage(e, "invite.acceptFailed"));
    } finally {
      setInviteBusy(false);
    }
  };

  const finishInvite = () => {
    clearInviteFromUrl();
    setInviteToken("");
    setInviteInfo(null);
    setInviteError("");
    setInviteAccepted(null);
    setInviteRegisterMode(false);
    setRegisterUsername("");
    setRegisterPassword("");
    setInviteLoading(false);
  };

  const submitInviteRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!inviteToken) return;
    setInviteBusy(true);
    setInviteError("");
    try {
      const reg = await api<{ ok: boolean; team: { id: string; name: string }; role: string }>(
        `/api/invites/${encodeURIComponent(inviteToken)}/register`,
        {
          method: "POST",
          body: JSON.stringify({ username: registerUsername, password: registerPassword }),
        }
      );
      const login = await api<{ user: AuthUser; csrf_token: string }>("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username: registerUsername, password: registerPassword }),
      });
      setCsrfToken(login.csrf_token);
      setUser(login.user);
      setInviteAccepted({
        teamName: reg.team?.name || inviteInfo?.team_name || inviteInfo?.team_id || "",
        role: reg.role || inviteInfo?.role || "",
      });
      /* clear token from the URL after successful registration */
      clearInviteFromUrl();
      setMode("ready");
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) {
        setInviteError(t("invite.signupDisabled"));
      } else if (e instanceof ApiError && e.status === 410) {
        setInviteError(t("invite.gone"));
      } else if (e instanceof ApiError && e.status === 409) {
        setInviteError(t("invite.usernameTaken"));
      } else {
        setInviteError(inviteFailureMessage(e, "invite.registerFailed"));
      }
    } finally {
      setInviteBusy(false);
    }
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const url = mode === "setup" ? "/api/auth/setup" : "/api/auth/login";
      const payload =
        mode === "setup"
          ? { username, password, bootstrap_token: bootstrap }
          : { username, password };
      const res = await api<{ user: AuthUser; csrf_token: string }>(url, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setCsrfToken(res.csrf_token);
      setUser(res.user);
      setPassword("");
      setBootstrap("");
      setMode("ready");
      if (mode !== "setup" && inviteToken && inviteInfo && inviteInfo.valid) {
        await acceptInvite();
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const logout = useCallback(async () => {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } catch {
      // clear locally even if session is gone
    }
    setCsrfToken("");
    setUser(null);
    setMode("login");
  }, []);

  if (mode === "checking") {
    return <div className="center-screen">{t("auth.checking")}</div>;
  }

  if (mode === "ready") {
    if (inviteToken) {
      if (inviteAccepted) {
        return (
          <div className="auth-page">
            <div className="auth-card invite-card">
              <div className="auth-brand">
                <div className="auth-logo">ML</div>
                <div>
                  <div className="auth-title">ML Studio</div>
                  <div className="auth-subtitle">{t("invite.acceptedTitle")}</div>
                </div>
              </div>
              <p className="invite-lead">
                {t("invite.acceptedText", {
                  team: inviteAccepted.teamName,
                  role: roleLabel(inviteAccepted.role) || inviteAccepted.role,
                })}
              </p>
              <button type="button" className="primary auth-submit" onClick={finishInvite}>
                {t("invite.continue")}
              </button>
            </div>
          </div>
        );
      }
      if (inviteLoading) {
        return <div className="center-screen">{t("common.loading")}</div>;
      }
      const infoValid = Boolean(inviteInfo?.valid);
      return (
        <div className="auth-page">
          <div className="auth-card invite-card">
            <div className="auth-brand">
              <div className="auth-logo">ML</div>
              <div>
                <div className="auth-title">ML Studio</div>
                <div className="auth-subtitle">{t("invite.title")}</div>
              </div>
            </div>
            {inviteInfo ? (
              <div className="invite-summary">
                <div><strong>{inviteInfo.team_name || inviteInfo.team_id}</strong></div>
                <div className="muted small">{t("invite.roleLine", { role: roleLabel(inviteInfo.role) || inviteInfo.role })}</div>
                <div className="muted small">{t("invite.expiresLine", { time: formatTime(inviteInfo.expires_at) })}</div>
              </div>
            ) : null}
            {(inviteError || (inviteInfo && !infoValid)) && (
              <div className="box error">
                {inviteError || t("invite.invalidStatus")}
              </div>
            )}
            {infoValid && (
              <button
                type="button"
                className="primary auth-submit"
                disabled={inviteBusy}
                onClick={acceptInvite}
              >
                {inviteBusy ? t("auth.checkingBusy") : t("invite.acceptButton")}
              </button>
            )}
            <div className="invite-actions-row">
              {infoValid && (
                <button type="button" className="ghost small" onClick={() => logout()}>
                  {t("ui.logout")}
                </button>
              )}
              {!infoValid && (
                <button type="button" className="ghost small" onClick={finishInvite}>
                  {t("invite.continue")}
                </button>
              )}
            </div>
          </div>
        </div>
      );
    }
    return (
      <AuthContext.Provider value={{ user, authRequired, logout }}>
        {children}
      </AuthContext.Provider>
    );
  }

  const isSetup = mode === "setup";
  const inviteUsable = Boolean(inviteToken && inviteInfo?.valid && !isSetup);
  if (inviteUsable && inviteRegisterMode) {
    return (
      <div className="auth-page">
        <form className="auth-card" onSubmit={submitInviteRegister}>
          <div className="auth-brand">
            <div className="auth-logo">ML</div>
            <div>
              <div className="auth-title">ML Studio</div>
              <div className="auth-subtitle">{t("invite.registerTitle")}</div>
            </div>
          </div>
          {inviteInfo && (
            <div className="invite-summary">
              <div><strong>{inviteInfo.team_name || inviteInfo.team_id}</strong></div>
              <div className="muted small">{t("invite.roleLine", { role: roleLabel(inviteInfo.role) || inviteInfo.role })}</div>
            </div>
          )}
          {inviteError && <div className="box error">{inviteError}</div>}
          <label className="field">
            <span className="field-label">{t("auth.username")}</span>
            <input
              autoFocus
              autoComplete="username"
              value={registerUsername}
              onChange={(e) => setRegisterUsername(e.target.value)}
              minLength={3}
              maxLength={32}
              required
            />
          </label>
          <label className="field">
            <span className="field-label">{t("auth.password")}</span>
            <input
              type="password"
              autoComplete="new-password"
              value={registerPassword}
              onChange={(e) => setRegisterPassword(e.target.value)}
              minLength={10}
              required
            />
          </label>
          <button type="submit" className="primary auth-submit" disabled={inviteBusy}>
            {inviteBusy ? t("auth.checkingBusy") : t("invite.registerSubmit")}
          </button>
          <button
            type="button"
            className="ghost small auth-link-button"
            onClick={() => {
              setInviteRegisterMode(false);
              setInviteError("");
            }}
          >
            {t("invite.backToLogin")}
          </button>
          <div className="auth-theme-row">
            <ThemeSwitcher />
            <LanguageSwitcher />
          </div>
        </form>
      </div>
    );
  }
  return (
    <div className="auth-page">
      <form className="auth-card" onSubmit={submit}>
        <div className="auth-brand">
          <div className="auth-logo">ML</div>
          <div>
            <div className="auth-title">ML Studio</div>
            <div className="auth-subtitle">
              {isSetup ? t("auth.setupSubtitle") : inviteUsable ? t("invite.loginTitle") : t("auth.loginSubtitle")}
            </div>
          </div>
        </div>
        {isSetup && (
          <p className="auth-hint">
            {t("auth.bootstrapHintBefore")}<code>data/bootstrap_token</code>{" "}
            {t("auth.bootstrapHintMiddle")}<code>MLSTUDIO_BOOTSTRAP_TOKEN</code>{t("auth.bootstrapHintAfter")}
          </p>
        )}
        {inviteToken && !isSetup && (
          <div className="invite-box">
            {inviteLoading && <div className="muted small">{t("common.loading")}</div>}
            {!inviteLoading && inviteError && <div className="box error">{inviteError}</div>}
            {!inviteLoading && inviteInfo && inviteInfo.valid && (
              <div className="invite-summary">
                <div><strong>{inviteInfo.team_name || inviteInfo.team_id}</strong></div>
                <div className="muted small">{t("invite.roleLine", { role: roleLabel(inviteInfo.role) || inviteInfo.role })}</div>
                <div className="muted small">{t("invite.loginPrompt")}</div>
              </div>
            )}
            {!inviteLoading && inviteInfo && !inviteInfo.valid && (
              <div className="box error">{inviteError || t("invite.invalidStatus")}</div>
            )}
          </div>
        )}
        {error && <div className="box error">{error}</div>}
        <label className="field">
          <span className="field-label">{t("auth.username")}</span>
          <input
            autoFocus
            autoComplete="username"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            minLength={3}
            maxLength={32}
            required
          />
        </label>
        <label className="field">
          <span className="field-label">{t("auth.password")}</span>
          <input
            type="password"
            autoComplete={isSetup ? "new-password" : "current-password"}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            minLength={isSetup ? 10 : 1}
            required
          />
        </label>
        {isSetup && (
          <label className="field">
            <span className="field-label">{t("auth.bootstrapToken")}</span>
            <input
              type="password"
              autoComplete="off"
              value={bootstrap}
              onChange={(e) => setBootstrap(e.target.value)}
              required
            />
          </label>
        )}
        <button type="submit" className="primary auth-submit" disabled={busy}>
          {busy ? t("auth.checkingBusy") : isSetup ? t("auth.createAdmin") : t("auth.login")}
        </button>
        {inviteUsable && (
          <button
            type="button"
            className="ghost small auth-link-button"
            onClick={() => {
              setInviteRegisterMode(true);
              setInviteError("");
            }}
          >
            {t("invite.registerLink")}
          </button>
        )}
        <div className="auth-theme-row">
          <ThemeSwitcher />
          <LanguageSwitcher />
        </div>
        <div className="auth-footnote">
          {t("auth.footnote")}
        </div>
      </form>
    </div>
  );
}
