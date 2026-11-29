import { ApiError } from "../../api/client.js";

export function toFormErrors(error) {
  if (!(error instanceof ApiError)) {
    return { fields: {}, form: "Что-то пошло не так. Повторите попытку" };
  }
  const issues = Array.isArray(error.details?.fields)
    ? error.details.fields
    : [{ field: error.details?.field, reason: error.message }];
  const fields = {};
  const messages = [];
  for (const { field, reason } of issues) {
    const message = reason || error.message;
    if (field) {
      const root = field.split(".")[0];
      const detail = field === root ? message : `${field} — ${message}`;
      fields[root] = [fields[root], detail].filter(Boolean).join("\n");
      messages.push(`${field} — ${message}`);
    } else {
      messages.push(message);
    }
  }
  return { fields, form: messages.join("\n") || error.message };
}
