import { api } from "../../api/client.js";

const projectPath = (projectId) => `/projects/${encodeURIComponent(projectId)}`;
const filePath = (fileId) => `/files/${encodeURIComponent(fileId)}`;

function importFile(projectId, file, mode, { mapping = {}, resource } = {}) {
  const body = new FormData();
  body.append("file", file);
  body.append("import_mode", mode);
  if (Object.keys(mapping).length) body.append("mapping", JSON.stringify(mapping));
  if (resource !== undefined) body.append("resource", resource);
  return api.post(`${projectPath(projectId)}/imports`, body);
}

export function importSchedule(projectId, file, mapping = {}) {
  return importFile(projectId, file, "SCHEDULE", { mapping });
}

export function importResources(projectId, file, resource, mapping = {}) {
  return importFile(projectId, file, "RESOURCE", { resource, mapping });
}

export function importProject(projectId, file) {
  return importFile(projectId, file, "PROJECT");
}

export function exportSchedule(projectId, scheduleId, format) {
  return api.post(`${projectPath(projectId)}/exports`, {
    scope: "SCHEDULE",
    schedule_id: scheduleId,
    file_format: format
  });
}

export function exportProject(projectId) {
  return api.post(`${projectPath(projectId)}/exports`, {
    scope: "PROJECT",
    file_format: "json"
  });
}

export function listFiles(projectId, category) {
  const query = category ? `?category=${encodeURIComponent(category)}` : "";
  return api.get(`${projectPath(projectId)}/files${query}`);
}

export function downloadFile(fileId) {
  return api.get(filePath(fileId), { responseType: "blob" });
}

export function deleteFile(fileId) {
  return api.delete(filePath(fileId));
}

export function previewImport(projectId, file, mode, resource) {
  const body = new FormData();
  body.append("file", file);
  body.append("import_mode", mode);
  if (mode === "RESOURCE") body.append("resource", resource);
  return api.post(`${projectPath(projectId)}/imports/preview`, body);
}

export function listSchedules(projectId, options) {
  return api.get(`${projectPath(projectId)}/schedules`, options);
}
