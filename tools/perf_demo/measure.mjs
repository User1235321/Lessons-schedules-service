import { appendFile, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";
import { randomUUID } from "node:crypto";
import { pathToFileURL } from "node:url";
import { setTimeout as sleep } from "node:timers/promises";

import { projectPath, seed } from "./seed.mjs";
import { installReadiness, measuredClick, readyLink, uiOperations } from "./ui.mjs";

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
const eventsPath = join(directory, "events.jsonl");
const resultPath = join(directory, process.env.PERF_RESULTS_NAME ?? "results.jsonl");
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
const button = (page, name) => page.getByRole("button", { name, exact: true });

export async function uiSeries(page, data) {
  const uiTests = uiOperations(page, data);
  for (const item of uiTests) {
    for (let index = -3; index < repeatsUi; index++) {
      const row = { suite: "ui", operation: item.key, warmup: index < 0, attempt: index + 4 };
      let failure;
      try {
        await item.setup();
        Object.assign(row, await measuredClick(item.click(), item.ready));
      } catch (error) {
        failure = error;
        row.error = error.message;
      }
      await record(row);
      if (failure) {
        console.error(item.key, row.error);
        if (smoke) throw failure;
        await page.goto(frontend + "/projects");
        await page.locator(readyLink(data.active.id)).waitFor();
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
      ({ started } = await measuredClick(button(page, "Отменить расчёт")));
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

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const executablePath = process.env.PERF_CHROME ??
    "C:/Program Files/Google/Chrome/Application/chrome.exe";
  await writeFile(resultPath, "");
  const user = await request("/auth/register", { data: { email, password } });
  token = user.access_token;
  const data = await seed(request);
  const browser = await chromium.launch({ executablePath, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(10000);
    await page.addInitScript(installReadiness);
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
}
