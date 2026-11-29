import { useRef, useState } from "react";
import {
  Alert, Box, Button, Checkbox, FormControlLabel, MenuItem, Stack, TextField, Typography
} from "@mui/material";

import { useAuth } from "../../auth/AuthProvider.jsx";
import { rememberSchedules } from "../../schedule-viewer/scheduleHistory.js";
import { importProject, importResources, importSchedule, previewImport } from "../api.js";
import { createResourceMapping, fileError, initialMapping, resources } from "../importModel.js";
import { createScheduleMapping, scheduleFields } from "../scheduleMapping.js";
import ColumnMapping from "./ColumnMapping.jsx";
import ImportResult from "./ImportResult.jsx";

const modes = [["SCHEDULE", "Расписание"], ["RESOURCE", "Ресурсы"], ["PROJECT", "Полный проект"]];
const labels = { SCHEDULE: "Импортировать расписание", RESOURCE: "Импортировать ресурсы", PROJECT: "Восстановить проект" };

export default function ScheduleImportForm({ projectId, onImported, onBusyChange, initialMode = "SCHEDULE" }) {
  const { user } = useAuth();
  const [mode, setMode] = useState(initialMode);
  const [resource, setResource] = useState("subjects");
  const [file, setFile] = useState(null);
  const [customMapping, setCustomMapping] = useState(false);
  const [preview, setPreview] = useState(null);
  const [columns, setColumns] = useState({});
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);
  const pending = useRef(false);

  function resetMapping() {
    setPreview(null);
    setColumns({});
    setCustomMapping(false);
    setConfirmed(false);
    setResult(null);
    setError(null);
  }

  async function perform(action, operation) {
    if (pending.current) return;
    setError(null);
    setResult(null);
    const invalid = fileError(file, mode);
    if (invalid) {
      setError(invalid);
      return;
    }
    pending.current = true;
    setBusy(action);
    onBusyChange(true);
    try {
      await operation();
    } catch (failure) {
      setError(failure.message);
    } finally {
      pending.current = false;
      setBusy(null);
      onBusyChange(false);
    }
  }

  function loadPreview() {
    return perform("preview", async () => {
      const data = await previewImport(projectId, file, mode, resource);
      setPreview(data);
      setColumns(initialMapping(data));
      setCustomMapping(true);
    });
  }

  function submit(event) {
    event.preventDefault();
    return perform("import", async () => {
      let response;
      if (mode === "PROJECT") {
        if (!confirmed) throw new Error("Подтвердите восстановление в пустой проект.");
        response = await importProject(projectId, file);
      } else if (mode === "RESOURCE") {
        const mapping = preview ? createResourceMapping(columns) : {};
        response = await importResources(projectId, file, resource, mapping);
      } else {
        const mapping = customMapping ? createScheduleMapping(columns) : {};
        response = await importSchedule(projectId, file, mapping);
      }
      if (mode === "SCHEDULE") rememberSchedules(user.id, projectId, response.schedule_ids.map((id) => ({
        id, project_id: projectId.toLowerCase(), source: "IMPORTED", result_index: null
      })));
      setResult(response);
      if (mode === "PROJECT" && !response.errors.length && response.imported_count) setConfirmed(false);
      await onImported?.(response, mode);
    });
  }

  const showMapping = mode === "RESOURCE" ? Boolean(preview) : mode === "SCHEDULE" && customMapping;
  return (
    <Stack spacing={2} component="form" onSubmit={submit}>
      <Typography component="h3" variant="h6">Импорт данных</Typography>
      <TextField select label="Тип импорта" value={mode} disabled={Boolean(busy)} size="small"
        onChange={(event) => { setMode(event.target.value); setFile(null); resetMapping(); }}>
        {modes.map(([value, label]) => <MenuItem key={value} value={value}>{label}</MenuItem>)}
      </TextField>
      {mode === "RESOURCE" && (
        <TextField select label="Тип ресурса" value={resource} disabled={Boolean(busy)} size="small"
          onChange={(event) => { setResource(event.target.value); resetMapping(); }}>
          {resources.map(([value, label]) => <MenuItem key={value} value={value}>{label}</MenuItem>)}
        </TextField>
      )}
      <Typography color="text.secondary">
        {mode === "PROJECT" ? "Выберите JSON-архив проекта до 16 МиБ. Восстановление возможно только в пустой проект."
          : "Поддерживаются XLSX, ODS, CSV и JSON до 16 МиБ. Для таблиц первая строка содержит имена столбцов."}
      </Typography>
      <Box>
        <input key={mode} aria-label={mode === "SCHEDULE" ? "Файл расписания" : "Файл импорта"}
          type="file" accept={mode === "PROJECT" ? ".json" : ".xlsx,.ods,.csv,.json"} disabled={Boolean(busy)}
          onChange={(event) => { setFile(event.target.files[0] ?? null); resetMapping(); }} />
      </Box>
      {mode !== "PROJECT" && (
        <Box><Button variant="outlined" disabled={!file || Boolean(busy)} onClick={loadPreview}>
          {busy === "preview" ? "Чтение…" : "Получить колонки файла"}
        </Button></Box>
      )}
      {mode === "SCHEDULE" && (
        <FormControlLabel control={<Checkbox checked={customMapping} disabled={Boolean(busy)}
          onChange={(event) => setCustomMapping(event.target.checked)} />} label="Сопоставить столбцы вручную" />
      )}
      {showMapping && <ColumnMapping mode={mode} preview={preview} columns={columns} disabled={Boolean(busy)}
        onChange={(field, column) => setColumns((current) => ({ ...current, [field]: column }))} />}
      {mode === "RESOURCE" && !preview && (
        <Typography color="text.secondary" variant="body2">
          Можно импортировать файл с именами полей системы без предпросмотра. Для выбора полей и сопоставления получите колонки файла.
          При ошибке разбора исходный файл остаётся в истории после попытки импорта.
        </Typography>
      )}
      {mode === "SCHEDULE" && !customMapping && (
        <Typography color="text.secondary" variant="body2">
          Без сопоставления используются имена полей системы: {scheduleFields.map(([field]) => field).join(", ")}.
        </Typography>
      )}
      {mode === "PROJECT" && <FormControlLabel control={<Checkbox checked={confirmed} disabled={Boolean(busy)}
        onChange={(event) => setConfirmed(event.target.checked)} />} label="Подтверждаю восстановление в пустой проект" />}
      {error && <Alert severity="error">{error}</Alert>}
      <Box><Button type="submit" variant="contained" disabled={!file || Boolean(busy)
        || (mode === "PROJECT" && !confirmed)}>
        {busy === "import" ? "Загрузка…" : labels[mode]}
      </Button></Box>
      {result && <ImportResult result={result} projectId={projectId} mode={mode} />}
    </Stack>
  );
}
