import { describe, expect, it } from "vitest";

import { ApiError } from "../src/api/client.js";
import { toFormErrors } from "../src/features/project-editor/formErrors.js";

const apiError = (status, code, message, details = {}) =>
  new ApiError({ status, code, message, details });

describe("toFormErrors (project editor)", () => {
  it("puts a domain error on its field", () => {
    const error = apiError(409, "SUBJECT_NAME_TAKEN", "Такая дисциплина уже есть", { field: "name" });

    expect(toFormErrors(error)).toEqual({
      fields: { name: "Такая дисциплина уже есть" },
      form: "name — Такая дисциплина уже есть"
    });
  });

  it.each([
    ["capabilities.0.subject_id", "capabilities"],
    ["availability.0.end_time", "availability"],
    ["preferences.0.end_time", "preferences"]
  ])("maps domain error %s to field %s", (field, root) => {
    const error = apiError(422, "INVALID_VALUE", "Некорректные данные", { field });

    expect(toFormErrors(error)).toEqual({
      fields: { [root]: `${field} — Некорректные данные` },
      form: `${field} — Некорректные данные`
    });
  });

  it("marks top-level fields of a request validation error", () => {
    const error = apiError(422, "VALIDATION_ERROR", "Проверьте введённые данные", {
      fields: [
        { field: "availability.0.start_time", reason: "bad time" },
        { field: "availability.2.end_time", reason: "too early" }
      ]
    });

    expect(toFormErrors(error)).toEqual({
      fields: { availability: "availability.0.start_time — bad time\navailability.2.end_time — too early" },
      form: "availability.0.start_time — bad time\navailability.2.end_time — too early"
    });
  });

  it("shows errors without a field above the form", () => {
    const error = apiError(409, "SUBJECT_IN_USE", "Дисциплина используется");

    expect(toFormErrors(error)).toEqual({ fields: {}, form: "Дисциплина используется" });
  });

  it("falls back to a generic message", () => {
    expect(toFormErrors(new Error("boom")).form).toBe("Что-то пошло не так. Повторите попытку");
  });
});
