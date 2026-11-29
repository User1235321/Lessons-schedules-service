import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { createScheduleMapping } from "../src/features/import-export/scheduleMapping.js";
import { renderRoute } from "./renderRoute.jsx";

describe("Импорт расписания", () => {
  it.each(["xlsx", "ods", "csv", "json"])("отправляет файл %s и показывает результат частичного импорта", async (extension) => {
    const { user, fetchMock } = renderRoute("/projects/42/files");
    const fallback = fetchMock.getMockImplementation();
    fetchMock.mockImplementation((path, init) => {
      if (path === "/api/projects/42/imports") {
        return Promise.resolve(Response.json({
          imported_count: 1, schedule_ids: ["s-1"],
          errors: [{ row: 2, field: "weekday", message: "Некорректный день" }],
          validation: { status: "invalid", conflicts: [{ message: "Аудитория занята" }] }
        }));
      }
      return fallback(path, init);
    });
    const file = new File(["data"], `schedule.${extension}`);
    await user.upload(await screen.findByLabelText("Файл расписания"), file);
    await user.click(screen.getByRole("button", { name: "Импортировать расписание" }));
    expect(await screen.findByText("Импортировано занятий: 1")).toBeTruthy();
    expect(screen.getByText(/Некорректный день/)).toBeTruthy();
    expect(screen.getByText("Аудитория занята")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Редактировать расписание" }).getAttribute("href"))
      .toBe("/projects/42/schedules/s-1/edit");
    const request = fetchMock.mock.calls.find(([path]) => path === "/api/projects/42/imports")[1];
    expect(request.body.get("file").name).toBe(file.name);
    expect(request.body.get("import_mode")).toBe("SCHEDULE");
    expect(request.body.get("mapping")).toBeNull();
  });

  it("передаёт ручное сопоставление колонок в запросе", async () => {
    const { user, fetchMock } = renderRoute("/projects/42/files");
    const fallback = fetchMock.getMockImplementation();
    fetchMock.mockImplementation((path, init) => path === "/api/projects/42/imports"
      ? Promise.resolve(Response.json({ imported_count: 0, schedule_ids: [], errors: [], validation: null }))
      : fallback(path, init));
    await user.upload(await screen.findByLabelText("Файл расписания"), new File(["data"], "schedule.csv"));
    await user.click(screen.getByRole("checkbox", { name: "Сопоставить столбцы вручную" }));
    for (const [label, value] of [["Неделя", "Нед"], ["День", "Д"], ["Начало", "С"], ["Окончание", "По"]]) {
      await user.type(screen.getByRole("textbox", { name: new RegExp(label) }), value);
    }
    await user.click(screen.getByRole("button", { name: "Импортировать расписание" }));
    await screen.findByText("Импортировано занятий: 0");
    const request = fetchMock.mock.calls.find(([path]) => path === "/api/projects/42/imports")[1];
    expect(JSON.parse(request.body.get("mapping"))).toEqual({ Нед: "week", Д: "weekday", С: "start_time", По: "end_time" });
  });

  it("сопоставляет только выбранные поля и не допускает повторения столбцов", () => {
    const columns = { week: "Неделя", weekday: "День", start_time: "С", end_time: "По" };
    expect(createScheduleMapping(columns)).toEqual({ Неделя: "week", День: "weekday", С: "start_time", По: "end_time" });
    expect(() => createScheduleMapping({ ...columns, room_name: "День" })).toThrow();
    expect(() => createScheduleMapping({ week: "Неделя" })).toThrow();
  });
});
