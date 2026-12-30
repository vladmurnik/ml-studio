import { useState } from "react";
import { useProjects } from "./hooks/useProjects";
import { Icon, LogoMark } from "./components/ui";
import TeamsModal from "./components/modals/TeamsModal";
import HostsModal from "./components/modals/HostsModal";
import ProjectsPage from "./pages/ProjectsPage";
import EditorPage from "./pages/EditorPage";

export default function App() {
  const {
    blocks,
    connections,
    dbKinds,
    models,
    projects,
    projectId,
    loading,
    fatal,
    loadProjects,
    refreshBase,
    openProject,
    goHome,
  } = useProjects();
  const [teamsOpen, setTeamsOpen] = useState(false);
  const [hostsOpen, setHostsOpen] = useState(false);

  if (fatal && !blocks.length) {
    return (
      <div className="center-screen error-screen">
        <div className="splash-card">
          <div className="splash-icon error"><Icon name="alert" size={26} /></div>
          <h2>Нет связи с API</h2>
          <p>{fatal}</p>
        </div>
      </div>
    );
  }
  if (loading) {
    return (
      <div className="center-screen">
        <div className="splash-card">
          <LogoMark size={48} />
          <h2>ML Studio</h2>
          <p>Загрузка рабочего пространства…</p>
          <div className="splash-progress"><span /></div>
        </div>
      </div>
    );
  }
  return (
    <>
      {projectId && blocks.length ? (
        <EditorPage
          projectId={projectId}
          blocks={blocks}
          connections={connections}
          dbKinds={dbKinds}
          models={models}
          onBack={goHome}
          onRefreshData={refreshBase}
          onOpenTeams={() => setTeamsOpen(true)}
          onOpenHosts={() => setHostsOpen(true)}
        />
      ) : (
        <ProjectsPage
          projects={projects}
          onOpen={openProject}
          onOpenTeams={() => setTeamsOpen(true)}
          onOpenHosts={() => setHostsOpen(true)}
          onReload={async () => {
            await Promise.all([loadProjects(), refreshBase()]);
          }}
          error={fatal}
        />
      )}
      {teamsOpen && (
        <TeamsModal
          onClose={() => setTeamsOpen(false)}
          onChanged={() => {
            loadProjects().catch(() => {});
          }}
        />
      )}
      {hostsOpen && (
        <HostsModal
          onClose={() => setHostsOpen(false)}
          defaultProjectId={projectId}
        />
      )}
    </>
  );
}
