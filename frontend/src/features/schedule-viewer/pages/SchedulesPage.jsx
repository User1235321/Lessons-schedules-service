import { useState } from "react";
import {
  Box, Button, Link, List, ListItem, ListItemText, Stack, TextField, Typography
} from "@mui/material";
import { Link as RouterLink, useNavigate, useParams } from "react-router";

import { paths } from "../../../app/paths.js";
import ErrorState from "../../../components/ErrorState.jsx";
import LoadingState from "../../../components/LoadingState.jsx";
import { scheduleLabel, useProjectSchedules } from "../../import-export/useProjectSchedules.js";

const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

export default function SchedulesPage() {
  const { projectId } = useParams();
  const navigate = useNavigate();
  const [value, setValue] = useState("");
  const [invalid, setInvalid] = useState(false);
  const { schedules, error, retry } = useProjectSchedules(projectId);

  function openSchedule(event) {
    event.preventDefault();
    const id = value.trim();
    if (!uuid.test(id)) {
      setInvalid(true);
      return;
    }
    navigate(paths.schedule(projectId, id.toLowerCase()));
  }

  return (
    <Stack spacing={3} sx={{ py: 2 }}>
      <Typography component="h2" variant="h5">Расписания</Typography>
      <Box><Button component={RouterLink} to={paths.projectSection(projectId, "files")} variant="contained">
        Загрузить расписание
      </Button></Box>
      <Stack component="form" onSubmit={openSchedule} direction={{ xs: "column", sm: "row" }}
        spacing={1} sx={{ alignItems: { sm: "flex-start" } }}>
        <TextField label="ID сохранённого расписания" size="small" value={value}
          onChange={(event) => { setValue(event.target.value); setInvalid(false); }}
          error={invalid} helperText={invalid ? "Введите полный UUID расписания" : null}
          sx={{ width: { sm: 360 } }} />
        <Button type="submit" variant="outlined">Открыть по ID</Button>
      </Stack>
      <Box>
        <Typography component="h3" variant="h6">Сохранённые расписания проекта</Typography>
        {error ? <ErrorState message={error.message} onRetry={retry} />
        : schedules === null ? <LoadingState label="Загрузка расписаний" />
        : schedules.length === 0 ? (
          <Typography color="text.secondary">
            В проекте пока нет расписаний.
          </Typography>
        ) : (
          <List disablePadding>
            {schedules.map((record) => (
              <ListItem key={record.id} divider disableGutters>
                <ListItemText
                  primary={
                    <Link component={RouterLink} to={paths.schedule(projectId, record.id)}>
                      {scheduleLabel(record)}
                    </Link>
                  }
                  sx={{ overflowWrap: "anywhere" }}
                />
              </ListItem>
            ))}
          </List>
        )}
      </Box>
    </Stack>
  );
}
