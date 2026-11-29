import { MenuItem, Stack, TextField, Typography } from "@mui/material";

import { fieldLabels } from "../importModel.js";
import { scheduleFields } from "../scheduleMapping.js";

export default function ColumnMapping({ mode, preview, columns, onChange, disabled }) {
  const fields = mode === "SCHEDULE" ? scheduleFields : preview.fields.map((field) => [
    field, fieldLabels[field] ?? field, preview.required.includes(field)
  ]);
  return (
    <Stack spacing={1} sx={{ maxWidth: 520 }}>
      <Typography color="text.secondary" variant="body2">
        {mode === "RESOURCE"
          ? "Поля, обязательные для создания, отмечены звёздочкой. Для обновления укажите ID записи и изменяемые поля. Колонка id используется как идентификатор, даже если её явно не сопоставить."
          : "Сопоставьте обязательные поля. Несопоставленные поля не импортируются."}
      </Typography>
      {fields.map(([field, label, required]) => (
        <TextField key={field} label={mode === "RESOURCE" && required ? `${label} *` : label}
          required={mode === "SCHEDULE" && Boolean(required)} disabled={disabled}
          select={Boolean(preview)} value={columns[field] ?? ""} placeholder={field} size="small"
          onChange={(event) => onChange(field, event.target.value)}>
          {preview && [
            <MenuItem key="" value="">Не импортировать</MenuItem>,
            ...preview.columns.map((column) => <MenuItem key={column} value={column}>{column}</MenuItem>)
          ]}
        </TextField>
      ))}
    </Stack>
  );
}
