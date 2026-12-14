const weekdays = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"];
export const projectPath = (id, suffix) => `/projects/${id}${suffix ? "/" + suffix : ""}`;

function availability() {
  return ["ODD", "EVEN"].flatMap((week) => weekdays.map((weekday) => ({
    week, weekday, start_time: "08:00", end_time: "18:00"
  })));
}

async function createResources(request, project, count, roomCount) {
  const prefix = projectPath(project);
  for (let index = 0; index < roomCount; index++) {
    await request(prefix + "/rooms", { data: {
      name: `Demo room ${index}`, capacity: 50, room_type: "LECTURE",
      availability: availability()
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
      availability: availability()
    } });
    await request(prefix + "/workloads", { data: {
      subject_id: subject.id, group_id: group.id, lesson_type: "LECTURE",
      lesson_format: "ONSITE", occurrences_per_cycle: 2, required_teacher_count: 1
    } });
  }
}

export async function seed(request) {
  const projects = [];
  for (let index = 1; index <= 12; index++) {
    const name = `Demo project ${String(index).padStart(2, "0")}`;
    projects.push(await request("/projects", { data: { name } }));
  }
  const active = projects[0];
  const workerProject = projects[1];
  await createResources(request, active.id, 12, 6);
  await createResources(request, workerProject.id, 1, 1);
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
