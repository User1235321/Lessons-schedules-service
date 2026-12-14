import { paths, projectSections } from "../../frontend/src/app/paths.js";

export const readyLink = (id) => `a[href="${paths.project(id)}"]`;
const scheduleLink = (project, schedule) => `a[href="${paths.schedule(project, schedule)}"]`;
const heading = (text) => ({ selector: "main h2", text });
const action = (text) => ({ selector: "main button", text });

function resource(title, addLabel, sample, count) {
  const table = `main table[aria-label="${title}"]`;
  return [
    heading(title),
    { selector: `${table} tbody tr`, count },
    { selector: `${table} tbody td`, text: sample },
    action(addLabel)
  ];
}

export function sectionReadiness(project, schedules) {
  const checks = {
    subjects: resource("Дисциплины", "Добавить дисциплину", "Demo subject 0", 12),
    teachers: resource("Преподаватели", "Добавить преподавателя", "Demo teacher 0", 12),
    rooms: resource("Аудитории", "Добавить аудиторию", "Demo room 0", 6),
    groups: resource("Группы и подгруппы", "Добавить группу", "Demo group 0", 12),
    streams: [heading("Потоки"), { selector: "main p", text: "Потоков пока нет. Добавьте первый." },
      action("Добавить поток")],
    workloads: resource("Учебная нагрузка", "Добавить нагрузку", "Demo subject 0", 12),
    constraints: [heading("Ограничения"),
      { selector: "main p", text: "Ограничений пока нет. Добавьте первое ограничение." },
      action("Добавить ограничение")],
    optimization: [heading("Оптимизация"),
      { selector: 'main input[type="checkbox"]', count: 5 },
      { selector: "main label", text: "Минимизировать окна студентов" },
      { selector: "main label", text: "Минимизировать ранние и поздние занятия" }],
    generation: [heading("Построение расписания"),
      { selector: 'main input[type="radio"][value="SINGLE"]:checked' },
      { selector: 'main input[type="radio"][value="TOP_N"]' }, action("Запустить расчёт")],
    schedules: [heading("Расписания"), ...schedules.map((id) => ({ selector: scheduleLink(project, id) }))],
    files: [heading("Импорт и экспорт"), { selector: "main h3", text: "Импорт данных" },
      { selector: 'main [role="tab"][aria-selected="true"]', text: "Импорт" },
      { selector: 'main [role="combobox"]', text: "Расписание" },
      { selector: 'main input[type="file"][aria-label="Файл расписания"]' }],
    settings: [heading("Настройки проекта"),
      { selector: 'main fieldset input[type="checkbox"]', count: 14 },
      { selector: 'main fieldset input[type="checkbox"]:checked', count: 12 },
      { selector: 'main input[type="radio"][value="HOUR_START"]:checked' },
      { selector: 'main input[type="radio"][value="UNIFORM"]:checked' },
      { selector: 'main input[type="number"][value="100"]' }, action("Сохранить настройки")]
  };
  return projectSections.map(({ path, label }) => {
    const pathname = paths.projectSection(project, path);
    if (!checks[path]) throw new Error(`Missing readiness for section ${path}`);
    return { path, label, ready: { pathname, requirements: [
      { selector: `nav[aria-label="Разделы проекта"] [role="tab"][href="${pathname}"][aria-selected="true"]` },
      ...checks[path]
    ] } };
  });
}

export function installReadiness() {
  const visible = (element) => element.getClientRects().length > 0 &&
    getComputedStyle(element).visibility === "visible";
  window.demoReady = ({ pathname, requirements }) => {
    if (location.pathname !== pathname || [...document.querySelectorAll('[role="progressbar"], main [role="alert"]')]
      .some(visible)) return false;
    return requirements.every(({ selector, text, count = 1 }) =>
      [...document.querySelectorAll(selector)].filter((element) =>
        visible(element) && !element.matches("[disabled], [aria-disabled='true']") &&
        (!text || element.textContent.trim().includes(text))
      ).length >= count);
  };
}

export async function measuredClick(locator, ready = null) {
  await locator.evaluate((element, target) => {
    window.demoMeasurement = null;
    element.addEventListener("click", (event) => {
      const click = performance.now();
      const started = performance.timeOrigin + click;
      if (!event.isTrusted) return;
      if (!target) {
        window.demoMeasurement = { started };
        return;
      }
      function frame() {
        if (performance.now() - click >= 10000) return;
        if (window.demoReady(target)) {
          requestAnimationFrame(() => {
            if (window.demoReady(target)) window.demoMeasurement = {
              started, elapsed: performance.now() - click
            };
            else requestAnimationFrame(frame);
          });
        } else requestAnimationFrame(frame);
      }
      requestAnimationFrame(frame);
    }, { capture: true, once: true });
  }, ready);
  await locator.click();
  const page = locator.page();
  await page.waitForFunction(() => window.demoMeasurement != null, {}, { timeout: 10000 });
  return page.evaluate(() => window.demoMeasurement);
}

export function uiOperations(page, { active, schedules }) {
  const sections = sectionReadiness(active.id, schedules);
  const sectionTab = (section) => page.locator(
    `nav[aria-label="Разделы проекта"] [role="tab"][href="${section.ready.pathname}"]`
  );
  const openSection = async (path) => {
    const section = sections.find((item) => item.path === path);
    const destination = sectionTab(section);
    if (!(await destination.count())) await page.locator(readyLink(active.id)).click();
    await destination.waitFor();
    if (new URL(page.url()).pathname !== section.ready.pathname) await destination.click();
    await page.waitForFunction((ready) => window.demoReady(ready), section.ready);
  };
  return [{
    key: "projects",
    setup: () => openSection("settings"),
    click: () => page.getByRole("link", { name: "Мои проекты", exact: true }).first(),
    ready: { pathname: paths.projects, requirements: [
      { selector: 'ul[aria-label="Проекты"] a', count: 12 },
      { selector: readyLink(active.id), text: active.name }
    ] }
  }, ...sections.map((section) => ({
    key: `section:${section.label}`,
    setup: () => openSection(section.path === "settings" ? "subjects" : "settings"),
    click: () => sectionTab(section),
    ready: section.ready
  })), {
    key: "saved_schedule",
    setup: () => openSection("schedules"),
    click: () => page.locator(scheduleLink(active.id, schedules[0])),
    ready: { pathname: paths.schedule(active.id, schedules[0]), requirements: [
      { selector: 'table[aria-label="Занятия выбранной недели"] tbody tr', count: 60 },
      { selector: 'table[aria-label="Занятия выбранной недели"] td', text: "Demo lesson 000" },
      action("Чётная неделя")
    ] }
  }];
}
