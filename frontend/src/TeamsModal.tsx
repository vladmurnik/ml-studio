import { useCallback, useEffect, useState } from "react";
import { api, AuditEvent, DirectoryUser, errorMessage, formatTime, TeamInfo, TeamMember } from "./api";
import { useAuth } from "./AuthGate";

type Tab = "teams" | "users" | "audit";
const ROLE_LABEL: Record<string, string> = { owner: "владелец", editor: "редактор", viewer: "наблюдатель" };

export default function TeamsModal({ onClose, onChanged }: { onClose: () => void; onChanged?: () => void }) {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [tab, setTab] = useState<Tab>("teams");
  const [teams, setTeams] = useState<TeamInfo[]>([]);
  const [directory, setDirectory] = useState<DirectoryUser[]>([]);
  const [users, setUsers] = useState<DirectoryUser[]>([]);
  const [audit, setAudit] = useState<AuditEvent[]>([]);
  const [selectedTeam, setSelectedTeam] = useState<string>("");
  const [members, setMembers] = useState<TeamMember[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [newTeam, setNewTeam] = useState("");
  const [addUser, setAddUser] = useState("");
  const [addRole, setAddRole] = useState("editor");
  const [newUsername, setNewUsername] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newGlobalRole, setNewGlobalRole] = useState("member");
  const [newTeamRole, setNewTeamRole] = useState("editor");
  const [newUserTeam, setNewUserTeam] = useState("default");
  const [busy, setBusy] = useState(false);

  const loadTeams = useCallback(async () => {
    const list = await api<TeamInfo[]>("/api/teams");
    setTeams(list);
    setSelectedTeam((cur) => cur || list[0]?.id || "");
    return list;
  }, []);

  const loadMembers = useCallback(async (teamId: string) => {
    if (!teamId) {
      setMembers([]);
      return;
    }
    setMembers(await api<TeamMember[]>(`/api/teams/${teamId}/members`));
  }, []);

  const loadDirectory = useCallback(async () => {
    try {
      setDirectory(await api<DirectoryUser[]>("/api/users/directory"));
    } catch {
      setDirectory([]);
    }
  }, []);

  const loadUsers = useCallback(async () => {
    if (!isAdmin) return;
    setUsers(await api<DirectoryUser[]>("/api/users"));
  }, [isAdmin]);

  const loadAudit = useCallback(async () => {
    if (!isAdmin) return;
    setAudit(await api<AuditEvent[]>("/api/audit?limit=200"));
  }, [isAdmin]);

  useEffect(() => {
    (async () => {
      try {
        await Promise.all([loadTeams(), loadDirectory(), loadUsers()]);
      } catch (e) {
        setError(errorMessage(e));
      }
    })();
  }, [loadTeams, loadDirectory, loadUsers]);

  useEffect(() => {
    if (tab === "teams" && selectedTeam) {
      loadMembers(selectedTeam).catch((e) => setError(errorMessage(e)));
      setAddUser("");
    }
    if (tab === "audit") loadAudit().catch((e) => setError(errorMessage(e)));
  }, [tab, selectedTeam, loadMembers, loadAudit]);

  const refreshAll = async () => {
    await Promise.all([loadTeams(), loadDirectory(), loadUsers()]);
    if (selectedTeam) await loadMembers(selectedTeam);
    onChanged?.();
  };

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await fn();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const currentTeam = teams.find((t) => t.id === selectedTeam);
  const canManage = isAdmin || currentTeam?.my_role === "owner";

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal wide teams-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>Команды и доступ</h3>
            <p className="modal-subtitle">Участники, роли и журнал действий администратора.</p>
          </div>
          <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>
            ×
          </button>
        </div>
        <div className="tabs-row">
          <button className={tab === "teams" ? "tab active" : "tab"} onClick={() => setTab("teams")}>Команды</button>
          {isAdmin && <button className={tab === "users" ? "tab active" : "tab"} onClick={() => setTab("users")}>Пользователи</button>}
          {isAdmin && <button className={tab === "audit" ? "tab active" : "tab"} onClick={() => { setTab("audit"); }}>Аудит</button>}
        </div>
        {(error || notice) && <div className={`box ${error ? "error" : "ok"}`}>{error || notice}</div>}

        {tab === "teams" && (
          <div className="teams-layout">
            <div className="teams-side">
              <div className="section-title">Команды</div>
              <div className="team-list">
                {teams.map((t) => (
                  <button
                    key={t.id}
                    className={`team-item ${t.id === selectedTeam ? "selected" : ""}`}
                    onClick={() => setSelectedTeam(t.id)}
                  >
                    <span className="team-item-name">{t.name}</span>
                    <span className="team-item-meta">
                      {ROLE_LABEL[t.my_role || ""] || t.my_role}
                      {typeof t.member_count === "number" ? ` · ${t.member_count} чел.` : ""}
                    </span>
                  </button>
                ))}
              </div>
              {isAdmin && (
                <div className="team-create">
                  <input
                    value={newTeam}
                    onChange={(e) => setNewTeam(e.target.value)}
                    placeholder="Название новой команды"
                  />
                  <button
                    className="small primary"
                    disabled={busy || !newTeam.trim()}
                    onClick={() =>
                      run(async () => {
                        const created = await api<TeamInfo>("/api/teams", {
                          method: "POST",
                          body: JSON.stringify({ name: newTeam }),
                        });
                        setNewTeam("");
                        setNotice(`Команда «${created.name}» создана`);
                        await loadTeams();
                        setSelectedTeam(created.id);
                        onChanged?.();
                      })
                    }
                  >
                    Создать
                  </button>
                </div>
              )}
            </div>

            <div className="teams-main">
              {currentTeam ? (
                <>
                  <div className="teams-main-head">
                    <div>
                      <div className="section-title">{currentTeam.name}</div>
                      <div className="muted small">
                        Ваша роль: {ROLE_LABEL[currentTeam.my_role || ""] || currentTeam.my_role}
                        {typeof currentTeam.project_count === "number" ? ` · проектов: ${currentTeam.project_count}` : ""}
                      </div>
                    </div>
                    {isAdmin && currentTeam.id !== "default" && (
                      <button
                        className="small danger"
                        disabled={busy}
                        onClick={() => {
                          if (!window.confirm(`Удалить команду «${currentTeam.name}»? Проекты перейдут в «Общую команду».`)) return;
                          run(async () => {
                            await api(`/api/teams/${currentTeam.id}`, { method: "DELETE" });
                            setSelectedTeam("default");
                            setNotice("Команда удалена");
                            await refreshAll();
                          });
                        }}
                      >
                        Удалить команду
                      </button>
                    )}
                  </div>
                  <div className="member-list">
                    {members.map((m) => (
                      <div className="member-row" key={m.user_id}>
                        <div className="member-who">
                          <span className="user-avatar small">{m.username.slice(0, 1).toUpperCase()}</span>
                          <span>{m.username}</span>
                          {m.global_role === "admin" && <span className="role-badge">admin</span>}
                        </div>
                        {canManage ? (
                          <select
                            value={m.role}
                            disabled={busy}
                            onChange={(e) =>
                              run(async () => {
                                await api(`/api/teams/${selectedTeam}/members/${m.user_id}`, {
                                  method: "PATCH",
                                  body: JSON.stringify({ role: e.target.value }),
                                });
                                await refreshAll();
                              })
                            }
                          >
                            <option value="owner">владелец</option>
                            <option value="editor">редактор</option>
                            <option value="viewer">наблюдатель</option>
                          </select>
                        ) : (
                          <span className="muted small">{ROLE_LABEL[m.role] || m.role}</span>
                        )}
                        {canManage && (
                          <button
                            className="ghost small danger-text"
                            disabled={busy}
                            onClick={() => {
                              if (!window.confirm(`Удалить ${m.username} из команды?`)) return;
                              run(async () => {
                                await api(`/api/teams/${selectedTeam}/members/${m.user_id}`, { method: "DELETE" });
                                await refreshAll();
                              });
                            }}
                          >
                            Убрать
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                  {canManage && (
                    <div className="member-add">
                      <select value={addUser} onChange={(e) => setAddUser(e.target.value)}>
                        <option value="">Выберите пользователя…</option>
                        {directory
                          .filter((u) => !members.some((m) => m.user_id === u.id))
                          .map((u) => (
                            <option key={u.id} value={u.id}>{u.username}</option>
                          ))}
                      </select>
                      <select value={addRole} onChange={(e) => setAddRole(e.target.value)}>
                        <option value="editor">редактор</option>
                        <option value="viewer">наблюдатель</option>
                        <option value="owner">владелец</option>
                      </select>
                      <button
                        className="small primary"
                        disabled={busy || !addUser}
                        onClick={() =>
                          run(async () => {
                            await api(`/api/teams/${selectedTeam}/members`, {
                              method: "POST",
                              body: JSON.stringify({ user_id: addUser, role: addRole }),
                            });
                            await refreshAll();
                          })
                        }
                      >
                        Добавить
                      </button>
                    </div>
                  )}
                </>
              ) : (
                <div className="muted">Выберите команду.</div>
              )}
            </div>
          </div>
        )}

        {tab === "users" && isAdmin && (
          <div className="users-tab">
            <div className="section-title">Новый пользователь</div>
            <div className="form-grid">
              <label className="field">
                <span className="field-label">Логин</span>
                <input value={newUsername} onChange={(e) => setNewUsername(e.target.value)} placeholder="developer" />
              </label>
              <label className="field">
                <span className="field-label">Пароль (минимум 10 символов)</span>
                <input type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} autoComplete="new-password" />
              </label>
              <label className="field">
                <span className="field-label">Глобальная роль</span>
                <select value={newGlobalRole} onChange={(e) => setNewGlobalRole(e.target.value)}>
                  <option value="member">участник</option>
                  <option value="admin">администратор</option>
                </select>
              </label>
              <label className="field">
                <span className="field-label">Команда</span>
                <select value={newUserTeam} onChange={(e) => setNewUserTeam(e.target.value)}>
                  {teams.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                </select>
              </label>
              <label className="field">
                <span className="field-label">Роль в команде</span>
                <select value={newTeamRole} onChange={(e) => setNewTeamRole(e.target.value)}>
                  <option value="editor">редактор</option>
                  <option value="viewer">наблюдатель</option>
                  <option value="owner">владелец</option>
                </select>
              </label>
            </div>
            <button
              className="primary small"
              disabled={busy || !newUsername.trim() || newPassword.length < 10}
              onClick={() =>
                run(async () => {
                  await api("/api/users", {
                    method: "POST",
                    body: JSON.stringify({
                      username: newUsername,
                      password: newPassword,
                      role: newGlobalRole,
                      team_id: newUserTeam,
                      team_role: newTeamRole,
                    }),
                  });
                  setNewUsername("");
                  setNewPassword("");
                  setNotice("Пользователь создан");
                  await refreshAll();
                })
              }
            >
              Создать пользователя
            </button>

            <div className="section-title">Пользователи</div>
            <div className="member-list">
              {users.map((u) => (
                <div className="member-row" key={u.id}>
                  <div className="member-who">
                    <span className="user-avatar small">{u.username.slice(0, 1).toUpperCase()}</span>
                    <span>{u.username}</span>
                    {u.role === "admin" && <span className="role-badge">admin</span>}
                    {u.disabled && <span className="pill">отключён</span>}
                  </div>
                  <button
                    className="ghost small"
                    disabled={busy || u.id === user?.id}
                    onClick={() =>
                      run(async () => {
                        await api(`/api/users/${u.id}`, {
                          method: "PATCH",
                          body: JSON.stringify({ disabled: !u.disabled }),
                        });
                        await refreshAll();
                      })
                    }
                  >
                    {u.disabled ? "Включить" : "Отключить"}
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}

        {tab === "audit" && isAdmin && (
          <div className="audit-tab">
            <div className="section-heading">
              <div className="section-title">Последние действия</div>
              <button className="ghost small" onClick={() => loadAudit().catch((e) => setError(errorMessage(e)))}>Обновить</button>
            </div>
            <div className="audit-list">
              {audit.map((e) => (
                <div className="audit-row" key={e.id}>
                  <span className="audit-time">{formatTime(e.created_at)}</span>
                  <span className="audit-actor">{e.actor || "—"}</span>
                  <span className="audit-action">{e.action}</span>
                  <span className="audit-target" title={`${e.target || ""} ${e.detail || ""}`}>{e.target}{e.detail ? ` · ${e.detail}` : ""}</span>
                </div>
              ))}
              {!audit.length && <div className="muted">Записей пока нет.</div>}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
