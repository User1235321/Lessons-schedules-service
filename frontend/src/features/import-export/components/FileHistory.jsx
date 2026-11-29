import { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert, Button, MenuItem, Paper, Stack, Table, TableBody, TableCell, TableContainer,
  TableHead, TableRow, TextField, Typography
} from "@mui/material";

import ConfirmDialog from "../../../components/ConfirmDialog.jsx";
import ErrorState from "../../../components/ErrorState.jsx";
import LoadingState from "../../../components/LoadingState.jsx";
import { deleteFile, listFiles } from "../api.js";
import { saveFile } from "../fileDownload.js";

const dateFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short" });

function sizeLabel(bytes) {
  if (bytes < 1024) return `${bytes} Б`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} КиБ`;
  return `${(bytes / 1024 ** 2).toFixed(1)} МиБ`;
}

export default function FileHistory({ projectId, onBusyChange }) {
  const [category, setCategory] = useState("");
  const [files, setFiles] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [actionError, setActionError] = useState(null);
  const [deletion, setDeletion] = useState(null);
  const [downloading, setDownloading] = useState(null);
  const sequence = useRef(0);

  const load = useCallback(async () => {
    const request = ++sequence.current;
    setFiles(null);
    setLoadError(null);
    try {
      const data = await listFiles(projectId, category);
      if (request === sequence.current) setFiles(data);
    } catch (failure) {
      if (request === sequence.current) setLoadError(failure);
    }
  }, [projectId, category]);

  useEffect(() => {
    load();
    return () => { sequence.current += 1; };
  }, [load]);

  async function download(file) {
    setActionError(null);
    setDownloading(file.id);
    onBusyChange(true);
    try {
      await saveFile(file);
    } catch (failure) {
      setActionError(failure.message);
    } finally {
      setDownloading(null);
      onBusyChange(false);
    }
  }

  return (
    <Stack spacing={2}>
      <Typography component="h3" variant="h6">История загрузок и выгрузок</Typography>
      <Stack direction={{ xs: "column", sm: "row" }} spacing={1}>
        <TextField select label="Тип файла" size="small" value={category} sx={{ minWidth: 200 }}
          onChange={(event) => setCategory(event.target.value)}>
          <MenuItem value="">Все файлы</MenuItem>
          <MenuItem value="UPLOAD">Загрузки</MenuItem>
          <MenuItem value="EXPORT">Выгрузки</MenuItem>
        </TextField>
        <Button onClick={load}>Обновить</Button>
      </Stack>
      {actionError && <Alert severity="error">{actionError}</Alert>}
      {loadError ? <ErrorState message={loadError.message} onRetry={load} />
        : files === null ? <LoadingState label="Загрузка истории файлов" />
        : files.length === 0 ? <Typography color="text.secondary">Файлов пока нет.</Typography>
        : <TableContainer component={Paper} variant="outlined">
          <Table size="small" aria-label="История файлов">
            <TableHead><TableRow>
              {["Файл", "Тип", "Формат", "Размер", "Дата", "Действия"].map((label) =>
                <TableCell key={label}>{label}</TableCell>)}
            </TableRow></TableHead>
            <TableBody>{files.map((file) => <TableRow key={file.id}>
              <TableCell sx={{ overflowWrap: "anywhere" }}>{file.original_name}</TableCell>
              <TableCell>{file.category === "UPLOAD" ? "Загрузка" : "Выгрузка"}</TableCell>
              <TableCell>{file.file_format.toUpperCase()}</TableCell>
              <TableCell>{sizeLabel(file.size_bytes)}</TableCell>
              <TableCell>{dateFormat.format(new Date(file.created_at))}</TableCell>
              <TableCell><Stack direction="row">
                <Button size="small" disabled={downloading !== null} onClick={() => download(file)}
                  aria-label={`Скачать ${file.original_name}`}>Скачать</Button>
                <Button size="small" color="error" disabled={downloading !== null}
                  onClick={() => { setDeletion(file); onBusyChange(true); }}
                  aria-label={`Удалить ${file.original_name}`}>Удалить</Button>
              </Stack></TableCell>
            </TableRow>)}</TableBody>
          </Table>
        </TableContainer>}
      <ConfirmDialog open={Boolean(deletion)} title="Удалить файл?" onClose={() => { setDeletion(null); onBusyChange(false); }}
        onConfirm={async () => { await deleteFile(deletion.id); await load(); }}>
        {deletion?.original_name}
      </ConfirmDialog>
    </Stack>
  );
}
