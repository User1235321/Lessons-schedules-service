import { api } from "../../api/client.js";

export function importSchedule(projectId, file, mapping) {
  const body = new FormData();
  body.append("file", file);
  body.append("import_mode", "SCHEDULE");
  if (Object.keys(mapping).length) body.append("mapping", JSON.stringify(mapping));
  return api.post(`/projects/${encodeURIComponent(projectId)}/imports`, body);
}
