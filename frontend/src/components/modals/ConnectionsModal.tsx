import { useEffect, useState } from "react";
import { api, Connection as DbConnection, errorMessage, DbKind, TeamInfo } from "../../api";
import { Icon } from "../ui";

export default function ConnectionsModal({
  connections,
  dbKinds,
  onClose,
  onRefresh,
}: {
  connections: DbConnection[];
  dbKinds: DbKind[];
  onClose: () => void;
  onRefresh: () => Promise<void>;
}) {
  const kinds: DbKind[] = dbKinds.length
    ? dbKinds
    : [
        { kind: "sqlite", label: "SQLite", file: true, default_port: null, aliases: [] },
        { kind: "postgres", label: "PostgreSQL", file: false, default_port: 5432, aliases: [] },
        { kind: "mysql", label: "MySQL", file: false, default_port: 3306, aliases: [] },
      ];
  const [name, setName] = useState("");
  const [kind, setKind] = useState("sqlite");
  const [database, setDatabase] = useState("");
  const [host, setHost] = useState("");
  const [port, setPort] = useState("");
  const [username, setUsername] = useState("");
  const [passwordEnv, setPasswordEnv] = useState("");
  const [options, setOptions] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [editingId, setEditingId] = useState("");
  const [teams, setTeams] = useState<TeamInfo[]>([]);
  const [teamId, setTeamId] = useState("");
  const [testResults, setTestResults] = useState<Record<string, { ok: boolean; message: string }>>({});
  const kindInfo = kinds.find((k) => k.kind === kind);
  const isFile = !!kindInfo?.file;
  const editableTeams = teams.filter((t) => t.my_role === "owner" || t.my_role === "editor");

  useEffect(() => {
    let alive = true;
    api<TeamInfo[]>("/api/teams")
      .then((list) => {
        if (!alive) return;
        setTeams(list);
        const preferred = list.find((t) => t.my_role === "owner" || t.my_role === "editor") || list[0];
        setTeamId((prev) => (prev && list.some((t) => t.id === prev) ? prev : preferred?.id || "default"));
      })
      .catch(() => {
        if (alive) setTeams([]);
      });
    return () => {
      alive = false;
    };
  }, []);

  function resetForm() {
    setEditingId("");
    setName("");
    setDatabase("");
    setHost("");
    setPort("");
    setUsername("");
    setPasswordEnv("");
    setOptions("");
    const preferred = teams.find((t) => t.my_role === "owner" || t.my_role === "editor") || teams[0];
    if (preferred) setTeamId(preferred.id);
  }

  function startEdit(c: DbConnection) {
    setErr("");
    setEditingId(c.id);
    setName(c.name || "");
    setKind(c.kind || "sqlite");
    setDatabase(c.database || "");
    setHost(c.host || "");
    setPort(c.port === null || c.port === undefined ? "" : String(c.port));
    setUsername(c.username || "");
    setPasswordEnv(c.password_env || "");
    setOptions(c.options || "");
    setTeamId(c.team_id || "default");
  }

  async function add() {
    setErr("");
    setBusy(true);
    try {
      const payload = {
        name,
        kind,
        database,
        host: isFile ? null : host || null,
        port: isFile || !port ? null : Number(port),
        username: isFile ? null : username || null,
        password_env: isFile ? null : passwordEnv || null,
        options: isFile ? null : options.trim() || null,
        team_id: teamId || null,
      };
      await api(editingId ? `/api/connections/${editingId}` : "/api/connections", {
        method: editingId ? "PUT" : "POST",
        body: JSON.stringify(payload),
      });
      await onRefresh();
      resetForm();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function testConnection(id: string) {
    try {
      const res = await api<{ ok: boolean; message: string }>(`/api/connections/${id}/test`, {
        method: "POST",
      });
      setTestResults((prev) => ({ ...prev, [id]: res }));
    } catch (e) {
      setTestResults((prev) => ({ ...prev, [id]: { ok: false, message: errorMessage(e) } }));
    }
  }

  async function remove(id: string, label: string) {
    if (!window.confirm(`Удалить подключение «${label}»?`)) return;
    try {
      await api(`/api/connections/${id}`, { method: "DELETE" });
      await onRefresh();
    } catch (e) {
      setErr(errorMessage(e));
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>Подключения к базам данных</h3>
            <p className="modal-subtitle">
              SQLite, DuckDB, PostgreSQL/Redshift, MySQL/MariaDB, SQL Server, Oracle, ClickHouse и Snowflake. Пароль читается из переменной окружения.
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>
            <Icon name="close" size={16} />
          </button>
        </div>
        <div className="connections-list">
          {connections.map((c) => (
            <div className="connection-row" key={c.id}>
              <div>
                <strong>{c.name}</strong>
                <div className="muted small">
                  {c.kind} · {c.database}
                  {c.host ? ` · ${c.host}${c.port ? ":" + c.port : ""}` : ""}
                  {c.password_env ? ` · пароль из $${c.password_env}` : ""}
                  {c.options ? ` · параметры: ${c.options}` : ""}
                  {c.team_name ? ` · команда ${c.team_name}` : ""}
                  {c.my_role === "viewer" ? " · только чтение" : ""}
                </div>
                {testResults[c.id] && (
                  <div className={`connection-test ${testResults[c.id].ok ? "ok" : "err"}`}>
                    {testResults[c.id].message}
                  </div>
                )}
              </div>
              <div className="connection-actions">
                {(c.kind === "sqlite" || c.kind === "duckdb") && (
                  <button className="ghost small" onClick={() => testConnection(c.id)}>
                    Проверить
                  </button>
                )}
                <button className="ghost small" onClick={() => startEdit(c)}>
                  Изменить
                </button>
                <button className="ghost danger-text small" onClick={() => remove(c.id, c.name)}>
                  Удалить
                </button>
              </div>
            </div>
          ))}
        </div>
        <div className="section-title">{editingId ? "Изменение подключения" : "Новое подключение"}</div>
        {err && <div className="box error">{err}</div>}
        <div className="form-grid">
          <label className="field">
            <span className="field-label">Название</span>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Prod PostgreSQL" />
          </label>
          <label className="field">
            <span className="field-label">Тип</span>
            <select value={kind} onChange={(e) => { setKind(e.target.value); setPort(""); }}>
              {kinds.map((k) => (
                <option value={k.kind} key={k.kind}>{k.label}</option>
              ))}
            </select>
          </label>
          <label className="field span-2">
            <span className="field-label">Команда</span>
            <select value={teamId} onChange={(e) => setTeamId(e.target.value)}>
              {teams.map((t) => (
                <option key={t.id} value={t.id} disabled={t.my_role !== "owner" && t.my_role !== "editor"}>
                  {t.name}
                  {t.my_role === "viewer" ? " (только чтение)" : ""}
                </option>
              ))}
              {!teams.length && <option value={teamId || "default"}>{teamId || "default"}</option>}
            </select>
          </label>
          <label className="field span-2">
            <span className="field-label">{isFile ? `Путь к файлу ${kindInfo?.label || kind}` : "База данных / service name"}</span>
            <input value={database} onChange={(e) => setDatabase(e.target.value)} placeholder={kind === "sqlite" ? "/path/to/db.sqlite" : kind === "duckdb" ? "/path/to/db.duckdb" : "database_name"} />
          </label>
          {!isFile && (
            <>
              <label className="field">
                <span className="field-label">Host</span>
                <input value={host} onChange={(e) => setHost(e.target.value)} placeholder="localhost" />
              </label>
              <label className="field">
                <span className="field-label">Port</span>
                <input type="number" value={port} onChange={(e) => setPort(e.target.value)} placeholder={kindInfo?.default_port ? String(kindInfo.default_port) : ""} />
              </label>
              <label className="field">
                <span className="field-label">Пользователь</span>
                <input value={username} onChange={(e) => setUsername(e.target.value)} />
              </label>
              <label className="field">
                <span className="field-label">Переменная окружения с паролем</span>
                <input value={passwordEnv} onChange={(e) => setPasswordEnv(e.target.value)} placeholder="MLSTUDIO_DB_PASSWORD" />
              </label>
              <label className="field span-2">
                <span className="field-label">Доп. параметры подключения (JSON, необязательно)</span>
                <input
                  value={options}
                  onChange={(e) => setOptions(e.target.value)}
                  placeholder={kind === "snowflake" ? '{"warehouse": "WH", "role": "ANALYST"}' : kind === "oracle" ? '{"service_name": "ORCLPDB1"}' : '{"sslmode": "require"}'}
                />
              </label>
            </>
          )}
        </div>
        <div className="modal-actions" style={{ marginTop: 12 }}>
          {editingId && (
            <button className="ghost" onClick={resetForm} disabled={busy}>
              Отмена
            </button>
          )}
          <button className="primary" onClick={add} disabled={busy || (!!teams.length && !editableTeams.some((t) => t.id === teamId))}>
            {editingId ? "Сохранить изменения" : "Добавить подключение"}
          </button>
        </div>
      </div>
    </div>
  );
}
