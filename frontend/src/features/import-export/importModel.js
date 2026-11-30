export const resources = [
  ["subjects", "Дисциплины"],
  ["groups", "Группы"],
  ["subgroups", "Подгруппы"],
  ["teachers", "Преподаватели"],
  ["rooms", "Аудитории"],
  ["streams", "Потоки"],
  ["workloads", "Учебная нагрузка"],
  ["constraints", "Ограничения"]
];

export const fieldLabels = {
  id: "Идентификатор записи", name: "Название", full_name: "ФИО",
  student_count: "Число студентов", group_id: "ID группы", subgroup_id: "ID подгруппы",
  stream_id: "ID потока", subject_id: "ID дисциплины", availability: "Доступность (JSON)",
  preferences: "Предпочтения (JSON)", capabilities: "Компетенции (JSON)",
  capacity: "Вместимость", room_type: "Тип аудитории", group_ids: "ID групп (JSON)",
  lesson_type: "Тип занятия", lesson_format: "Формат занятия",
  occurrences_per_cycle: "Число занятий за цикл", duration_minutes: "Длительность (мин.)",
  required_teacher_count: "Число преподавателей", constraint_type: "Тип ограничения",
  scope: "Область ограничения (JSON)", parameters: "Параметры (JSON)"
};

export function fileError(file, mode) {
  if (!file || !(mode === "PROJECT" ? /\.json$/i : /\.(xlsx|ods|csv|json)$/i).test(file.name)) {
    return mode === "PROJECT" ? "Выберите архив JSON." : "Выберите файл XLSX, ODS, CSV или JSON.";
  }
  const limit = mode === "PROJECT" ? 64 : 16;
  if (file.size > limit * 1024 * 1024) return `Размер файла превышает ${limit} МиБ.`;
  return null;
}

export function initialMapping(preview) {
  return Object.fromEntries(preview.fields.filter((field) => preview.columns.includes(field))
    .map((field) => [field, field]));
}

export function createResourceMapping(columns) {
  const selected = Object.entries(columns).filter(([, column]) => column?.trim());
  if (!selected.some(([field]) => field !== "id")) throw new Error("Выберите поля для импорта.");
  if (new Set(selected.map(([, column]) => column)).size !== selected.length) {
    throw new Error("Один столбец нельзя сопоставить нескольким полям.");
  }
  return Object.fromEntries(selected.map(([field, column]) => [column, field]));
}
