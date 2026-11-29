import { Alert, Button, Stack, Typography } from "@mui/material";
import { Link as RouterLink } from "react-router";

import { paths } from "../../../app/paths.js";

export default function ImportResult({ result, projectId, mode }) {
  const countLabel = mode === "SCHEDULE" ? "Импортировано занятий" : "Импортировано записей";
  const severity = result.errors.length ? (result.imported_count ? "warning" : "error")
    : result.imported_count ? "success" : "warning";
  return (
    <Stack spacing={1}>
      <Alert severity={severity}>{countLabel}: {result.imported_count}</Alert>
      {mode === "PROJECT" && !result.errors.length && result.imported_count > 0 && (
        <Alert severity="success">Проект восстановлен.</Alert>
      )}
      {result.errors.length > 0 && (
        <Alert severity="error">
          <Typography>Ошибки импорта:</Typography>
          <ul>{result.errors.map((issue, index) => (
            <li key={index}>
              {[issue.row == null ? "Файл" : `Строка ${issue.row}`, issue.field, issue.message].filter(Boolean).join(" · ")}
            </li>
          ))}</ul>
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
