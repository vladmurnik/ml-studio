import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, AuthStatus, AuthUser, errorMessage, setCsrfToken } from "./api";
import { ThemeSwitcher } from "./theme";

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
  const [mode, setMode] = useState<Mode>("checking");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [authRequired, setAuthRequired] = useState(true);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [bootstrap, setBootstrap] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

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
    return <div className="center-screen">Проверка доступа…</div>;
  }

  if (mode === "ready") {
    return (
      <AuthContext.Provider value={{ user, authRequired, logout }}>
        {children}
      </AuthContext.Provider>
    );
  }

  const isSetup = mode === "setup";
  return (
    <div className="auth-page">
      <form className="auth-card" onSubmit={submit}>
        <div className="auth-brand">
          <div className="auth-logo">ML</div>
          <div>
            <div className="auth-title">ML Studio</div>
            <div className="auth-subtitle">
              {isSetup ? "Первичная настройка администратора" : "Вход в рабочее пространство"}
            </div>
          </div>
        </div>
        {isSetup && (
          <p className="auth-hint">
            Bootstrap-токен создан сервером при первом запуске. Файл: <code>data/bootstrap_token</code>{" "}
            или переменная <code>MLSTUDIO_BOOTSTRAP_TOKEN</code>.
          </p>
        )}
        {error && <div className="box error">{error}</div>}
        <label className="field">
          <span className="field-label">Логин</span>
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
          <span className="field-label">Пароль</span>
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
            <span className="field-label">Bootstrap-токен</span>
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
          {busy ? "Проверка…" : isSetup ? "Создать администратора" : "Войти"}
        </button>
        <div className="auth-theme-row">
          <ThemeSwitcher />
        </div>
        <div className="auth-footnote">
          Сессия хранится в HttpOnly-cookie. Пароли и токены не покидают сервер в открытом виде.
        </div>
      </form>
    </div>
  );
}
