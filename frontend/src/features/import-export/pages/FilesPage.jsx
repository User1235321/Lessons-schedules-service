import { Stack, Typography } from "@mui/material";
import { useParams } from "react-router";

import ScheduleImportForm from "../components/ScheduleImportForm.jsx";

export default function FilesPage() {
  const { projectId } = useParams();
  return (
    <Stack spacing={3} sx={{ py: 2 }}>
      <Typography component="h2" variant="h5">Импорт и экспорт</Typography>
      <ScheduleImportForm key={projectId} projectId={projectId} />
    </Stack>
  );
}
