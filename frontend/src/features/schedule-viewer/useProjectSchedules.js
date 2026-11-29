import { useEffect, useState } from "react";

import { api } from "../../api/client.js";

export function useProjectSchedules(projectId) {
  const [schedules, setSchedules] = useState(null);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setSchedules(null);
    setError(null);
    api.get(`/projects/${encodeURIComponent(projectId)}/schedules`, { signal: controller.signal }).then((data) => {
      if (!controller.signal.aborted) setSchedules(data);
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(failure);
    });
    return () => controller.abort();
  }, [projectId, attempt]);

  return { schedules, error, retry: () => setAttempt((value) => value + 1) };
}

export function scheduleLabel(schedule) {
  const name = schedule.source === "IMPORTED" ? "Загруженное расписание" : `Вариант ${schedule.result_index}`;
  return `${name} · ${schedule.id}`;
}
