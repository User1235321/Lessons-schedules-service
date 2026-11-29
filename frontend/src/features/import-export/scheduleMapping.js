export const scheduleFields = [
  ["week", "Неделя", true],
  ["weekday", "День", true],
  ["start_time", "Начало", true],
  ["end_time", "Окончание", true],
  ["subject_name", "Дисциплина"],
  ["participant_label", "Группа, подгруппа или поток"],
  ["lesson_type", "Тип занятия"],
  ["lesson_format", "Формат занятия"],
  ["room_name", "Аудитория"],
  ["teachers", "Преподаватели (JSON)"],
  ["workload_id", "ID нагрузки"],
  ["room_id", "ID аудитории"]
];

export function createScheduleMapping(columns) {
  const selected = scheduleFields.flatMap(([field]) => {
    const column = columns[field];
    return column?.trim() ? [[column, field]] : [];
  });
  if (new Set(selected.map(([column]) => column)).size !== selected.length) {
    throw new Error("Один столбец нельзя сопоставить нескольким полям.");
  }
  if (scheduleFields.some(([field, , required]) => required && !columns[field]?.trim())) {
    throw new Error("Сопоставьте неделю, день, начало и окончание занятия.");
  }
  return Object.fromEntries(selected);
}
