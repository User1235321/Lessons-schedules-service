import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import process from "node:process";
import { URL } from "node:url";
import { setTimeout as sleep } from "node:timers/promises";
import { chromium } from "playwright";

const origin = "http://127.0.0.1:4173";
const baseline = process.argv.includes("--baseline");
const scenarios = [
  { name: "variable", delays: [40, 600, 40, 600, 40, 600] },
  { name: "sustained-slow", delays: [1000, 1000, 1000, 1000, 1000, 1000] },
  { name: "wide-variation", delays: [40, 1100, 40, 1100, 40, 1100] },
  { name: "failed-cancel", delays: [250, 250, 250, 250, 250, 250, 250, 250], cancelFailure: true }
];
const project = {
  id: "42",
  name: "Проверка прогресса",
  created_at: "2026-09-01T10:00:00Z",
  updated_at: "2026-09-01T10:00:00Z",
  odd_week_days: ["MONDAY"],
  even_week_days: ["MONDAY"],
  time_mode: "HOUR_START",
  time_step_minutes: null,
  duration_mode: "UNIFORM",
  duration_minutes: 100
};

function installMeasurements() {
  const { performance, document, MutationObserver } = globalThis;
  const measurements = { polls: [], dom: [] };
  globalThis.generationMeasurements = measurements;
  const schedule = globalThis.setTimeout.bind(globalThis);
  let currentTimer = null;

  globalThis.setTimeout = (callback, delay, ...args) => {
    if (typeof callback !== "function" || !new Error().stack?.includes("useGenerationJob.js")) {
      return schedule(callback, delay, ...args);
    }

    const scheduledAt = performance.now();
    return schedule((...callbackArgs) => {
      const previous = currentTimer;
      currentTimer = { scheduledAt, delay, firedAt: performance.now() };
      try {
        callback(...callbackArgs);
      } finally {
        currentTimer = previous;
      }
    }, delay, ...args);
  };

  const fetch = globalThis.fetch.bind(globalThis);
  globalThis.fetch = async (url, options) => {
    if (url !== "/api/generation-jobs/job-1" || (options?.method ?? "GET") !== "GET") {
      return fetch(url, options);
    }

    const poll = { startedAt: performance.now(), timer: currentTimer };
    measurements.polls.push(poll);
    const response = await fetch(url, options);
    const readText = response.text.bind(response);
    response.text = async () => {
      const text = await readText();
      poll.bodyAt = performance.now();
      return text;
    };
    return response;
  };

  let lastValue;
  new MutationObserver(() => {
    const progress = document.querySelector('[role="progressbar"][aria-label="Прогресс расчёта"]');
    if (!progress) return;
    const value = progress.getAttribute("aria-valuenow");
    if (value !== lastValue) {
      lastValue = value;
      measurements.dom.push({ value, at: performance.now() });
    }
  }).observe(document, { subtree: true, childList: true, attributes: true });
}

async function waitForServer() {
  for (let attempt = 0; attempt < 100; attempt += 1) {
    try {
      if ((await globalThis.fetch(origin)).ok) return;
    } catch {
      await sleep(100);
    }
  }
  throw new Error("Vite did not start");
}

async function verifyProgress(page, { name, delays, cancelFailure }) {
  let polls = 0;
  let cancelCalls = 0;
  await page.addInitScript(installMeasurements);
  await page.route((url) => url.pathname.startsWith("/api/"), async (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json, status = 200) => route.fulfill({ json, status });
    if (path === "/api/auth/refresh") return reply({ access_token: "test-token" });
    if (path === "/api/auth/me") return reply({ id: "u-1", email: "user@example.com" });
    if (path === "/api/projects") return reply([project]);
    if (path === "/api/projects/42") return reply(project);
    if (path === "/api/projects/42/generation-jobs") {
      return reply({ job_id: "job-1", status: "QUEUED" }, 202);
    }
    if (path === "/api/generation-jobs/job-1/cancel") {
      cancelCalls += 1;
      await sleep(1000);
      return reply({ code: "CANCEL_FAILED", message: "Отмена не выполнена", details: {} }, 500);
    }
    if (path === "/api/generation-jobs/job-1") {
      const index = polls++;
      const running = index < delays.length;
      await sleep(running ? delays[index] : 40);
      return reply({
        id: "job-1",
        project_id: "42",
        job_type: "GENERATE",
        status: running ? "RUNNING" : "COMPLETED",
        progress: running ? (index + 1) * 10 : 100,
        error_message: null
      });
    }
    if (path === "/api/generation-jobs/job-1/schedules") return reply([]);
    return reply([]);
  });

  await page.goto(origin + "/projects/42/generation");
  await page.getByRole("button", { name: "Запустить расчёт" }).click();
  if (cancelFailure) {
    await page.waitForFunction(() => globalThis.generationMeasurements.polls.length >= 2);
    await page.getByRole("button", { name: "Отменить расчёт" }).click();
    await page.getByText("Отмена не выполнена", { exact: true }).waitFor();
    assert.equal(cancelCalls, 1);
  }
  await page.getByText("Расчёт завершён.", { exact: true }).waitFor({ timeout: 30000 });
  const countAtCompletion = polls;
  await page.waitForTimeout(2200);
  assert.equal(polls, countAtCompletion, "Polling must stop after completion");
  assert.equal(polls, delays.length + 1);

  const { polls: requests, dom } = await page.evaluate(() => globalThis.generationMeasurements);
  assert.equal(dom.length, delays.length + 1, "Each distinct progress value must appear in the DOM");
  assert.equal(dom[0].value, null);
  const samples = dom.slice(1).map((entry, index) => {
    const request = requests[index];
    assert.ok(request.timer, "Poll timer measurement is missing");
    assert.ok(request.bodyAt, "HTTP body measurement is missing");
    return {
      progress: entry.value,
      timerDelayMs: Math.round(request.timer.firedAt - request.timer.scheduledAt),
      timerOvershootMs: Math.round(request.timer.firedAt - request.timer.scheduledAt - request.timer.delay),
      httpMs: Math.round(request.bodyAt - request.startedAt),
      domMs: Math.round(entry.at - request.bodyAt),
      updateIntervalMs: Math.round(entry.at - dom[index].at)
    };
  });

  const maxInterval = Math.max(...dom.slice(1).map((entry, index) => entry.at - dom[index].at));
  globalThis.console.log(JSON.stringify({ baseline, scenario: name, samples, maxIntervalMs: maxInterval }, null, 2));
  if (!baseline) assert.ok(maxInterval <= 2000, `Maximum DOM update interval: ${maxInterval} ms`);
}

const server = spawn(process.execPath, ["node_modules/vite/bin/vite.js", "--host", "127.0.0.1", "--port", "4173", "--strictPort"], { stdio: "inherit" });
let browser;

try {
  await waitForServer();
  browser = await chromium.launch({ channel: "chrome", headless: true });
  for (const scenario of baseline ? scenarios.slice(0, 1) : scenarios) {
    const page = await browser.newPage();
    page.on("pageerror", (error) => globalThis.console.error(error));
    try {
      await verifyProgress(page, scenario);
    } catch (error) {
      globalThis.console.error("Scenario:", scenario.name);
      globalThis.console.error("Page URL:", page.url());
      globalThis.console.error("Page text:", await page.locator("body").innerText());
      throw error;
    } finally {
      await page.close();
    }
  }
} finally {
  if (browser) await browser.close();
  server.kill();
}
