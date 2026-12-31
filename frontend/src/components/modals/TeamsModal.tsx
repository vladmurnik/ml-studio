import { useCallback, useEffect, useState } from "react";
import { api, AuditEvent, DirectoryUser, errorMessage, formatTime, TeamInfo, TeamInvite, TeamMember } from "../../api";
import { useAuth } from "../../AuthGate";
import { useI18n } from "../../i18n";

type Tab = "teams" | "users" | "audit";
export default function TeamsModal({ onClose, onChanged }: { onClose: () => void; onChanged?: () => void }) {
  const { t, plural, roleLabel } = useI18n();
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
  const [auditQuery, setAuditQuery] = useState("");
  const [auditActor, setAuditActor] = useState("");
  const [auditAction, setAuditAction] = useState("");
  const [invites, setInvites] = useState<TeamInvite[]>([]);
  const [invitesError, setInvitesError] = useState("");
  const [inviteRole, setInviteRole] = useState("editor");
  const [inviteDays, setInviteDays] = useState("7");
  const [createdInviteToken, setCreatedInviteToken] = useState("");
  const [inviteCopyStatus, setInviteCopyStatus] = useState("");
  const [invitesLoading, setInvitesLoading] = useState(false);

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

  const auditParams = () => {
    const params = new URLSearchParams({ limit: "200" });
    if (auditQuery.trim()) params.set("q", auditQuery.trim());
    if (auditActor.trim()) params.set("actor", auditActor.trim());
    if (auditAction) params.set("action", auditAction);
    return params.toString();
  };

  const loadAudit = useCallback(async () => {
    if (!isAdmin) return;
    setAudit(await api<AuditEvent[]>("/api/audit?" + auditParams()));
  }, [isAdmin, auditQuery, auditActor, auditAction]);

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

  const loadInvites = useCallback(async (teamId: string) => {
    if (!teamId) {
      setInvites([]);
      return;
    }
    setInvitesLoading(true);
    try {
      setInvites(await api<TeamInvite[]>(`/api/teams/${teamId}/invites`));
      setInvitesError("");
    } catch (e) {
      setInvites([]);
      setInvitesError(errorMessage(e));
    } finally {
      setInvitesLoading(false);
    }
  }, []);

  useEffect(() => {
    setCreatedInviteToken("");
    setInviteCopyStatus("");
    if (!canManage || !selectedTeam) {
      setInvites([]);
      setInvitesError("");
      return;
    }
    loadInvites(selectedTeam);
  }, [canManage, selectedTeam, loadInvites]);

  const inviteLink = createdInviteToken
    ? `${window.location.origin}/?invite=${encodeURIComponent(createdInviteToken)}`
    : "";

  const copyInviteLink = async () => {
    if (!inviteLink) return;
    try {
      if (!navigator.clipboard?.writeText) throw new Error(t("common.clipboardUnavailable"));
      await navigator.clipboard.writeText(inviteLink);
      setInviteCopyStatus(t("teams.inviteCopied"));
    } catch (e) {
      setInviteCopyStatus(t("common.copyFailed", { msg: errorMessage(e) }));
    }
  };

  const inviteState = (inv: TeamInvite) => {
    if (inv.revoked_at) return t("teams.inviteRevoked");
    if (inv.used_at) return t("teams.inviteUsed");
    if (inv.expires_at && new Date(inv.expires_at).getTime() < Date.now()) return t("teams.inviteExpired");
    return t("teams.inviteActive");
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal wide teams-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{t("teams.title")}</h3>
            <p className="modal-subtitle">{t("teams.subtitle")}</p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>
            ×
          </button>
        </div>
        <div className="tabs-row">
          <button className={tab === "teams" ? "tab active" : "tab"} onClick={() => setTab("teams")}>{t("teams.tabTeams")}</button>
          {isAdmin && <button className={tab === "users" ? "tab active" : "tab"} onClick={() => setTab("users")}>{t("teams.tabUsers")}</button>}
          {isAdmin && <button className={tab === "audit" ? "tab active" : "tab"} onClick={() => { setTab("audit"); }}>{t("teams.tabAudit")}</button>}
        </div>
        {(error || notice) && <div className={`box ${error ? "error" : "ok"}`}>{error || notice}</div>}

        {tab === "teams" && (
          <div className="teams-layout">
            <div className="teams-side">
              <div className="section-title">{t("teams.tabTeams")}</div>
              <div className="team-list">
                {teams.map((team) => (
                  <button
                    key={team.id}
                    className={`team-item ${team.id === selectedTeam ? "selected" : ""}`}
                    onClick={() => setSelectedTeam(team.id)}
                  >
                    <span className="team-item-name">{team.name}</span>
                    <span className="team-item-meta">
                      {roleLabel(team.my_role || "") || team.my_role}
                      {typeof team.member_count === "number" ? ` · ${plural("people", team.member_count)}` : ""}
                    </span>
                  </button>
                ))}
              </div>
              {isAdmin && (
                <div className="team-create">
                  <input
                    value={newTeam}
                    onChange={(e) => setNewTeam(e.target.value)}
                    placeholder={t("teams.createPlaceholder")}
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
                        setNotice(t("teams.created", { name: created.name }));
                        await loadTeams();
                        setSelectedTeam(created.id);
                        onChanged?.();
                      })
                    }
                  >
                    {t("teams.create")}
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
                        {t("teams.yourRole", { role: roleLabel(currentTeam.my_role || "") || currentTeam.my_role || "" })}
                        {typeof currentTeam.project_count === "number" ? t("teams.projectsSuffix", { count: currentTeam.project_count }) : ""}
                      </div>
                    </div>
                    {isAdmin && currentTeam.id !== "default" && (
                      <button
                        className="small danger"
                        disabled={busy}
                        onClick={() => {
                          if (!window.confirm(t("teams.deleteConfirm", { name: currentTeam.name }))) return;
                          run(async () => {
                            await api(`/api/teams/${currentTeam.id}`, { method: "DELETE" });
                            setSelectedTeam("default");
                            setNotice(t("teams.deleted"));
                            await refreshAll();
                          });
                        }}
                      >
                        {t("teams.deleteTeam")}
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
                            <option value="owner">{roleLabel("owner")}</option>
                            <option value="editor">{roleLabel("editor")}</option>
                            <option value="viewer">{roleLabel("viewer")}</option>
                          </select>
                        ) : (
                          <span className="muted small">{roleLabel(m.role) || m.role}</span>
                        )}
                        {canManage && (
                          <button
                            className="ghost small danger-text"
                            disabled={busy}
                            onClick={() => {
                              if (!window.confirm(t("teams.removeConfirm", { name: m.username }))) return;
                              run(async () => {
                                await api(`/api/teams/${selectedTeam}/members/${m.user_id}`, { method: "DELETE" });
                                await refreshAll();
                              });
                            }}
                          >
                            {t("teams.remove")}
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                  {canManage && (
                    <div className="member-add">
                      <select value={addUser} onChange={(e) => setAddUser(e.target.value)}>
                        <option value="">{t("teams.selectUser")}</option>
                        {directory
                          .filter((u) => !members.some((m) => m.user_id === u.id))
                          .map((u) => (
                            <option key={u.id} value={u.id}>{u.username}</option>
                          ))}
                      </select>
                      <select value={addRole} onChange={(e) => setAddRole(e.target.value)}>
                        <option value="editor">{roleLabel("editor")}</option>
                        <option value="viewer">{roleLabel("viewer")}</option>
                        <option value="owner">{roleLabel("owner")}</option>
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
                        {t("teams.add")}
                      </button>
                    </div>
                  )}
                  {canManage && (
                    <div className="invite-section">
                      <div className="section-title">{t("teams.invitesTitle")}</div>
                      <div className="muted small">{t("teams.invitesHint")}</div>
                      {invitesError && <div className="box error">{invitesError}</div>}
                      <div className="invite-create">
                        <select
                          value={inviteRole}
                          onChange={(e) => setInviteRole(e.target.value)}
                          aria-label={t("teams.inviteRole")}
                        >
                          <option value="editor">{roleLabel("editor")}</option>
                          <option value="viewer">{roleLabel("viewer")}</option>
                          <option value="owner">{roleLabel("owner")}</option>
                        </select>
                        <input
                          type="number"
                          min={1}
                          max={365}
                          value={inviteDays}
                          onChange={(e) => setInviteDays(e.target.value)}
                          aria-label={t("teams.inviteDays")}
                        />
                        <button
                          className="small primary"
                          disabled={busy || !Number(inviteDays) || Number(inviteDays) < 1 || Number(inviteDays) > 365}
                          onClick={() => {
                            run(async () => {
                              const res = await api<{ token: string; invite: TeamInvite; id: string }>(
                                `/api/teams/${selectedTeam}/invites`,
                                {
                                  method: "POST",
                                  body: JSON.stringify({ role: inviteRole, expires_in_days: Number(inviteDays) || 7 }),
                                }
                              );
                              setCreatedInviteToken(res.token);
                              setInviteCopyStatus("");
                              setNotice(t("teams.inviteCreated"));
                              await loadInvites(selectedTeam);
                            });
                          }}
                        >
                          {t("teams.inviteCreate")}
                        </button>
                      </div>
                      {createdInviteToken && (
                        <div className="token-created">
                          <div className="muted small">{t("teams.inviteLinkHint")}</div>
                          <div className="token-created-row">
                            <input
                              readOnly
                              value={inviteLink}
                              onFocus={(e) => e.target.select()}
                              aria-label={t("teams.inviteLinkAria")}
                            />
                            <button type="button" className="primary small" onClick={copyInviteLink}>
                              {t("account.copy")}
                            </button>
                          </div>
                          {inviteCopyStatus && <div className="muted small">{inviteCopyStatus}</div>}
                        </div>
                      )}
                      <div className="member-list">
                        {invitesLoading && <div className="muted small">{t("common.loading")}</div>}
                        {!invitesLoading && !invites.length && (
                          <div className="muted small">{t("teams.invitesEmpty")}</div>
                        )}
                        {invites.map((inv) => (
                          <div className="member-row" key={inv.id}>
                            <div className="member-who">
                              <span className={`role-badge role-${inv.role}`}>{roleLabel(inv.role) || inv.role}</span>
                              <span className="muted small">{formatTime(inv.created_at)}</span>
                              <span className="muted small">{inviteState(inv)}</span>
                            </div>
                            <span className="muted small">{t("teams.inviteExpires", { time: formatTime(inv.expires_at) })}</span>
                            {!inv.revoked_at && !inv.used_at && (
                              <button
                                className="ghost small danger-text"
                                disabled={busy}
                                onClick={() => {
                                  if (!window.confirm(t("teams.inviteRevokeConfirm"))) return;
                                  run(async () => {
                                    await api(`/api/teams/${selectedTeam}/invites/${inv.id}`, { method: "DELETE" });
                                    setNotice(t("teams.inviteRevokedNotice"));
                                    await loadInvites(selectedTeam);
                                  });
                                }}
                              >
                                {t("teams.inviteRevoke")}
                              </button>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              ) : (
                <div className="muted">{t("teams.selectTeam")}</div>
              )}
            </div>
          </div>
        )}

        {tab === "users" && isAdmin && (
          <div className="users-tab">
            <div className="section-title">{t("teams.newUser")}</div>
            <div className="form-grid">
              <label className="field">
                <span className="field-label">{t("auth.username")}</span>
                <input value={newUsername} onChange={(e) => setNewUsername(e.target.value)} placeholder="developer" />
              </label>
              <label className="field">
                <span className="field-label">{t("teams.passwordLabel")}</span>
                <input type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} autoComplete="new-password" />
              </label>
              <label className="field">
                <span className="field-label">{t("teams.globalRole")}</span>
                <select value={newGlobalRole} onChange={(e) => setNewGlobalRole(e.target.value)}>
                  <option value="member">{t("teams.roleMember")}</option>
                  <option value="admin">{t("teams.roleAdmin")}</option>
                </select>
              </label>
              <label className="field">
                <span className="field-label">{t("common.team")}</span>
                <select value={newUserTeam} onChange={(e) => setNewUserTeam(e.target.value)}>
                  {teams.map((team) => <option key={team.id} value={team.id}>{team.name}</option>)}
                </select>
              </label>
              <label className="field">
                <span className="field-label">{t("teams.teamRole")}</span>
                <select value={newTeamRole} onChange={(e) => setNewTeamRole(e.target.value)}>
                  <option value="editor">{roleLabel("editor")}</option>
                  <option value="viewer">{roleLabel("viewer")}</option>
                  <option value="owner">{roleLabel("owner")}</option>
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
                  setNotice(t("teams.userCreated"));
                  await refreshAll();
                })
              }
            >
              {t("teams.createUser")}
            </button>

            <div className="section-title">{t("teams.users")}</div>
            <div className="member-list">
              {users.map((u) => (
                <div className="member-row" key={u.id}>
                  <div className="member-who">
                    <span className="user-avatar small">{u.username.slice(0, 1).toUpperCase()}</span>
                    <span>{u.username}</span>
                    {u.role === "admin" && <span className="role-badge">admin</span>}
                    {u.disabled && <span className="pill">{t("teams.disabled")}</span>}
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
                    {u.disabled ? t("teams.enable") : t("teams.disable")}
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}

        {tab === "audit" && isAdmin && (
          <div className="audit-tab">
            <div className="section-heading">
              <div className="section-title">{t("teams.auditTitle")}</div>
              <div className="audit-tools">
                <button className="ghost small" onClick={() => loadAudit().catch((e) => setError(errorMessage(e)))}>{t("common.refresh")}</button>
                <a className="audit-export" href={`/api/audit/export.csv?${auditParams().replace("limit=200&", "")}`} download>
                  {t("common.downloadCsv")}
                </a>
              </div>
            </div>
            <div className="audit-filters">
              <input
                value={auditQuery}
                onChange={(e) => setAuditQuery(e.target.value)}
                placeholder={t("teams.auditSearchPlaceholder")}
                onKeyDown={(e) => { if (e.key === "Enter") loadAudit().catch((err) => setError(errorMessage(err))); }}
              />
              <input
                value={auditActor}
                onChange={(e) => setAuditActor(e.target.value)}
                placeholder={t("teams.auditActorPlaceholder")}
                onKeyDown={(e) => { if (e.key === "Enter") loadAudit().catch((err) => setError(errorMessage(err))); }}
              />
              <select value={auditAction} onChange={(e) => setAuditAction(e.target.value)}>
                <option value="">{t("teams.auditAllActions")}</option>
                <option value="auth.">{t("teams.auditAuth")}</option>
                <option value="user.">{t("teams.tabUsers")}</option>
                <option value="team.">{t("teams.tabTeams")}</option>
                <option value="project.">{t("teams.auditProjects")}</option>
                <option value="host.">{t("common.hosts")}</option>
                <option value="api.post">API POST</option>
                <option value="api.put">API PUT</option>
                <option value="api.patch">API PATCH</option>
                <option value="api.delete">API DELETE</option>
              </select>
              <button className="small primary" onClick={() => loadAudit().catch((e) => setError(errorMessage(e)))}>{t("teams.auditFind")}</button>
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
              {!audit.length && <div className="muted">{t("teams.auditEmpty")}</div>}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
