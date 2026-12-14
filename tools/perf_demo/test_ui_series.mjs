import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { readFile, rm } from "node:fs/promises";
import { join } from "node:path";

import { paths } from "../../frontend/src/app/paths.js";
import { readyLink } from "./ui.mjs";

const active = { id: randomUUID(), name: "Demo project" };
const data = { active, schedules: Array.from({ length: 4 }, () => randomUUID()) };
const frontend = "http://127.0.0.1:55173";
const project = paths.project(active.id);
const smoke = process.argv.includes("--smoke");
const failure = new Error("Forced measurement failure");
const name = `ui-series-test-${randomUUID()}.jsonl`;
process.env.PERF_RESULTS_NAME = name;
const resultPath = join(process.env.PERF_DEMO_DIR, name);
const { uiSeries } = await import("./measure.mjs");

let pathname = paths.projectSection(active.id, "settings");
let measurements = 0;
let recoveries = 0;
let recoveryWaits = 0;

function locator(destination, selector) {
  return {
    count: async () => Number(pathname.startsWith(`${project}/`)),
    waitFor: async () => {
      if (selector === readyLink(active.id)) {
        assert.equal(pathname, paths.projects);
        recoveryWaits++;
      } else {
        assert(pathname.startsWith(`${project}/`));
      }
    },
    click: async () => {
      pathname = destination === project ? paths.projectSection(active.id, "teachers") : destination;
    },
    evaluate: async () => {
      if (++measurements === 4) throw failure;
    },
    page: () => page,
    first: () => locator(destination, selector)
  };
}

const page = {
  url: () => frontend + pathname,
  goto: async (url) => {
    assert.equal(url, frontend + paths.projects);
    recoveries++;
    pathname = paths.projects;
  },
  locator: (selector) => {
    const destination = selector.match(/href="([^"]+)"/)?.[1];
    assert(destination, `Unexpected selector ${selector}`);
    return locator(destination, selector);
  },
  getByRole: (role, options) => {
    assert.equal(role, "link");
    assert.equal(options.name, "Мои проекты");
    return locator(paths.projects);
  },
  waitForFunction: async (_, ready) => {
    if (ready?.pathname) assert.equal(pathname, ready.pathname);
  },
  evaluate: async () => ({ started: 1000, elapsed: 20 })
};

try {
  if (smoke) await assert.rejects(uiSeries(page, data), (error) => error === failure);
  else await uiSeries(page, data);
  const rows = (await readFile(resultPath, "utf8")).trim().split("\n").map(JSON.parse);
  assert.deepEqual(rows[3], {
    suite: "ui", operation: "projects", warmup: false, attempt: 4, error: failure.message
  });
  assert.equal(rows.filter((row) => row.error).length, 1);
  if (smoke) {
    assert.equal(rows.length, 4);
    assert.equal(recoveries, 0);
    assert.equal(recoveryWaits, 0);
  } else {
    assert.equal(rows.length, 14 * 28);
    assert.equal(rows.filter((row) => !row.warmup).length, 14 * 25);
    assert.equal(recoveries, 1);
    assert.equal(recoveryWaits, 1);
    assert.deepEqual(rows[4], {
      suite: "ui", operation: "projects", warmup: false, attempt: 5, started: 1000, elapsed: 20
    });
    assert.equal(rows.at(-1).operation, "saved_schedule");
  }
  console.log(`${smoke ? "Smoke" : "Normal"}: ${rows.length} recorded rows, original error preserved`);
} finally {
  await rm(resultPath, { force: true });
}
