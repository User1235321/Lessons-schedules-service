import { screen, waitForElementToBeRemoved, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { createResourceMapping, fileError, initialMapping, resources } from "../src/features/import-export/importModel.js";
import { renderRoute } from "./renderRoute.jsx";

async function select(user, label, option) {
  await user.click(await screen.findByRole("combobox", { name: label }));
  await user.click(await screen.findByRole("option", { name: option }));
}

const stored = {
  id: "file-1", category: "EXPORT", original_name: "schedule.xlsx",
  file_format: "xlsx", size_bytes: 100, created_at: "2026-11-27T10:00:00Z"
};

function mockRoute(respond) {
  const view = renderRoute("/projects/42/files");
  const fallback = view.fetchMock.getMockImplementation();
  view.fetchMock.mockImplementation((path, init) => respond(path, init) ?? fallback(path, init));
  return view;
}

describe("Импорт ресурсов и восстановление", () => {
  it.each(resources)("сопоставляет колонки и передаёт тип ресурса %s", async (resource, label) => {
    const { user, fetchMock } = mockRoute((path) => {
      if (path === "/api/projects/42/imports/preview") {
        return Promise.resolve(Response.json({
          columns: ["name", "Лишнее"], fields: ["id", "name"], required: ["name"]
        }));
      }
      if (path === "/api/projects/42/imports") {
        return Promise.resolve(Response.json({
          imported_count: 1, schedule_ids: [], errors: [{ row: 3, field: "name", message: "Ошибка записи" }]
        }));
      }
    });
    await select(user, "Тип импорта", "Ресурсы");
    await select(user, "Тип ресурса", label);
    await user.upload(await screen.findByLabelText("Файл импорта"), new File(["name"], "data.csv"));
    await user.click(screen.getByRole("button", { name: "Получить колонки файла" }));
    await screen.findByRole("combobox", { name: "Название *" });
    await user.click(screen.getByRole("button", { name: "Импортировать ресурсы" }));
    expect(await screen.findByText("Импортировано записей: 1")).toBeTruthy();
    expect(screen.getByText(/Строка 3.*Ошибка записи/)).toBeTruthy();
    const preview = fetchMock.mock.calls.find(([path]) => path.endsWith("/imports/preview"))[1].body;
    const body = fetchMock.mock.calls.find(([path]) => path.endsWith("/imports"))[1].body;
    expect(preview.get("resource")).toBe(resource);
    expect(body.get("resource")).toBe(resource);
    expect(body.get("import_mode")).toBe("RESOURCE");
    expect(JSON.parse(body.get("mapping"))).toEqual({ name: "name" });
  });

  it("позволяет выполнить импорт с системными полями после ошибки предпросмотра", async () => {
    const { user, fetchMock } = mockRoute((path) => {
      if (path.endsWith("/imports/preview")) {
        return Promise.resolve(Response.json({
          code: "INVALID_VALUE", message: "Некорректный файл", details: { field: "file" }
        }, { status: 422 }));
      }
      if (path.endsWith("/imports")) {
        return Promise.resolve(Response.json({
          imported_count: 0, schedule_ids: [], errors: [{ field: "file", message: "Ошибка разбора файла" }]
        }));
      }
    });
    await select(user, "Тип импорта", "Ресурсы");
    await user.upload(await screen.findByLabelText("Файл импорта"), new File(["{"], "data.json"));
    await user.click(screen.getByRole("button", { name: "Получить колонки файла" }));
    expect(await screen.findByText("Некорректный файл")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Импортировать ресурсы" }));
    expect(await screen.findByText(/Ошибка разбора файла/)).toBeTruthy();
    const body = fetchMock.mock.calls.find(([path]) => path.endsWith("/imports"))[1].body;
    expect(body.get("mapping")).toBeNull();
  });

  it("восстанавливает JSON-архив после подтверждения", async () => {
    const { user, fetchMock } = mockRoute((path) => {
      if (path.endsWith("/imports")) {
        return Promise.resolve(Response.json({ imported_count: 4, schedule_ids: ["restored"], errors: [] }));
      }
    });
    await select(user, "Тип импорта", "Полный проект");
    await user.upload(await screen.findByLabelText("Файл импорта"), new File(["{}"], "archive.json"));
    const button = screen.getByRole("button", { name: "Восстановить проект" });
    expect(button.disabled).toBe(true);
    await user.click(screen.getByRole("checkbox", { name: "Подтверждаю восстановление в пустой проект" }));
    await user.click(button);
    expect(await screen.findByText("Проект восстановлен.")).toBeTruthy();
    const body = fetchMock.mock.calls.find(([path]) => path.endsWith("/imports"))[1].body;
    expect(body.get("import_mode")).toBe("PROJECT");
    expect(body.get("mapping")).toBeNull();
    expect(screen.getByRole("link", { name: "Открыть расписание" }).getAttribute("href"))
      .toBe("/projects/42/schedules/restored");
  });

  it("показывает ошибку восстановления и не предлагает расписания", async () => {
    const { user } = mockRoute((path) => {
      if (path.endsWith("/imports")) {
        return Promise.resolve(Response.json({
          imported_count: 0, schedule_ids: [], errors: [{ field: "project", message: "Для восстановления нужен пустой проект" }]
        }));
      }
    });
    await select(user, "Тип импорта", "Полный проект");
    await user.upload(await screen.findByLabelText("Файл импорта"), new File(["{}"], "archive.json"));
    await user.click(screen.getByRole("checkbox", { name: "Подтверждаю восстановление в пустой проект" }));
    await user.click(screen.getByRole("button", { name: "Восстановить проект" }));
    expect(await screen.findByText(/Для восстановления нужен пустой проект/)).toBeTruthy();
    expect(screen.queryByText("Проект восстановлен.")).toBeNull();
  });

  it("проверяет обязательность выбора, уникальность и допустимый формат", () => {
    expect(initialMapping({ fields: ["name", "id"], columns: ["name", "Примечание"] })).toEqual({ name: "name" });
    expect(createResourceMapping({ name: "Название", id: "" })).toEqual({ Название: "name" });
    expect(() => createResourceMapping({ id: "ID" })).toThrow();
    expect(() => createResourceMapping({ id: "A", name: "A" })).toThrow();
    expect(fileError({ name: "a.csv", size: 1 }, "PROJECT")).toBeTruthy();
    const largeFile = { name: "a.json", size: 16 * 1024 ** 2 + 1 };
    expect(fileError(largeFile, "PROJECT")).toBeNull();
    expect(fileError(largeFile, "SCHEDULE")).toBeTruthy();
    expect(fileError(largeFile, "RESOURCE")).toBeTruthy();
    expect(fileError({ name: "a.json", size: 64 * 1024 ** 2 }, "PROJECT")).toBeNull();
    expect(fileError({ name: "a.json", size: 64 * 1024 ** 2 + 1 }, "PROJECT")).toBeTruthy();
  });
});

describe("Экспорт и история", () => {
  it.each(["json", "csv", "xlsx", "ods"])("экспортирует выбранное расписание в %s", async (format) => {
    const { user, fetchMock } = mockRoute((path) => {
      if (path.endsWith("/schedules")) {
        return Promise.resolve(Response.json([{ id: "server-schedule", source: "IMPORTED" }]));
      }
      if (path.endsWith("/exports")) return Promise.resolve(Response.json(stored));
    });
    await user.click(await screen.findByRole("tab", { name: "Экспорт" }));
    await select(user, "Расписание для экспорта", /server-schedule/);
    await select(user, "Формат экспорта", format.toUpperCase());
    await user.click(screen.getByRole("button", { name: "Экспортировать" }));
    expect(await screen.findByText(/Файл сформирован/)).toBeTruthy();
    const request = fetchMock.mock.calls.find(([path]) => path.endsWith("/exports"))[1];
    expect(JSON.parse(request.body)).toEqual({ scope: "SCHEDULE", schedule_id: "server-schedule", file_format: format });
  });

  it("экспортирует полный проект только в JSON", async () => {
    const { user, fetchMock } = mockRoute((path) => {
      if (path.endsWith("/exports")) return Promise.resolve(Response.json({ ...stored, original_name: "project.json" }));
    });
    await user.click(await screen.findByRole("tab", { name: "Экспорт" }));
    await select(user, "Тип экспорта", "Полный проект");
    await user.click(screen.getByRole("button", { name: "Экспортировать" }));
    expect(await screen.findByText(/project.json/)).toBeTruthy();
    const request = fetchMock.mock.calls.find(([path]) => path.endsWith("/exports"))[1];
    expect(JSON.parse(request.body)).toEqual({ scope: "PROJECT", file_format: "json" });
  });

  it("фильтрует историю и удаляет файл после подтверждения", async () => {
    let removed = false;
    const { user, fetchMock } = mockRoute((path, init) => {
      if (path.includes("/projects/42/files")) {
        return Promise.resolve(Response.json(removed ? [] : [stored]));
      }
      if (path === "/api/files/file-1" && init.method === "DELETE") {
        removed = true;
        return Promise.resolve(new Response(null, { status: 204 }));
      }
    });
    await user.click(await screen.findByRole("tab", { name: "История файлов" }));
    expect(await screen.findByText(stored.original_name)).toBeTruthy();
    await select(user, "Тип файла", "Выгрузки");
    expect(await screen.findByText(stored.original_name)).toBeTruthy();
    expect(fetchMock.mock.calls.some(([path]) => path === "/api/projects/42/files?category=EXPORT")).toBe(true);
    await user.click(screen.getByRole("button", { name: "Удалить schedule.xlsx" }));
    const dialog = screen.getByRole("dialog");
    const closing = waitForElementToBeRemoved(dialog);
    await user.click(within(dialog).getByRole("button", { name: "Отмена" }));
    await closing;
    expect(removed).toBe(false);
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false);
    await user.click(screen.getByRole("button", { name: "Удалить schedule.xlsx" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Удалить" }));
    expect(await screen.findByText("Файлов пока нет.")).toBeTruthy();
  });

  it("скачивает сохранённый файл с авторизацией и исходным именем", async () => {
    const createUrl = vi.fn(() => "blob:download");
    const revokeUrl = vi.fn();
    vi.stubGlobal("URL", Object.assign(class extends URL {}, { createObjectURL: createUrl, revokeObjectURL: revokeUrl }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () {
      expect(this.download).toBe(stored.original_name);
    });
    try {
      const { user, fetchMock } = mockRoute((path) => {
        if (path === "/api/projects/42/files") return Promise.resolve(Response.json([stored]));
        if (path === "/api/files/file-1") return Promise.resolve(new Response(new Uint8Array([0, 255])));
      });
      await user.click(await screen.findByRole("tab", { name: "История файлов" }));
      await user.click(await screen.findByRole("button", { name: "Скачать schedule.xlsx" }));
      expect(click).toHaveBeenCalledOnce();
      expect(createUrl).toHaveBeenCalledOnce();
      const request = fetchMock.mock.calls.find(([path]) => path === "/api/files/file-1")[1];
      expect(request.headers.Authorization).toBe("Bearer test-token");
    } finally {
      click.mockRestore();
    }
  });
});
