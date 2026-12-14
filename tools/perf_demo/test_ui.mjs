import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { createRequire } from "node:module";

import { paths, projectSections } from "../../frontend/src/app/paths.js";
import { seed } from "./seed.mjs";
import { installReadiness, measuredClick, uiOperations } from "./ui.mjs";

const require = createRequire(`${process.env.PERF_DEMO_DIR}/package.json`);
const { chromium } = require("playwright-core");
const responses = new Map([
  ["/auth/refresh", { access_token: "test-token" }],
  ["/auth/me", { id: randomUUID(), email: "demo@example.org" }],
  ["/projects", []]
]);
const days = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"];
const data = await seed(async (path, { data, form }) => {
  const id = randomUUID();
  if (form) {
    const project = path.split("/")[2];
    const upload = form.get("file");
    const entries = JSON.parse(await upload.text()).map((entry) => ({
      ...entry, id: randomUUID(), teachers: []
    }));
    const schedule = { id, project_id: project, source: "IMPORTED", job_id: null, entries };
    responses.set(`/schedules/${id}`, schedule);
    responses.get(`/projects/${project}/schedules`).push(schedule);
    const file = {
      id: randomUUID(), project_id: project, category: "UPLOAD", original_name: upload.name,
      file_format: "json", size_bytes: upload.size, created_at: "2026-12-14T00:00:00Z",
      schedule_id: id, job_id: null
    };
    responses.get(`/projects/${project}/files`).push(file);
    return { file, imported_count: entries.length, schedule_ids: [id], errors: [], validation: { status: "valid", conflicts: [] } };
  }
  const record = { ...data, id };
  if (path === "/projects") {
    Object.assign(record, {
      odd_week_days: days, even_week_days: days, time_mode: "HOUR_START", time_step_minutes: null,
      duration_mode: "UNIFORM", duration_minutes: 100, updated_at: "2026-12-14T00:00:00Z"
    });
    responses.set(`/projects/${id}`, record);
    for (const resource of ["subjects", "teachers", "rooms", "groups", "streams", "workloads",
      "constraints", "optimization-criteria", "schedules", "files"]) responses.set(`/projects/${id}/${resource}`, []);
  }
  if (path.endsWith("/groups")) record.subgroups = [];
  if (path.endsWith("/rooms")) record.capabilities = [];
  responses.get(path).push(record);
  return record;
});

const browser = await chromium.launch({ executablePath: process.env.PERF_CHROME, headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(10000);
  await page.addInitScript(installReadiness);
  let hold;
  const apiPath = (url) => new URL(url).pathname.slice(4);
  await page.route("**/api/**", async (route) => {
    const path = apiPath(route.request().url());
    const pending = hold;
    if (pending?.path === path) {
      await pending.gate;
      if (pending.fail) return route.fulfill({ status: 500, json: {
        code: "INTERNAL_ERROR", message: "Test error", details: {}
      } });
    }
    assert(responses.has(path), `Unexpected API request ${path}`);
    await route.fulfill({ json: responses.get(path) });
  });

  async function withHeldRequest(path, trigger, check, timeout = 10000) {
    const pending = { path, fail: false };
    pending.gate = new Promise((resolve) => { pending.release = resolve; });
    hold = pending;
    try {
      const received = page.waitForRequest((request) =>
        request.method() === "GET" && apiPath(request.url()) === path, { timeout }
      ).catch((error) => { throw new Error(`Expected GET ${path}: ${error.message}`, { cause: error }); });
      await Promise.all([received, Promise.resolve().then(trigger)]);
      await check(pending);
    } finally {
      hold = undefined;
      pending.release();
    }
  }

  async function checkLoadingAndError(pending, ready) {
    await page.getByRole("progressbar").waitFor();
    assert.equal(await page.evaluate((target) => window.demoReady(target), ready), false);
    pending.fail = true;
    pending.release();
    await page.getByRole("alert").waitFor();
    assert.equal(await page.evaluate((target) => window.demoReady(target), ready), false);
  }

  async function retry(ready) {
    await page.getByRole("button", { name: "Повторить" }).click();
    await page.waitForFunction((target) => window.demoReady(target), ready);
  }

  await page.goto(`${process.env.PERF_FRONTEND_URL}/projects`);
  const operations = uiOperations(page, data);
  assert.deepEqual(operations.slice(1, -1).map((item) => item.ready.pathname),
    projectSections.map(({ path }) => paths.projectSection(data.active.id, path)));
  assert.equal(operations.length, 14);
  for (const operation of operations) {
    await operation.setup();
    assert.notEqual(new URL(page.url()).pathname, operation.ready.pathname);
    const measurement = await measuredClick(operation.click(), operation.ready);
    assert(Number.isFinite(measurement.elapsed));
    assert(await page.evaluate((ready) => window.demoReady(ready), operation.ready));
    console.log(operation.key);
  }

  const prefix = `/projects/${data.active.id}`;
  const asyncOperations = [
    ["projects", "/projects"],
    ...[
      ["Дисциплины", "subjects"], ["Преподаватели", "teachers"], ["Аудитории", "rooms"],
      ["Группы", "groups"], ["Потоки", "streams"], ["Нагрузка", "workloads"],
      ["Ограничения", "constraints"], ["Оптимизация", "optimization-criteria"],
      ["Расписания", "schedules"]
    ].map(([label, resource]) => [`section:${label}`, `${prefix}/${resource}`]),
    ["saved_schedule", `/schedules/${data.schedules[0]}`]
  ];
  for (const [key, path] of asyncOperations) {
    const operation = operations.find((item) => item.key === key);
    await operation.setup();
    await withHeldRequest(path, () => operation.click().click(),
      (pending) => checkLoadingAndError(pending, operation.ready));
    await retry(operation.ready);
    console.log(`${key}: loading/error/retry`);
  }

  const files = operations.find((item) => item.key === "section:Файлы");
  await files.setup();
  await measuredClick(files.click(), files.ready);
  const historyReady = { pathname: files.ready.pathname, requirements: [
    { selector: 'main [role="tab"][aria-selected="true"]', text: "История файлов" },
    { selector: 'main table[aria-label="История файлов"] tbody tr', count: data.schedules.length }
  ] };
  await withHeldRequest(`${prefix}/files`,
    () => page.getByRole("tab", { name: "История файлов" }).click(),
    (pending) => checkLoadingAndError(pending, historyReady));
  await retry(historyReady);
  for (const file of responses.get(`${prefix}/files`)) {
    await page.getByRole("row").filter({ hasText: file.original_name }).getByRole("button", {
      name: `Скачать ${file.original_name}`
    }).waitFor();
  }
  console.log("file history: loading/error/retry, four uploaded files");

  await assert.rejects(
    withHeldRequest(`${prefix}/files`, async () => {},
      async () => { assert.fail("Unexpected request"); }, 250),
    (error) => {
      assert.match(error.message, /Expected GET .*\/files:.*Timeout/);
      console.log(`Missing request rejected: ${error.message.split("\n")[0]}`);
      return true;
    }
  );
  assert.equal(hold, undefined);

  await assert.rejects(
    withHeldRequest(`${prefix}/files`, () => page.getByRole("button", { name: "Обновить" }).click(),
      async () => {
        await page.getByRole("progressbar").waitFor();
        throw new Error("Intentional readiness check failure");
      }),
    /Intentional readiness check failure/
  );
  assert.equal(hold, undefined);
  await page.waitForFunction((ready) => window.demoReady(ready), historyReady);
  console.log("Held request released after failed assertion");
} finally {
  await browser.close();
}
