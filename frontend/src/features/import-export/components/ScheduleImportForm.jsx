import { useRef, useState } from "react";
import { Alert, Box, Button, Checkbox, FormControlLabel, Stack, TextField, Typography } from "@mui/material";
import { Link as RouterLink } from "react-router";

import { paths } from "../../../app/paths.js";
import { useAuth } from "../../auth/AuthProvider.jsx";
import { rememberSchedules } from "../../schedule-viewer/scheduleHistory.js";
import { importSchedule } from "../api.js";
import { createScheduleMapping, scheduleFields } from "../scheduleMapping.js";

function ImportResult({ result, projectId }) {
  return (
    <Stack spacing={1}>
      <Alert severity={result.errors.length || !result.schedule_ids.length ? "warning" : "success"}>
        Импортировано занятий: {result.imported_count}
      </Alert>
      {result.errors.length > 0 && (
        <Alert severity="error">
          <Typography>Ошибки импорта:</Typography>
          <ul>
            {result.errors.map((issue, index) => (
              <li key={index}>
                {[issue.row == null ? "Файл" : `Строка ${issue.row}`, issue.field, issue.message].filter(Boolean).join(" · ")}
              </li>
            ))}
          </ul>
        </Alert>
      )}
      {result.validation?.conflicts.length > 0 && (
        <Alert severity="warning">
          Обнаружено конфликтов: {result.validation.conflicts.length}
          <ul>{result.validation.conflicts.map((item, index) => <li key={index}>{item.message}</li>)}</ul>
          Расписание сохранено и доступно для редактирования.
        </Alert>
      )}
      {result.schedule_ids.map((id) => (
        <Stack key={id} direction="row" spacing={1}>
          <Button component={RouterLink} to={paths.schedule(projectId, id)} variant="contained">Открыть расписание</Button>
          <Button component={RouterLink} to={paths.scheduleEdit(projectId, id)}>Редактировать расписание</Button>
        </Stack>
      ))}
    </Stack>
  );
}

export default function ScheduleImportForm({ projectId }) {
  const { user } = useAuth();
  const [file, setFile] = useState(null);
  const [customMapping, setCustomMapping] = useState(false);
  const [columns, setColumns] = useState({});
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);
  const pending = useRef(false);

  async function submit(event) {
    event.preventDefault();
    if (pending.current) return;
    setError(null);
    setResult(null);
    if (!file || !/\.(xlsx|ods|csv|json)$/i.test(file.name)) {
      setError("Выберите файл XLSX, ODS, CSV или JSON.");
      return;
    }
    if (file.size > 16 * 1024 * 1024) {
      setError("Размер файла превышает 16 МиБ.");
      return;
    }
    pending.current = true;
    setSubmitting(true);
    try {
      const mapping = customMapping ? createScheduleMapping(columns) : {};
      const response = await importSchedule(projectId, file, mapping);
      rememberSchedules(user.id, projectId, response.schedule_ids.map((id) => ({
        id, project_id: projectId.toLowerCase(), source: "IMPORTED", result_index: null
      })));
      setResult(response);
    } catch (failure) {
      setError(failure.message);
    } finally {
      pending.current = false;
      setSubmitting(false);
    }
  }

  return (
    <Stack spacing={2} component="form" onSubmit={submit}>
      <Typography component="h3" variant="h6">Загрузка существующего расписания</Typography>
      <Typography color="text.secondary">
        Поддерживаются XLSX, ODS, CSV и JSON до 16 МиБ. Для таблиц первая строка содержит имена столбцов.
        Обязательны неделя (ODD или EVEN), день (например, MONDAY), начало и окончание (ЧЧ:ММ).
        Остальные поля можно оставить пустыми.
      </Typography>
      <Box>
        <input aria-label="Файл расписания" type="file" accept=".xlsx,.ods,.csv,.json" disabled={submitting}
          onChange={(event) => {
            setFile(event.target.files[0] ?? null);
            setResult(null);
            setError(null);
          }} />
      </Box>
      <FormControlLabel control={<Checkbox checked={customMapping} disabled={submitting}
        onChange={(event) => setCustomMapping(event.target.checked)} />} label="Сопоставить столбцы вручную" />
      {customMapping ? (
        <Stack spacing={1} sx={{ maxWidth: 520 }}>
          <Typography color="text.secondary" variant="body2">
            Введите точные имена столбцов или ключей JSON. Поля без сопоставления не импортируются.
          </Typography>
          {scheduleFields.map(([field, label, required]) => (
            <TextField key={field} label={label} required={Boolean(required)} disabled={submitting}
              value={columns[field] ?? ""} placeholder={field} size="small"
              onChange={(event) => setColumns((current) => ({ ...current, [field]: event.target.value }))} />
          ))}
        </Stack>
      ) : (
        <Typography color="text.secondary" variant="body2">
          Без сопоставления используются имена полей системы: {scheduleFields.map(([field]) => field).join(", ")}.
        </Typography>
      )}
      {error && <Alert severity="error">{error}</Alert>}
      <Box><Button type="submit" variant="contained" disabled={!file || submitting}>
        {submitting ? "Загрузка…" : "Импортировать расписание"}
      </Button></Box>
      {result && <ImportResult result={result} projectId={projectId} />}
    </Stack>
  );
}
