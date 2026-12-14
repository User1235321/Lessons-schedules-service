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
    const entries = JSON.parse(await form.get("file").text()).map((entry) => ({
      ...entry, id: randomUUID(), teachers: []
    }));
    const schedule = { id, project_id: project, source: "IMPORTED", job_id: null, entries };
    responses.set(`/schedules/${id}`, schedule);
    responses.get(`/projects/${project}/schedules`).push(schedule);
    return { imported_count: entries.length, schedule_ids: [id] };
  }
  const record = { ...data, id };
  if (path === "/projects") {
    Object.assign(record, {
      odd_week_days: days, even_week_days: days, time_mode: "HOUR_START", time_step_minutes: null,
      duration_mode: "UNIFORM", duration_minutes: 100, updated_at: "2026-12-14T00:00:00Z"
    });
    responses.set(`/projects/${id}`, record);
    for (const resource of ["subjects", "teachers", "rooms", "groups", "streams", "workloads",
      "constraints", "optimization-criteria", "schedules"]) responses.set(`/projects/${id}/${resource}`, []);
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
  let heldPath, releaseResponse, requestReceived, received, gate, fail = false;
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname.slice(4);
    if (path === heldPath) {
      requestReceived();
      await gate;
      if (fail) return route.fulfill({ status: 500, json: { message: "Test error" } });
    }
    assert(responses.has(path), `Unexpected API request ${path}`);
    await route.fulfill({ json: responses.get(path) });
  });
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

  for (const [label, resource] of [["Дисциплины", "subjects"], ["Потоки", "streams"],
    ["Ограничения", "constraints"], ["Оптимизация", "optimization-criteria"],
    ["Расписания", "schedules"]]) {
    const operation = operations.find((item) => item.key === `section:${label}`);
    await operation.setup();
    heldPath = `/projects/${data.active.id}/${resource}`;
    gate = new Promise((resolve) => { releaseResponse = resolve; });
    received = new Promise((resolve) => { requestReceived = resolve; });
    await operation.click().click();
    await received;
    await page.getByRole("progressbar").waitFor();
    assert.equal(await page.evaluate((ready) => window.demoReady(ready), operation.ready), false);
    fail = true;
    releaseResponse();
    await page.getByRole("alert").waitFor();
    assert.equal(await page.evaluate((ready) => window.demoReady(ready), operation.ready), false);
    heldPath = undefined;
    fail = false;
    await page.getByRole("button", { name: "Повторить" }).click();
    await page.waitForFunction((ready) => window.demoReady(ready), operation.ready);
    console.log(`${label}: loading/error/retry`);
  }
} finally {
  await browser.close();
}
