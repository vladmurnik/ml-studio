import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage, formatTime, HostInfo, HostRun, ProjectSummary, RemoteRunResult, TeamInfo } from "../../api";
import { useAuth } from "../../AuthGate";
import { useI18n } from "../../i18n";

const EMPTY_FORM = {
  name: "",
  host: "",
  port: "22",
  username: "",
  identity_file: "",
  remote_dir: "",
  description: "",
  team_id: "default",
};

export default function HostsModal({
  onClose,
  defaultProjectId,
}: {
  onClose: () => void;
  defaultProjectId?: string | null;
}) {
  const { t, statusLabel } = useI18n();
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [tab, setTab] = useState<"machines" | "runs">("machines");
  const [runs, setRuns] = useState<HostRun[]>([]);
  const [runsStatus, setRunsStatus] = useState("");
  const [runsError, setRunsError] = useState("");
  const [runsLoading, setRunsLoading] = useState(false);
  const [runsRefresh, setRunsRefresh] = useState(0);
  const [selectedRunId, setSelectedRunId] = useState("");
  const [runsBusy, setRunsBusy] = useState(false);
  const [hosts, setHosts] = useState<HostInfo[]>([]);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [teams, setTeams] = useState<TeamInfo[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [projectId, setProjectId] = useState(defaultProjectId || "");
  const [files, setFiles] = useState<string[]>([]);
  const [filesHostId, setFilesHostId] = useState("");
  const filesReqRef = useRef(0);
  const [form, setForm] = useState({ ...EMPTY_FORM });
  const [editingId, setEditingId] = useState<string | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [result, setResult] = useState<RemoteRunResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const loadHosts = useCallback(async () => {
    const list = await api<HostInfo[]>("/api/hosts");
    setHosts(list);
    setSelectedId((cur) => (list.some((h) => h.id === cur) ? cur : list[0]?.id || ""));
  }, []);

  const loadFiles = useCallback(async (hostId: string) => {
    const req = ++filesReqRef.current;
    if (!hostId) {
      setFiles([]);
      setFilesHostId("");
      return;
    }
    try {
      const list = await api<string[]>(`/api/hosts/${hostId}/files`);
      if (req !== filesReqRef.current) return;
      setFiles(list);
      setFilesHostId(hostId);
    } catch (e) {
      if (req !== filesReqRef.current) return;
      setFiles([]);
      setFilesHostId(hostId);
      setError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    filesReqRef.current += 1;
    setFiles([]);
    setFilesHostId(selectedId);
    if (!selectedId) return;
    loadFiles(selectedId);
  }, [selectedId, loadFiles]);

  useEffect(() => {
    (async () => {
      try {
        await loadHosts();
      } catch (e) {
        setError(errorMessage(e));
      }
      try {
        setTeams(await api<TeamInfo[]>("/api/teams"));
      } catch {
        setTeams([]);
      }
      try {
        const list = await api<ProjectSummary[]>("/api/projects");
        const editable = list.filter((p) => p.my_role === "owner" || p.my_role === "editor");
        setProjects(editable);
        const fallback = defaultProjectId && editable.some((p) => p.id === defaultProjectId)
          ? defaultProjectId
          : editable[0]?.id || "";
        setProjectId((cur) => (cur && editable.some((p) => p.id === cur) ? cur : fallback));
      } catch {
        setProjects([]);
      }
    })();
  }, [loadHosts, defaultProjectId]);

  const selected = hosts.find((h) => h.id === selectedId) || null;
  const visibleFiles = filesHostId === selectedId ? files : [];
  const canContribute = isAdmin || selected?.my_role !== "viewer";

  useEffect(() => {
    if (tab !== "runs" || !selectedId) return;
    let stopped = false;
    let timer: number | undefined;
    const load = async () => {
      if (stopped) return;
      setRunsLoading(true);
      setRunsError("");
      try {
        const params = new URLSearchParams({ limit: "100" });
        if (runsStatus) params.set("status", runsStatus);
        const list = await api<HostRun[]>(`/api/hosts/${selectedId}/runs?${params.toString()}`);
        if (stopped) return;
        setRuns(list);
        setSelectedRunId((cur) => (list.some((r) => r.id === cur) ? cur : ""));
        if (list.some((r) => ["queued", "running"].includes(r.status))) {
          timer = window.setTimeout(load, 2500);
        }
      } catch (e) {
        if (!stopped) setRunsError(errorMessage(e));
      } finally {
        if (!stopped) setRunsLoading(false);
      }
    };
    load();
    return () => {
      stopped = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [tab, selectedId, runsStatus, runsRefresh]);

  const selectedRun = runs.find((r) => r.id === selectedRunId) || null;

  const cancelHostRun = async (run: HostRun) => {
    setRunsBusy(true);
    setRunsError("");
    try {
      await api<{ ok: boolean; run?: HostRun }>(`/api/hosts/${run.host_id}/runs/${run.id}/cancel`, { method: "POST" });
      setRunsRefresh((n) => n + 1);
    } catch (e) {
      setRunsError(errorMessage(e));
    } finally {
      setRunsBusy(false);
    }
  };

  const deleteHostRun = async (run: HostRun) => {
    if (!window.confirm(t("hosts.runsDeleteConfirm"))) return;
    setRunsBusy(true);
    setRunsError("");
    try {
      await api(`/api/hosts/${run.host_id}/runs/${run.id}`, { method: "DELETE" });
      if (selectedRunId === run.id) setSelectedRunId("");
      setRunsRefresh((n) => n + 1);
    } catch (e) {
      setRunsError(errorMessage(e));
    } finally {
      setRunsBusy(false);
    }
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

  const openCreate = () => {
    setEditingId(null);
    setForm({ ...EMPTY_FORM });
    setShowForm(true);
  };

  const openEdit = (h: HostInfo) => {
    setEditingId(h.id);
    setForm({
      name: h.name,
      host: h.host,
      port: String(h.port),
      username: h.username,
      identity_file: h.identity_file || "",
      remote_dir: h.remote_dir,
      description: h.description || "",
      team_id: h.team_id || "default",
    });
    setShowForm(true);
  };

  const saveHost = () =>
    run(async () => {
      const payload = {
        ...form,
        port: Number(form.port) || 22,
        identity_file: form.identity_file.trim() || null,
      };
      if (editingId) {
        await api(`/api/hosts/${editingId}`, { method: "PUT", body: JSON.stringify(payload) });
        setNotice(t("hosts.updated"));
      } else {
        const created = await api<HostInfo>("/api/hosts", { method: "POST", body: JSON.stringify(payload) });
        setSelectedId(created.id);
        setNotice(t("hosts.added"));
      }
      setShowForm(false);
      await loadHosts();
    });

  const testHost = () =>
    run(async () => {
      if (!selectedId) return;
      const res = await api<{ ok: boolean; exit_code: number; stderr: string }>(`/api/hosts/${selectedId}/test`, { method: "POST" });
      if (res.ok) setNotice(t("hosts.sshOk"));
      else setError(t("hosts.sshFail", { code: res.exit_code, stderr: res.stderr.trim() }));
    });

  const uploadFile = (file: File) =>
    run(async () => {
      if (!selectedId) return;
      if (file.size > 16 * 1024 * 1024) throw new Error(t("hosts.fileTooLarge"));
      const content = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => {
          const text = String(reader.result || "");
          resolve(text.includes(",") ? text.slice(text.indexOf(",") + 1) : text);
        };
        reader.onerror = () => reject(new Error(t("hosts.fileReadFailed")));
        reader.readAsDataURL(file);
      });
      await api(`/api/hosts/${selectedId}/files`, {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content_base64: content }),
      });
      setNotice(t("hosts.fileUploaded", { name: file.name }));
      await loadFiles(selectedId);
    });

  const runRemote = () =>
    run(async () => {
      if (!selectedId || !projectId) return;
      setResult(null);
      const res = await api<RemoteRunResult>(`/api/hosts/${selectedId}/run-script`, {
        method: "POST",
        body: JSON.stringify({ project_id: projectId, timeout_seconds: 600 }),
      });
      setResult(res);
      setRunsRefresh((n) => n + 1);
      await loadFiles(selectedId);
    });

  const download = (name: string) => {
    if (!selectedId || filesHostId !== selectedId) return;
    const link = document.createElement("a");
    link.href = `/api/hosts/${selectedId}/files/${encodeURIComponent(name)}`;
    link.download = name;
    link.click();
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal wide teams-modal hosts-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{t("hosts.title")}</h3>
            <p className="modal-subtitle">
              {t("hosts.subtitle")}
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label={t("common.close")} onClick={onClose}>×</button>
        </div>
        {(error || notice) && <div className={`box ${error ? "error" : "ok"}`}>{error || notice}</div>}
        <div className="tabs-row">
          <button className={tab === "machines" ? "tab active" : "tab"} onClick={() => setTab("machines")}>
            {t("hosts.tabMachines")}
          </button>
          <button className={tab === "runs" ? "tab active" : "tab"} onClick={() => setTab("runs")}>
            {t("hosts.tabRuns")}
          </button>
        </div>

        {tab === "runs" ? (
          <div className="host-runs">
            <div className="host-runs-toolbar">
              <select value={selectedId} onChange={(e) => setSelectedId(e.target.value)} aria-label={t("hosts.name")}>
                {hosts.map((h) => (
                  <option key={h.id} value={h.id}>{h.name}</option>
                ))}
              </select>
              <select value={runsStatus} onChange={(e) => setRunsStatus(e.target.value)} aria-label={t("hosts.runStatus")}>
                <option value="">{t("hosts.runStatusAll")}</option>
                <option value="queued">{statusLabel("queued")}</option>
                <option value="running">{statusLabel("running")}</option>
                <option value="success">{statusLabel("success")}</option>
                <option value="failed">{statusLabel("failed")}</option>
                <option value="cancelled">{statusLabel("cancelled")}</option>
              </select>
              <button className="ghost small" onClick={() => setRunsRefresh((n) => n + 1)} disabled={runsLoading}>
                {t("common.refresh")}
              </button>
            </div>
            <div className="muted small">{t("hosts.runsHint")}</div>
            {runsError && <div className="box error">{runsError}</div>}
            {!selectedId && <div className="muted small">{t("hosts.selectOrAdd")}</div>}
            {selectedId && runsLoading && !runs.length && <div className="muted small">{t("common.loading")}</div>}
            {selectedId && !runsLoading && !runs.length && <div className="muted small">{t("hosts.runsEmpty")}</div>}
            {runs.length > 0 && (
              <div className="host-runs-list">
                {runs.map((run) => {
                  const active = ["queued", "running"].includes(run.status);
                  return (
                    <div key={run.id} className={`host-run-row${selectedRunId === run.id ? " selected" : ""}`}>
                      <button
                        type="button"
                        className="host-run-main"
                        onClick={() => setSelectedRunId(selectedRunId === run.id ? "" : run.id)}
                      >
                        <span className={`node-status ${run.status}`}>{statusLabel(run.status)}</span>
                        <span className="host-run-script">{run.filename || t("hosts.scriptFallback")}</span>
                        <span className="muted small">{formatTime(run.created_at)}</span>
                        {run.exit_code !== null && run.exit_code !== undefined && (
                          <span className="muted small">{t("hosts.exitCode")} {run.exit_code}</span>
                        )}
                      </button>
                      {canContribute && (
                        <div className="host-run-actions">
                          {active ? (
                            <button className="ghost small" disabled={runsBusy} onClick={() => cancelHostRun(run)}>
                              {t("hosts.cancelRun")}
                            </button>
                          ) : (
                            <button className="ghost danger-text small" disabled={runsBusy} onClick={() => deleteHostRun(run)}>
                              {t("common.delete")}
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
            {selectedRun && (
              <div className="host-run-detail">
                <div className="host-run-detail-head">
                  <strong>{selectedRun.filename || selectedRun.id}</strong>
                  <span className="muted small">{selectedRun.id}</span>
                </div>
                <div className="muted small">
                  {t("hosts.runDetailMeta", {
                    created: formatTime(selectedRun.created_at),
                    started: formatTime(selectedRun.started_at),
                    finished: formatTime(selectedRun.finished_at),
                    timeout: selectedRun.timeout_seconds ?? "—",
                  })}
                </div>
                {selectedRun.project_id && (
                  <div className="muted small">{t("hosts.projectIdLabel")}: {selectedRun.project_id}</div>
                )}
                {selectedRun.stdout && <pre className="remote-output">{selectedRun.stdout}</pre>}
                {selectedRun.stderr && <pre className="remote-output error-text">{selectedRun.stderr}</pre>}
                {!selectedRun.stdout && !selectedRun.stderr && (
                  <div className="muted small">{t("hosts.noOutput")}</div>
                )}
              </div>
            )}
          </div>
        ) : (
        <div className="teams-layout">
          <div className="teams-side">
            <div className="section-title">{t("hosts.machines")}</div>
            <div className="team-list">
              {hosts.map((h) => (
                <button
                  key={h.id}
                  className={`team-item ${h.id === selectedId ? "selected" : ""}`}
                  onClick={() => setSelectedId(h.id)}
                >
                  <span className="team-item-name">{h.name}</span>
                  <span className="team-item-meta">{h.username}@{h.host}:{h.port}</span>
                  {h.team_name && <span className="team-item-meta">{h.team_name}</span>}
                </button>
              ))}
              {!hosts.length && <div className="muted small">{t("hosts.empty")}</div>}
            </div>
            {isAdmin && (
              <button className="small primary" onClick={openCreate} disabled={busy}>{t("hosts.add")}</button>
            )}
            {showForm && (
              <div className="host-form">
                <label className="field"><span className="field-label">{t("hosts.name")}</span>
                  <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="GPU trainer" />
                </label>
                <label className="field"><span className="field-label">{t("hosts.host")}</span>
                  <input value={form.host} onChange={(e) => setForm({ ...form, host: e.target.value })} placeholder="gpu.example.org" />
                </label>
                <div className="host-form-row">
                  <label className="field"><span className="field-label">{t("hosts.port")}</span>
                    <input value={form.port} onChange={(e) => setForm({ ...form, port: e.target.value })} />
                  </label>
                  <label className="field"><span className="field-label">{t("hosts.username")}</span>
                    <input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} placeholder="ml" />
                  </label>
                </div>
                <label className="field"><span className="field-label">{t("hosts.key")}</span>
                  <input value={form.identity_file} onChange={(e) => setForm({ ...form, identity_file: e.target.value })} placeholder="/home/ml/.ssh/id_ed25519" />
                </label>
                <label className="field"><span className="field-label">{t("hosts.remoteDir")}</span>
                  <input value={form.remote_dir} onChange={(e) => setForm({ ...form, remote_dir: e.target.value })} placeholder="/srv/mlstudio" />
                </label>
                <label className="field"><span className="field-label">{t("hosts.description")}</span>
                  <input value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
                </label>
                <label className="field"><span className="field-label">{t("common.team")}</span>
                  <select value={form.team_id} onChange={(e) => setForm({ ...form, team_id: e.target.value })}>
                    {teams.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                  </select>
                </label>
                <div className="modal-actions">
                  <button className="ghost small" onClick={() => setShowForm(false)} disabled={busy}>{t("common.cancel")}</button>
                  <button className="primary small" onClick={saveHost} disabled={busy || !form.name.trim() || !form.host.trim() || !form.username.trim() || !form.remote_dir.trim()}>
                    {t("common.save")}
                  </button>
                </div>
              </div>
            )}
          </div>

          <div className="teams-main">
            {selected ? (
              <>
                <div className="teams-main-head">
                  <div>
                    <div className="section-title">{selected.name}</div>
                    <div className="muted small">
                      {selected.username}@{selected.host}:{selected.port}{t("hosts.dirSuffix", { dir: selected.remote_dir })}
                      {selected.team_name ? t("hosts.teamSuffix", { team: selected.team_name }) : ""}
                    </div>
                    {selected.description && <div className="muted small">{selected.description}</div>}
                  </div>
                  <div className="host-actions">
                    <button className="small" onClick={testHost} disabled={busy}>{t("hosts.testSsh")}</button>
                    {isAdmin && <button className="ghost small" onClick={() => openEdit(selected)} disabled={busy}>{t("common.edit")}</button>}
                    {isAdmin && (
                      <button
                        className="small danger"
                        disabled={busy}
                        onClick={() => {
                          if (!window.confirm(t("hosts.deleteConfirm", { name: selected.name }))) return;
                          run(async () => {
                            await api(`/api/hosts/${selected.id}`, { method: "DELETE" });
                            await loadHosts();
                            setNotice(t("hosts.deleted"));
                          });
                        }}
                      >
                        {t("common.delete")}
                      </button>
                    )}
                  </div>
                </div>

                <div className="host-section">
                  <div className="section-title">{t("hosts.runSection")}</div>
                  <p className="muted small">
                    {t("hosts.runHint")}
                  </p>
                  <div className="member-add">
                    <select value={projectId} onChange={(e) => setProjectId(e.target.value)}>
                      <option value="">{t("hosts.selectProject")}</option>
                      {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                    </select>
                    <button className="primary small" onClick={runRemote} disabled={busy || !projectId}>{t("hosts.uploadRun")}</button>
                  </div>
                  {result && (
                    <div className="remote-result">
                      <div className="remote-result-head">
                        <span>{t("hosts.exitCode")} <b>{result.exit_code}</b></span>
                        <span className="muted small">{t("hosts.durationSeconds", { script: result.script, seconds: result.duration_seconds })}</span>
                      </div>
                      {result.stdout && <pre className="remote-output">{result.stdout}</pre>}
                      {result.stderr && <pre className="remote-output error-text">{result.stderr}</pre>}
                    </div>
                  )}
                </div>

                <div className="host-section">
                  <div className="section-heading">
                    <div className="section-title">{t("hosts.filesIn", { dir: selected.remote_dir })}</div>
                    <button className="ghost small" onClick={() => loadFiles(selected.id)} disabled={busy}>{t("common.refresh")}</button>
                  </div>
                  <div className="member-add">
                    <input
                      type="file"
                      disabled={busy}
                      onChange={(e) => {
                        const file = e.target.files?.[0];
                        e.target.value = "";
                        if (file) uploadFile(file).catch(() => {});
                      }}
                    />
                    <span className="muted small">{t("hosts.upTo16")}</span>
                  </div>
                  <div className="member-list">
                    {visibleFiles.map((name) => (
                      <div className="member-row" key={name}>
                        <span>{name}</span>
                        <button className="ghost small" onClick={() => download(name)}>{t("common.download")}</button>
                      </div>
                    ))}
                    {!visibleFiles.length && <div className="muted small">{t("hosts.filesEmpty")}</div>}
                  </div>
                </div>
                <p className="muted small">
                  {t("hosts.knownHostsHint")}<code>ssh-keyscan -p {selected.port} {selected.host} &gt;&gt; data/known_hosts</code>.
                </p>
              </>
            ) : (
              <div className="muted">{t("hosts.selectOrAdd")}</div>
            )}
          </div>
        </div>
        )}
      </div>
    </div>
  );
}
