import { Alert, Button, Stack, Typography } from "@mui/material";

import { useAuth } from "../auth/AuthProvider.jsx";
import JobPanel from "../generation/components/JobPanel.jsx";
import { isFinal } from "../generation/jobStatus.js";
import { useGenerationJob } from "../generation/useGenerationJob.js";
import { scheduleEditorApi } from "./api.js";

export default function ScheduleProcessingPanel({ projectId, scheduleId, pins, disabled }) {
  const { user } = useAuth();
  const processing = useGenerationJob(projectId, user.id, {
    key: `schedule-processing-job:${user.id}:${projectId.toLowerCase()}:${scheduleId.toLowerCase()}`,
    startJob: ({ mode, pins }) => mode === "AUTO_REPAIR"
      ? scheduleEditorApi.autoRepair(scheduleId, pins)
      : scheduleEditorApi.reoptimize(scheduleId, mode)
  });
  const { job, start, starting, restoring, startError, pollError, retryResults, cancel } = processing;
  const busy = disabled || starting || restoring || (job !== null && !isFinal(job.status));
  return (
    <Stack spacing={1}>
      <Typography component="h3" variant="h6">Оптимизация и корректировка</Typography>
      <Typography variant="body2" color="text.secondary">
        Полная оптимизация использует критерии проекта. Минимизация изменений сохраняет исходные назначения
        в приоритете. Фиксации дня и времени учитываются при автоматической корректировке.
        Расчёт создаёт новое расписание на основе сохранённых данных, исходный вариант остаётся доступен.
      </Typography>
      <Stack direction="row" sx={{ gap: 1, flexWrap: "wrap" }}>
        <Button variant="outlined" disabled={busy} onClick={() => start({ mode: "FULL" })}>
          Полная оптимизация
        </Button>
        <Button variant="outlined" disabled={busy} onClick={() => start({ mode: "MIN_CHANGES" })}>
          Оптимизация с минимизацией изменений
        </Button>
        <Button variant="contained" disabled={busy} onClick={() => start({ mode: "AUTO_REPAIR", pins })}>
          Автоматическая корректировка
        </Button>
      </Stack>
      {restoring && <Typography role="status">Восстанавливаем состояние расчёта…</Typography>}
      {startError && <Alert severity="error">{startError.message}</Alert>}
      {!job && pollError && <Alert severity="error">{pollError.message}</Alert>}
      {job && <JobPanel {...processing} projectId={projectId} onRetryResults={retryResults} onCancel={cancel} />}
    </Stack>
  );
}
