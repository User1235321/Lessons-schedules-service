import { useRef, useState } from "react";
import { Alert, Box, Button, MenuItem, Stack, TextField, Typography } from "@mui/material";

import ErrorState from "../../../components/ErrorState.jsx";
import LoadingState from "../../../components/LoadingState.jsx";
import { exportProject, exportSchedule } from "../api.js";
import { saveFile } from "../fileDownload.js";
import { scheduleLabel, useProjectSchedules } from "../../schedule-viewer/useProjectSchedules.js";

const formats = ["json", "csv", "xlsx", "ods"];

export default function ExportForm({ projectId, onBusyChange, initialScheduleId = "" }) {
  const [scope, setScope] = useState("SCHEDULE");
  const [format, setFormat] = useState("json");
  const [scheduleId, setScheduleId] = useState(initialScheduleId);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [file, setFile] = useState(null);
  const pending = useRef(false);
  const { schedules, error: loadError, retry } = useProjectSchedules(projectId);
  const selected = schedules?.some(({ id }) => id === scheduleId) ? scheduleId : "";

  async function perform(operation) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    onBusyChange(true);
    setError(null);
    try {
      await operation();
    } catch (failure) {
      setError(failure.message);
    } finally {
      pending.current = false;
      setBusy(false);
      onBusyChange(false);
    }
  }

  function submit(event) {
    event.preventDefault();
    setFile(null);
    return perform(async () => {
      const result = scope === "PROJECT" ? await exportProject(projectId)
        : await exportSchedule(projectId, selected, format);
      setFile(result);
    });
  }

  return (
    <Stack component="form" spacing={2} onSubmit={submit}>
      <Typography component="h3" variant="h6">Экспорт данных</Typography>
      <TextField select size="small" label="Тип экспорта" value={scope} disabled={busy}
        onChange={(event) => { setScope(event.target.value); setFormat("json"); setFile(null); setError(null); }}>
        <MenuItem value="SCHEDULE">Расписание</MenuItem>
        <MenuItem value="PROJECT">Полный проект</MenuItem>
      </TextField>
      {scope === "SCHEDULE" && (
        loadError ? <ErrorState title="Не удалось загрузить расписания" message={loadError.message} onRetry={retry} />
          : schedules === null ? <LoadingState label="Загрузка расписаний" />
          : schedules.length === 0 ? <Typography color="text.secondary">В проекте пока нет расписаний.</Typography>
          : <TextField select size="small" label="Расписание для экспорта" value={selected} disabled={busy}
              onChange={(event) => { setScheduleId(event.target.value); setFile(null); setError(null); }}>
              <MenuItem value="">Выберите расписание</MenuItem>
              {schedules.map((schedule) => <MenuItem key={schedule.id} value={schedule.id}>
                {scheduleLabel(schedule)}
              </MenuItem>)}
            </TextField>
      )}
      <TextField select size="small" label="Формат экспорта" value={format} disabled={busy || scope === "PROJECT"}
        onChange={(event) => { setFormat(event.target.value); setFile(null); setError(null); }}>
        {formats.map((item) => <MenuItem key={item} value={item}>{item.toUpperCase()}</MenuItem>)}
      </TextField>
      {scope === "PROJECT" && <Typography color="text.secondary">
        JSON-архив содержит данные проекта, расписания и историю. Перед экспортом завершите активные расчёты.
      </Typography>}
      {error && <Alert severity="error">{error}</Alert>}
      <Box><Button variant="contained" type="submit" disabled={busy || (scope === "SCHEDULE" && !selected)}>
        Экспортировать
      </Button></Box>
      {file && <Stack spacing={1}>
        <Alert severity="success">Файл сформирован: {file.original_name}</Alert>
        <Box><Button disabled={busy} onClick={() => perform(() => saveFile(file))}>Скачать файл</Button></Box>
      </Stack>}
    </Stack>
  );
}
