import { useState } from "react";
import { Alert, Stack, Tab, Tabs, Typography } from "@mui/material";
import { useOutletContext, useParams, useSearchParams } from "react-router";

import { projectsApi } from "../../projects/api.js";
import ExportForm from "../components/ExportForm.jsx";
import FileHistory from "../components/FileHistory.jsx";
import ScheduleImportForm from "../components/ScheduleImportForm.jsx";

export default function FilesPage() {
  const { projectId } = useParams();
  const { updateProject } = useOutletContext();
  const [params] = useSearchParams();
  const [tab, setTab] = useState(params.has("exportSchedule") ? "export" : "import");
  const [busy, setBusy] = useState(false);
  const [refreshError, setRefreshError] = useState(null);

  async function refreshProject(result, mode) {
    if (mode !== "PROJECT" || !result.imported_count || result.errors.length) return;
    try {
      updateProject(await projectsApi.get(projectId));
      setRefreshError(null);
    } catch (failure) {
      setRefreshError(failure.message);
    }
  }

  return (
    <Stack spacing={3} sx={{ py: 2 }}>
      <Typography component="h2" variant="h5">Импорт и экспорт</Typography>
      <Tabs value={tab} onChange={(_, value) => setTab(value)} aria-label="Файловые операции"
        variant="scrollable" scrollButtons="auto">
        <Tab value="import" label="Импорт" disabled={busy && tab !== "import"} />
        <Tab value="export" label="Экспорт" disabled={busy && tab !== "export"} />
        <Tab value="history" label="История файлов" disabled={busy && tab !== "history"} />
      </Tabs>
      {refreshError && <Alert severity="warning">Не удалось обновить сведения о проекте: {refreshError}</Alert>}
      {tab === "import" && <ScheduleImportForm key={projectId} projectId={projectId}
        initialMode={params.get("restore") === "1" ? "PROJECT" : "SCHEDULE"} onImported={refreshProject}
        onBusyChange={setBusy} />}
      {tab === "export" && <ExportForm key={projectId} projectId={projectId} onBusyChange={setBusy}
        initialScheduleId={params.get("exportSchedule") ?? ""} />}
      {tab === "history" && <FileHistory key={projectId} projectId={projectId} onBusyChange={setBusy} />}
    </Stack>
  );
}
