import { validatePositiveInteger } from "./validation.js";

export const WEEKDAYS = [
  { value: "MONDAY", label: "Пн" },
  { value: "TUESDAY", label: "Вт" },
  { value: "WEDNESDAY", label: "Ср" },
  { value: "THURSDAY", label: "Чт" },
  { value: "FRIDAY", label: "Пт" },
  { value: "SATURDAY", label: "Сб" },
  { value: "SUNDAY", label: "Вс" }
];

export function createSettingsDraft(project) {
  return {
    oddWeekDays: [...project.odd_week_days],
    evenWeekDays: [...project.even_week_days],
    timeMode: project.time_mode,
    stepMinutes: String(project.time_step_minutes ?? ""),
    durationMode: project.duration_mode,
    durationMinutes: String(project.duration_minutes ?? "")
  };
}

export function validateSettingsDraft(draft) {
  const errors = {};
  const invalidMinutes = "Укажите положительное целое число минут";

  if (draft.timeMode === "STEP") {
    const error = validatePositiveInteger(draft.stepMinutes, invalidMinutes);
    if (error) errors.stepMinutes = error;
  }

  if (draft.durationMode === "UNIFORM") {
    const error = validatePositiveInteger(draft.durationMinutes, invalidMinutes);
    if (error) errors.durationMinutes = error;
  }

  return errors;
}

export function settingsPayload(draft) {
  return {
    odd_week_days: WEEKDAYS.map(({ value }) => value).filter((day) =>
      draft.oddWeekDays.includes(day)
    ),
    even_week_days: WEEKDAYS.map(({ value }) => value).filter((day) =>
      draft.evenWeekDays.includes(day)
    ),
    time_mode: draft.timeMode,
    time_step_minutes: draft.timeMode === "STEP" ? Number(draft.stepMinutes) : null,
    duration_mode: draft.durationMode,
    duration_minutes: draft.durationMode === "UNIFORM" ? Number(draft.durationMinutes) : null
  };
}
