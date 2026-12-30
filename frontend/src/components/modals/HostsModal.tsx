import { useCallback, useEffect, useState } from "react";
import { api, errorMessage, HostInfo, ProjectSummary, RemoteRunResult, TeamInfo } from "../../api";
import { useAuth } from "../../AuthGate";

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
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [hosts, setHosts] = useState<HostInfo[]>([]);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [teams, setTeams] = useState<TeamInfo[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [projectId, setProjectId] = useState(defaultProjectId || "");
  const [files, setFiles] = useState<string[]>([]);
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
    if (!hostId) {
      setFiles([]);
      return;
    }
    try {
      setFiles(await api<string[]>(`/api/hosts/${hostId}/files`));
    } catch (e) {
      setFiles([]);
      setError(errorMessage(e));
    }
  }, []);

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
        setProjectId((cur) => (cur && editable.some((p) => p.id === cur) ? cur : defaultProjectId || editable[0]?.id || ""));
      } catch {
        setProjects([]);
      }
    })();
  }, [loadHosts, defaultProjectId]);

  const selected = hosts.find((h) => h.id === selectedId) || null;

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
        setNotice("Машина обновлена");
      } else {
        const created = await api<HostInfo>("/api/hosts", { method: "POST", body: JSON.stringify(payload) });
        setSelectedId(created.id);
        setNotice("Машина добавлена");
      }
      setShowForm(false);
      await loadHosts();
    });

  const testHost = () =>
    run(async () => {
      if (!selectedId) return;
      const res = await api<{ ok: boolean; exit_code: number; stderr: string }>(`/api/hosts/${selectedId}/test`, { method: "POST" });
      if (res.ok) setNotice("SSH-подключение работает");
      else setError(`SSH не отвечает (код ${res.exit_code}): ${res.stderr.trim()}`);
    });

  const uploadFile = (file: File) =>
    run(async () => {
      if (!selectedId) return;
      if (file.size > 16 * 1024 * 1024) throw new Error("Файл больше 16 МБ");
      const content = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => {
          const text = String(reader.result || "");
          resolve(text.includes(",") ? text.slice(text.indexOf(",") + 1) : text);
        };
        reader.onerror = () => reject(new Error("Не удалось прочитать файл"));
        reader.readAsDataURL(file);
      });
      await api(`/api/hosts/${selectedId}/files`, {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content_base64: content }),
      });
      setNotice(`Файл ${file.name} загружен на машину`);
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
      await loadFiles(selectedId);
    });

  const download = (name: string) => {
    if (!selectedId) return;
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
            <h3>Внешние машины</h3>
            <p className="modal-subtitle">
              SSH-подключение только по ключу или агенту с проверкой known_hosts. Произвольные shell-команды не выполняются.
            </p>
          </div>
          <button className="ghost icon-button modal-close" aria-label="Закрыть" onClick={onClose}>×</button>
        </div>
        {(error || notice) && <div className={`box ${error ? "error" : "ok"}`}>{error || notice}</div>}

        <div className="teams-layout">
          <div className="teams-side">
            <div className="section-title">Машины</div>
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
              {!hosts.length && <div className="muted small">Машины ещё не добавлены.</div>}
            </div>
            {isAdmin && (
              <button className="small primary" onClick={openCreate} disabled={busy}>Добавить машину</button>
            )}
            {showForm && (
              <div className="host-form">
                <label className="field"><span className="field-label">Имя</span>
                  <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="GPU trainer" />
                </label>
                <label className="field"><span className="field-label">Хост</span>
                  <input value={form.host} onChange={(e) => setForm({ ...form, host: e.target.value })} placeholder="gpu.example.org" />
                </label>
                <div className="host-form-row">
                  <label className="field"><span className="field-label">Порт</span>
                    <input value={form.port} onChange={(e) => setForm({ ...form, port: e.target.value })} />
                  </label>
                  <label className="field"><span className="field-label">Пользователь</span>
                    <input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} placeholder="ml" />
                  </label>
                </div>
                <label className="field"><span className="field-label">Ключ (необязательно)</span>
                  <input value={form.identity_file} onChange={(e) => setForm({ ...form, identity_file: e.target.value })} placeholder="/home/ml/.ssh/id_ed25519" />
                </label>
                <label className="field"><span className="field-label">Удалённый каталог</span>
                  <input value={form.remote_dir} onChange={(e) => setForm({ ...form, remote_dir: e.target.value })} placeholder="/srv/mlstudio" />
                </label>
                <label className="field"><span className="field-label">Описание</span>
                  <input value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
                </label>
                <label className="field"><span className="field-label">Команда</span>
                  <select value={form.team_id} onChange={(e) => setForm({ ...form, team_id: e.target.value })}>
                    {teams.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                  </select>
                </label>
                <div className="modal-actions">
                  <button className="ghost small" onClick={() => setShowForm(false)} disabled={busy}>Отмена</button>
                  <button className="primary small" onClick={saveHost} disabled={busy || !form.name.trim() || !form.host.trim() || !form.username.trim() || !form.remote_dir.trim()}>
                    Сохранить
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
                      {selected.username}@{selected.host}:{selected.port} · каталог {selected.remote_dir}
                      {selected.team_name ? ` · команда ${selected.team_name}` : ""}
                    </div>
                    {selected.description && <div className="muted small">{selected.description}</div>}
                  </div>
                  <div className="host-actions">
                    <button className="small" onClick={testHost} disabled={busy}>Проверить SSH</button>
                    {isAdmin && <button className="ghost small" onClick={() => openEdit(selected)} disabled={busy}>Изменить</button>}
                    {isAdmin && (
                      <button
                        className="small danger"
                        disabled={busy}
                        onClick={() => {
                          if (!window.confirm(`Удалить машину «${selected.name}» из реестра?`)) return;
                          run(async () => {
                            await api(`/api/hosts/${selected.id}`, { method: "DELETE" });
                            await loadHosts();
                            setNotice("Машина удалена");
                          });
                        }}
                      >
                        Удалить
                      </button>
                    )}
                  </div>
                </div>

                <div className="host-section">
                  <div className="section-title">Запуск standalone-скрипта проекта</div>
                  <p className="muted small">
                    ML Studio сам сформирует скрипт из графа, загрузит его в удалённый каталог и запустит python3. На машине нужны python3 и библиотеки скрипта.
                  </p>
                  <div className="member-add">
                    <select value={projectId} onChange={(e) => setProjectId(e.target.value)}>
                      <option value="">Выберите проект…</option>
                      {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                    </select>
                    <button className="primary small" onClick={runRemote} disabled={busy || !projectId}>Загрузить и запустить</button>
                  </div>
                  {result && (
                    <div className="remote-result">
                      <div className="remote-result-head">
                        <span>Код выхода: <b>{result.exit_code}</b></span>
                        <span className="muted small">{result.script} · {result.duration_seconds} с</span>
                      </div>
                      {result.stdout && <pre className="remote-output">{result.stdout}</pre>}
                      {result.stderr && <pre className="remote-output error-text">{result.stderr}</pre>}
                    </div>
                  )}
                </div>

                <div className="host-section">
                  <div className="section-heading">
                    <div className="section-title">Файлы в {selected.remote_dir}</div>
                    <button className="ghost small" onClick={() => loadFiles(selected.id)} disabled={busy}>Обновить</button>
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
                    <span className="muted small">до 16 МБ</span>
                  </div>
                  <div className="member-list">
                    {files.map((name) => (
                      <div className="member-row" key={name}>
                        <span>{name}</span>
                        <button className="ghost small" onClick={() => download(name)}>Скачать</button>
                      </div>
                    ))}
                    {!files.length && <div className="muted small">Файлов нет или список ещё не загружен.</div>}
                  </div>
                </div>
                <p className="muted small">
                  Перед первым подключением добавьте ключ машины на сервер вручную: <code>ssh-keyscan -p {selected.port} {selected.host} &gt;&gt; data/known_hosts</code>.
                </p>
              </>
            ) : (
              <div className="muted">Выберите машину или добавьте новую.</div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
