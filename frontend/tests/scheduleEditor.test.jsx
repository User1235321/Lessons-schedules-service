import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { renderRoute } from "./renderRoute.jsx";

const first = {
  id: "one", week: "ODD", weekday: "MONDAY", start_time: "09:00", end_time: "10:30",
  subject_name: "Физика", participant_label: "Группа Б", lesson_format: "ONSITE",
  room_id: "a", room_name: "101", teachers: [{ teacher_id: null, display_name: "Смирнова" }]
};
const second = { ...first, id: "two", weekday: "TUESDAY", subject_name: "Алгебра" };
const rooms = [{ id: "a", name: "101" }, { id: "b", name: "202" }];
const teachers = [{ id: "staff", full_name: "Иванов" }];
const base = "/api/schedules/s-1";
const url = "/projects/42/schedules/s-1/edit";

function openEditor(entries = [first, second], options = {}) {
  const result = renderRoute(url, undefined, { resources: options.resources ?? { rooms, teachers } });
  const fallback = result.fetchMock.getMockImplementation();
  const schedule = { id: "s-1", project_id: "42", source: options.source, entries: structuredClone(entries) };
  function conflicts() {
    const [a, b] = schedule.entries;
    return a && b && a.weekday === b.weekday && a.room_id && a.room_id === b.room_id
      ? [{ code: "ROOM_OVERLAP", message: "Аудитория занята", entry_ids: [a.id, b.id], details: {} }]
      : [];
  }
  result.fetchMock.mockImplementation(async (path, init = {}) => {
    if (path === base && init.method === "GET") return Response.json(schedule);
    if (path === base + "/validate" && init.method === "POST") {
      const found = conflicts();
      return Response.json({ status: found.length ? "invalid" : "valid", conflicts: found });
    }
    if (path.startsWith(base + "/entries/") && init.method === "PATCH") {
      const entry = schedule.entries.find((item) => path === base + "/entries/" + item.id);
      const changes = JSON.parse(init.body);
      Object.assign(entry, changes);
      if (changes.room_id) entry.room_name = rooms.find((room) => room.id === changes.room_id).name;
      return Response.json({ entry, conflicts: conflicts() });
    }
    return fallback(path, init);
  });
  return { ...result, schedule };
}

async function edit(user, subject = "Физика") {
  const row = (await screen.findByText(subject)).closest("tr");
  await user.click(within(row).getByRole("button", { name: "Изменить" }));
  return within(await screen.findByRole("dialog"));
}

describe("Редактирование расписания", () => {
  it("сохраняет только изменённые поля выбранного занятия и показывает ответ сервера", async () => {
    const { user, fetchMock } = openEditor();
    const dialog = await edit(user);
    await user.selectOptions(dialog.getByLabelText("День"), "TUESDAY");
    fireEvent.change(dialog.getByLabelText("Начало"), { target: { value: "09:30" } });
    await user.selectOptions(dialog.getByLabelText("Аудитория"), "b");
    await user.click(dialog.getByLabelText("Преподаватели"));
    await user.click(await screen.findByRole("option", { name: "Иванов" }));
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByText("Изменения сохранены.")).toBeTruthy();
    const patch = fetchMock.mock.calls.find(([, init]) => init.method === "PATCH");
    expect(patch[0]).toBe(base + "/entries/one");
    expect(JSON.parse(patch[1].body)).toEqual({
      weekday: "TUESDAY", start_time: "09:30", room_id: "b",
      teachers: [...first.teachers, { teacher_id: "staff", display_name: "Иванов" }]
    });
    expect(screen.getByText("Очно · 202")).toBeTruthy();
    expect(screen.getByText("Смирнова, Иванов")).toBeTruthy();
  });

  it("проверяет интервал до отправки и очищает аудиторию при переходе на дистанционный формат", async () => {
    const { user, fetchMock } = openEditor();
    const dialog = await edit(user);
    fireEvent.change(dialog.getByLabelText("Окончание"), { target: { value: "08:00" } });
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    expect(dialog.getByText("Окончание должно быть позже начала")).toBeTruthy();
    expect(fetchMock.mock.calls.some(([, init]) => init.method === "PATCH")).toBe(false);
    fireEvent.change(dialog.getByLabelText("Окончание"), { target: { value: "11:00" } });
    await user.selectOptions(dialog.getByLabelText("Формат"), "REMOTE");
    expect(dialog.queryByLabelText("Аудитория")).toBeNull();
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByText("Изменения сохранены.")).toBeTruthy();
    const patch = fetchMock.mock.calls.find(([, init]) => init.method === "PATCH");
    expect(JSON.parse(patch[1].body)).toEqual({
      end_time: "11:00", lesson_format: "REMOTE", room_id: null, room_name: null
    });
  });
});

describe("Повторная проверка расписания", () => {
  it("сохраняет конфликт, отмечает оба занятия и восстанавливает их после повторного открытия", async () => {
    const { user, router, fetchMock } = openEditor();
    await screen.findByText("Конфликтов нет.");
    const dialog = await edit(user);
    await user.selectOptions(dialog.getByLabelText("День"), "TUESDAY");
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByText("Изменения сохранены.")).toBeTruthy();

    for (const subject of ["Физика", "Алгебра"]) {
      const row = within(screen.getByText(subject).closest("tr"));
      expect(row.getByText("Конфликт")).toBeTruthy();
      expect(row.getByText("Аудитория занята")).toBeTruthy();
    }
    expect(fetchMock.mock.calls.filter(([path]) => path === base + "/validate")).toHaveLength(2);
    await user.click(screen.getByRole("link", { name: "Вернуться к просмотру" }));
    await act(() => router.navigate(url));
    expect(await screen.findByText("Обнаружено конфликтов: 1")).toBeTruthy();
    const reopened = await edit(user);
    expect(reopened.getByLabelText("День").value).toBe("TUESDAY");
    await user.selectOptions(reopened.getByLabelText("День"), "WEDNESDAY");
    await user.click(reopened.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByText("Конфликтов нет.")).toBeTruthy();
    expect(screen.queryByText("Аудитория занята")).toBeNull();
  });

  it("оставляет изменения сохранёнными при сбое повторной проверки и позволяет повторить её отдельно", async () => {
    const { user, fetchMock } = openEditor();
    await screen.findByText("Конфликтов нет.");
    const fallback = fetchMock.getMockImplementation();
    let failed = false;
    fetchMock.mockImplementation((path, init) => {
      if (!failed && path === base + "/validate") {
        failed = true;
        return Promise.resolve(new Response(null, { status: 503 }));
      }
      return fallback(path, init);
    });
    const dialog = await edit(user);
    await user.selectOptions(dialog.getByLabelText("День"), "TUESDAY");
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    expect(await screen.findByText(/Не удалось проверить расписание/)).toBeTruthy();
    expect(screen.getByText("Изменения сохранены.")).toBeTruthy();
    expect(screen.getAllByText("Аудитория занята")).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "Проверить расписание" }));
    expect(screen.queryByText(/Не удалось проверить расписание/)).toBeNull();
    expect(fetchMock.mock.calls.filter(([, init]) => init.method === "PATCH")).toHaveLength(1);
  });
});

const processingKey = "schedule-processing-job:u-1:42:s-1";

afterEach(() => {
  sessionStorage.removeItem(processingKey);
  sessionStorage.removeItem("generation-job:42");
});

describe("Обработка существующего расписания", () => {
  function mockProcessing(fetchMock, status = "QUEUED", diagnostics = [], results = []) {
    const fallback = fetchMock.getMockImplementation();
    fetchMock.mockImplementation((path, init = {}) => {
      if ([base + "/reoptimize", base + "/auto-repair"].includes(path) && init.method === "POST") {
        return Promise.resolve(Response.json({ job_id: "processing-1", status: "QUEUED" }, { status: 202 }));
      }
      if (path === "/api/generation-jobs/processing-1") {
        return Promise.resolve(Response.json({
          id: "processing-1", project_id: "42", job_type: "AUTO_REPAIR",
          status, progress: status === "COMPLETED" ? 100 : null, diagnostics
        }));
      }
      if (path === "/api/generation-jobs/processing-1/schedules") {
        return Promise.resolve(Response.json(results));
      }
      if (path === "/api/generation-jobs/processing-1/cancel") {
        return Promise.resolve(Response.json({ id: "processing-1", status: "CANCELLED" }));
      }
      return fallback(path, init);
    });
  }

  it.each([
    ["Полная оптимизация", "FULL"],
    ["Оптимизация с минимизацией изменений", "MIN_CHANGES"]
  ])("запускает режим %s и не смешивает его с генерацией", async (label, mode) => {
    const { user, fetchMock } = openEditor();
    mockProcessing(fetchMock);
    sessionStorage.setItem("generation-job:42", "other-job");
    await user.click(await screen.findByRole("button", { name: label }));
    expect(await screen.findByText("В очереди")).toBeTruthy();
    const request = fetchMock.mock.calls.find(([path]) => path === base + "/reoptimize")[1];
    expect(JSON.parse(request.body)).toEqual({ mode });
    expect(sessionStorage.getItem(processingKey)).toBe("processing-1");
    expect(sessionStorage.getItem("generation-job:42")).toBe("other-job");
    expect(screen.getByRole("button", { name: label }).disabled).toBe(true);
    await user.click(screen.getByRole("button", { name: "Отменить расчёт" }));
    expect(await screen.findByText("Расчёт отменён.")).toBeTruthy();
  });

  it("передаёт независимые фиксации для разных занятий после сохранения изменений", async () => {
    const { user, fetchMock } = openEditor();
    mockProcessing(fetchMock);
    const dialog = await edit(user);
    await user.selectOptions(dialog.getByLabelText("День"), "WEDNESDAY");
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    await screen.findByText("Изменения сохранены.");
    await user.click(screen.getByRole("checkbox", { name: "Зафиксировать день · Физика" }));
    await user.click(screen.getByRole("checkbox", { name: "Зафиксировать время · Алгебра" }));
    await user.click(screen.getByRole("checkbox", { name: "Зафиксировать время · Физика" }));
    await user.click(screen.getByRole("button", { name: "Автоматическая корректировка" }));
    await screen.findByText("В очереди");
    const request = fetchMock.mock.calls.find(([path]) => path === base + "/auto-repair")[1];
    expect(JSON.parse(request.body)).toEqual({
      pins: [{ entry_id: "one", fields: ["DAY", "TIME"] }, { entry_id: "two", fields: ["TIME"] }]
    });
  });

  it("передаёт только день, если время не закреплено", async () => {
    const { user, fetchMock } = openEditor();
    mockProcessing(fetchMock);
    await user.click(await screen.findByRole("checkbox", { name: "Зафиксировать день · Физика" }));
    await user.click(screen.getByRole("button", { name: "Автоматическая корректировка" }));
    await screen.findByText("В очереди");
    const request = fetchMock.mock.calls.find(([path]) => path === base + "/auto-repair")[1];
    expect(JSON.parse(request.body)).toEqual({ pins: [{ entry_id: "one", fields: ["DAY"] }] });
  });

  it("восстанавливает завершённое задание и предоставляет ссылку на результат", async () => {
    sessionStorage.setItem(processingKey, "processing-1");
    const { fetchMock } = openEditor();
    mockProcessing(fetchMock, "COMPLETED", [], [
      { id: "new-schedule", project_id: "42", job_id: "processing-1", source: "GENERATED", result_index: 1 }
    ]);
    const link = await screen.findByRole("link", { name: "Открыть расписание" });
    expect(link.getAttribute("href")).toBe("/projects/42/schedules/new-schedule");
    expect(fetchMock.mock.calls.some(([path]) => path === "/api/generation-jobs/processing-1")).toBe(true);
  });

  it("отображает диагностику, если решение отсутствует", async () => {
    sessionStorage.setItem(processingKey, "processing-1");
    const { fetchMock } = openEditor(undefined, { resources: {
      rooms, teachers, subjects: [{ id: "s1", name: "Химия" }],
      groups: [{ id: "g1", name: "Группа Б", subgroups: [] }],
      workloads: [{ id: "load-1", subject_id: "s1", lesson_type: "LECTURE", group_id: "g1" }],
      constraints: [{ id: "constraint-1", constraint_type: "FIXED_DAY", scope: { type: "GROUP", id: "g1" } }]
    } });
    mockProcessing(fetchMock, "COMPLETED", [{ message: "Фиксации несовместимы", workload_ids: ["load-1"], constraint_ids: ["constraint-1"] }]);
    expect(await screen.findByText("Фиксации несовместимы")).toBeTruthy();
    expect(await screen.findByText(/Учебные нагрузки: Химия.*Группа Б/)).toBeTruthy();
    expect(await screen.findByText(/Конфликтующие ограничения: Фиксированный день · Группа Б/)).toBeTruthy();
    await waitFor(() => expect(screen.getByText("Допустимое расписание не найдено.")).toBeTruthy());
    expect(screen.queryByRole("link", { name: "Открыть расписание" })).toBeNull();
  });

  it("разрешает редактировать импорт без справочников и не требует заполнения необязательных полей", async () => {
    const entry = { ...first, room_id: null, room_name: null, lesson_format: null, teachers: [] };
    const { user, fetchMock } = openEditor([entry], { source: "IMPORTED", resources: {} });
    await screen.findByText(/Проверка учитывает только доступные исходные данные/);
    const dialog = await edit(user);
    await user.selectOptions(dialog.getByLabelText("День"), "WEDNESDAY");
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    await screen.findByText("Изменения сохранены.");
    const request = fetchMock.mock.calls.find(([, init]) => init.method === "PATCH")[1];
    expect(JSON.parse(request.body)).toEqual({ weekday: "WEDNESDAY" });
  });
});
