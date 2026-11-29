import { appendFile, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";
import { randomUUID } from "node:crypto";
import { setTimeout as sleep } from "node:timers/promises";

const directory = process.env.PERF_DEMO_DIR;
const { chromium } = createRequire(join(directory, "package.json"))("playwright-core");
const frontend = "http://127.0.0.1:55173";
const apiRoot = "http://127.0.0.1:58000";
const phases = ["prepare", "snapshot", "search", "receive", "finalize", "lock_wait", "save_result", "late"];
const selection = process.argv.find((arg) => arg.startsWith("--phases="))?.split("=")[1].split(",");
const smoke = process.argv.includes("--smoke");
const repeatsUi = smoke ? 2 : 25;
const repeatsCancel = smoke ? 1 : 8;
const email = `perf-${randomUUID()}@example.org`;
const password = "demo-perf-123";
const weekdays = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"];
const eventsPath = join(directory, "events.jsonl");
const resultPath = join(directory, process.env.PERF_RESULTS_NAME ?? "results.jsonl");
const projectPath = (id, suffix) => `/projects/${id}${suffix ? "/" + suffix : ""}`;
let token;

async function request(path, { data, form, expected = data || form ? 201 : 200 } = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  if (data) headers["Content-Type"] = "application/json";
  const response = await fetch(apiRoot + path, {
    method: data || form ? "POST" : "GET",
    headers,
    body: data ? JSON.stringify(data) : form
  });
  const body = await response.json();
  if (response.status !== expected) {
    throw new Error(`${path} returned ${response.status}: ${JSON.stringify(body)}`);
  }
  return body;
}

async function createResources(project, count, roomCount) {
  const prefix = projectPath(project);
  for (let index = 0; index < roomCount; index++) {
    await request(prefix + "/rooms", { data: {
      name: `Demo room ${index}`, capacity: 50, room_type: "LECTURE",
      availability: weekdays.map((weekday) => ({
        week: "ANY", weekday, start_time: "08:00", end_time: "18:00"
      }))
    } });
  }
  for (let index = 0; index < count; index++) {
    const group = await request(prefix + "/groups", { data: {
      name: `Demo group ${index}`, student_count: 20
    } });
    const subject = await request(prefix + "/subjects", { data: { name: `Demo subject ${index}` } });
    await request(prefix + "/teachers", { data: {
      full_name: `Demo teacher ${index}`,
      capabilities: [{ subject_id: subject.id, lesson_type: "LECTURE" }],
      availability: weekdays.map((day) => ({ week: "ANY", day, start: "08:00", end: "18:00" }))
    } });
    await request(prefix + "/workloads", { data: {
      subject_id: subject.id, group_id: group.id, lesson_type: "LECTURE",
      lesson_format: "ONSITE", occurrences_per_cycle: 2, required_teacher_count: 1
    } });
  }
}

async function seed() {
  const user = await request("/auth/register", { data: { email, password } });
  token = user.access_token;
  const projects = [];
  for (let index = 1; index <= 12; index++) {
    const name = `Demo project ${String(index).padStart(2, "0")}`;
    projects.push(await request("/projects", { data: { name } }));
  }
  const active = projects[0];
  const workerProject = projects[1];
  await createResources(active.id, 12, 6);
  await createResources(workerProject.id, 1, 1);
  const schedules = [];
  for (let variant = 0; variant < 4; variant++) {
    const entries = [];
    for (const week of ["ODD", "EVEN"]) {
      for (const weekday of weekdays) {
        for (const hour of [8, 10, 12, 14, 16]) {
          for (const group of [0, 1]) {
            entries.push({
              week, weekday,
              start_time: `${String(hour).padStart(2, "0")}:00`,
              end_time: `${String(hour + 1).padStart(2, "0")}:40`,
              subject_name: `Demo lesson ${String(entries.length).padStart(3, "0")}`,
              participant_label: `Demo group ${group}`,
              room_name: `Demo room ${group}`
            });
          }
        }
      }
    }
    const form = new FormData();
    form.append("import_mode", "SCHEDULE");
    form.append("file", new Blob([JSON.stringify(entries)], { type: "application/json" }), `demo-${variant}.json`);
    const result = await request(projectPath(active.id, "imports"), { form, expected: 200 });
    if (result.imported_count !== 120) throw new Error(JSON.stringify(result));
    schedules.push(result.schedule_ids[0]);
  }
  return { active, workerProject, schedules };
}

async function until(label, check, timeout = 12000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await sleep(10);
  }
  throw new Error(`Timed out waiting for ${label}`);
}

async function events(jobId) {
  const text = await readFile(eventsPath, "utf-8");
  return text.trim().split(/\r?\n/).filter((line) => line.startsWith("{") && line.endsWith("}"))
    .map((line) => JSON.parse(line)).filter((row) => row.job_id === jobId);
}

const record = async (row) => appendFile(resultPath, JSON.stringify(row) + "\n");
const tab = (page, name) => page.getByRole("tab", { name, exact: true });
const button = (page, name) => page.getByRole("button", { name, exact: true });
const link = (page, name) => page.getByRole("link", { name, exact: true }).first();
const readyLink = (id) => `a[href="/projects/${id}"]`;
const scheduleLink = (project, schedule) => `a[href="${projectPath(project, "schedules/" + schedule)}"]`;

async function measuredClick(locator, expected) {
  await locator.evaluate((element, requirements) => {
    window.demoMeasurement = null;
    element.addEventListener("click", (event) => {
      const click = performance.now();
      const started = performance.timeOrigin + click;
      if (!event.isTrusted) return;
      if (requirements.length === 0) {
        window.demoMeasurement = { started };
        return;
      }
      const matches = ({ selector, text, count = 1 }) =>
        [...document.querySelectorAll(selector)].filter((item) =>
          item.getClientRects().length && getComputedStyle(item).visibility === "visible" &&
          !item.matches("[disabled], [aria-disabled='true']") &&
          (!text || item.textContent.trim().includes(text))
        ).length >= count;
      function frame() {
        if (requirements.every(matches)) {
          requestAnimationFrame(() => {
            if (requirements.every(matches)) window.demoMeasurement = {
              started, elapsed: performance.now() - click
            };
            else requestAnimationFrame(frame);
          });
        } else if (performance.now() - click < 10000) requestAnimationFrame(frame);
      }
      requestAnimationFrame(frame);
    }, { capture: true, once: true });
  }, expected);
  await locator.click();
  const page = locator.page();
  await page.waitForFunction(() => window.demoMeasurement !== null, { }, { timeout: 10000 });
  return page.evaluate(() => window.demoMeasurement);
}

async function uiSeries(page, data) {
  const { active, schedules } = data;
  const list = [
    { selector: 'ul[aria-label="Проекты"] a', count: 12 },
    { selector: readyLink(active.id), text: active.name }
  ];
  const inProject = async () => {
    if (!(await page.getByRole("tab", { name: "Дисциплины" }).count())) {
      await page.locator(readyLink(active.id)).click();
    }
    await tab(page, "Дисциплины").waitFor();
  };
  const uiTests = [{
    key: "projects",
    setup: inProject,
    click: () => link(page, "Мои проекты"),
    ready: list
  }];
  const sections = [
    ["Дисциплины", "Demo subject 0", 12],
    ["Преподаватели", "Demo teacher 0", 12],
    ["Аудитории", "Demo room 0", 6],
    ["Группы", "Demo group 0", 12],
    ["Нагрузка", "Demo subject 0", 12],
    ["Расписания", null, 4]
  ];
  for (const [label, sample, count] of sections) {
    uiTests.push({
      key: `section:${label}`,
      setup: async () => {
        await inProject();
        await tab(page, "Настройки").click();
        await page.locator("input[type=checkbox]").first().waitFor();
      },
      click: () => tab(page, label),
      ready: sample ? [
        { selector: "main tbody tr", count },
        { selector: "main tbody tr td", text: sample },
        { selector: "main button:not([role=tab])", text: "Добавить" }
      ] : [
        { selector: `a[href^="/projects/${active.id}/schedules/"]`, count },
        { selector: scheduleLink(active.id, schedules[0]) }
      ]
    });
  }
  uiTests.push({
    key: "saved_schedule",
    setup: async () => {
      await inProject();
      await tab(page, "Расписания").click();
      await page.locator(scheduleLink(active.id, schedules[0])).waitFor();
    },
    click: () => page.locator(scheduleLink(active.id, schedules[0])),
    ready: [
      { selector: 'table[aria-label="Занятия выбранной недели"] tbody tr', count: 60 },
      { selector: 'table[aria-label="Занятия выбранной недели"] td', text: "Demo lesson 000" },
      { selector: "button", text: "Чётная неделя" }
    ]
  });
  for (const item of uiTests) {
    for (let index = -3; index < repeatsUi; index++) {
      const row = { suite: "ui", operation: item.key, warmup: index < 0, attempt: index + 4 };
      try {
        await item.setup();
        Object.assign(row, await measuredClick(item.click(), item.ready));
      } catch (error) {
        row.error = error.message;
      }
      await record(row);
      if (row.error) {
        console.error(item.key, row.error);
        await page.goto(frontend + "/projects");
        await page.locator(readyLink(active.id)).waitFor();
        if (smoke) throw new Error(row.error);
      }
    }
    console.log("ui", item.key);
  }
}

async function waitForTerminal(jobId) {
  return until("terminal API state", async () => {
    const job = await request(`/generation-jobs/${jobId}`);
    return ["CANCELLED", "COMPLETED", "FAILED"].includes(job.status) && job.status;
  });
}

async function cancellation(page, phase) {
  await writeFile(join(directory, "phase.txt"), phase);
  const start = button(page, "Запустить расчёт");
  await until("start button enabled", () => start.isEnabled());
  const queued = page.waitForResponse((response) =>
    response.request().method() === "POST" && response.url().endsWith("/generation-jobs"));
  await start.click();
  const queuedResponse = await queued;
  if (queuedResponse.status() !== 202) throw new Error(await queuedResponse.text());
  const { job_id: jobId } = await queuedResponse.json();
  const release = () => writeFile(join(directory, `release-${jobId}`), "");
  const cancelPath = `/generation-jobs/${jobId}/cancel`;
  const matchEvent = (rows, name) => rows.find((row) => row.event === name);
  let started, httpAt, status, phaseAt;
  try {
    if (phase === "late") {
      const terminal = await waitForTerminal(jobId);
      if (terminal !== "COMPLETED") throw new Error(`unexpected terminal state ${terminal}`);
      ({ started, httpAt, status } = await page.evaluate(async ({ cancelPath, token }) => {
        const started = performance.timeOrigin + performance.now();
        const response = await fetch("/api" + cancelPath, {
          method: "POST", headers: { Authorization: `Bearer ${token}` }
        });
        return { started, httpAt: performance.timeOrigin + performance.now(), status: response.status };
      }, { cancelPath, token }));
    } else {
      const entered = await until(phase, async () => {
        return (await events(jobId)).find((row) => row.event === "phase" && row.phase === phase);
      });
      phaseAt = entered.ms;
      const http = page.waitForResponse((response) => response.url().endsWith(cancelPath))
        .then((response) => ({ status: response.status(), httpAt: Date.now() }));
      ({ started } = await measuredClick(button(page, "Отменить расчёт"), []));
      if (phase === "lock_wait" || phase === "save_result") {
        await until("observed SQL lock or Redis flag", async () => {
          const rows = await events(jobId);
          return matchEvent(rows, "postgres_lock_wait") || matchEvent(rows, "redis_flag");
        });
      } else if (["snapshot", "search", "receive"].includes(phase)) {
        await until("first cancellation action", async () => matchEvent(await events(jobId), "worker_action"));
      } else {
        await http;
      }
      await release();
      ({ status, httpAt } = await http);
    }
    const terminal = await waitForTerminal(jobId);
    let rows = await until("terminal SQL commit probe", async () => {
      const records = await events(jobId);
      return matchEvent(records, "terminal_commit") && records;
    });
    if (phase !== "late" && !matchEvent(rows, "worker_action")) {
      await sleep(Math.max(0, started + 2050 - Date.now()));
      rows = await events(jobId);
    }
    const action = matchEvent(rows, "worker_action");
    const flag = matchEvent(rows, "redis_flag");
    return {
      phase, jobId, started, phaseAt, httpAt, status, terminal, observedUntil: Date.now(),
      workerAt: action?.ms, kind: action?.kind,
      flagAt: flag?.ms, terminalAt: matchEvent(rows, "terminal_commit")?.ms,
      lockAt: matchEvent(rows, "cancel_lock_enter")?.ms,
      lockReturnAt: matchEvent(rows, "cancel_lock_return")?.ms,
      postgresLockAt: matchEvent(rows, "postgres_lock_wait")?.ms
    };
  } finally {
    await release();
  }
}

async function cancellationSeries(page, data) {
  await page.goto(frontend + projectPath(data.workerProject.id, "generation"));
  for (const phase of selection ?? phases) {
    for (let index = -1; index < repeatsCancel; index++) {
      const row = { suite: "cancel", phase, warmup: index < 0, attempt: index + 2 };
      try {
        Object.assign(row, await cancellation(page, phase));
      } catch (error) {
        row.error = error.message;
      }
      await record(row);
      if (row.error) throw new Error(`${phase}: ${row.error}`);
    }
    console.log("cancel", phase);
  }
}

const executablePath = process.env.PERF_CHROME ??
  "C:/Program Files/Google/Chrome/Application/chrome.exe";
await writeFile(resultPath, "");
const data = await seed();
const browser = await chromium.launch({ executablePath, headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(10000);
  await page.goto(frontend + "/login");
  await page.getByLabel("Электронная почта").fill(email);
  await page.getByLabel("Пароль", { exact: true }).fill(password);
  await button(page, "Войти").click();
  await page.locator(readyLink(data.active.id)).waitFor();
  const clockSamples = [];
  for (let i = 0; i < 10; i++) {
    const send = Date.now();
    const browserMs = await page.evaluate(() => performance.timeOrigin + performance.now());
    clockSamples.push({ send, browserMs, receive: Date.now() });
  }
  await record({ suite: "metadata", chrome: browser.version(), node: process.version,
    clockSamples, projects: 12, sections: 12, schedules: 4, lessons: 120, users: 1,
    maxParallelCalculations: 1, uiRepeats: repeatsUi, cancelRepeats: repeatsCancel,
    activeProject: data.active.id, workerProject: data.workerProject.id });
  if (!process.argv.includes("--skip-ui")) await uiSeries(page, data);
  if (!process.argv.includes("--skip-cancel")) await cancellationSeries(page, data);
} finally {
  await browser.close();
}
