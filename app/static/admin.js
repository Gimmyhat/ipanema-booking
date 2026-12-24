import { $, api, browserZone, el, formatStart, header, icon, initials, onSubmit }
  from "/static/common.js";

const DAYS = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"];
const clock = (m) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
const form = $("#schedule");

function timeSelect(value, label) {
  const select = el("select", { ariaLabel: label });
  const options = new Set([value]);
  for (let m = 0; m <= 1440; m += 30) options.add(m);
  for (const m of [...options].sort((a, b) => a - b)) {
    select.append(el("option", { value: m, textContent: clock(m) }));
  }
  select.value = value;
  return select;
}

function dayRow(weekday, intervals) {
  const name = DAYS[weekday];
  const list = el("div", { className: "intervals" });
  const box = el("input", { type: "checkbox", checked: intervals.length > 0 });
  const add = (start, end) => {
    const remove = el("button", { type: "button", className: "square",
      ariaLabel: `${name}: убрать часы`, title: "Убрать часы" }, icon("close"));
    const row = el("div", { className: "interval" },
      timeSelect(start, `${name}: начало`), "–", timeSelect(end, `${name}: конец`), remove);
    remove.onclick = () => {
      row.remove();
      if (!list.children.length) { box.checked = false; update(); }
    };
    list.append(row);
  };
  const more = el("button", { type: "button", className: "square",
    ariaLabel: `${name}: добавить часы`, title: "Добавить часы" }, icon("plus"));
  more.onclick = () => {
    const ends = [...list.querySelectorAll("select:nth-of-type(2)")].map((s) => Number(s.value));
    const start = Math.min(Math.max(...ends) + 60, 1380);
    add(start, Math.min(start + 180, 1440));
  };
  const hours = el("div", { className: "hours" }, list, more);
  const closed = el("div", { className: "closed", textContent: "Выходной" });
  const update = () => {
    if (box.checked && !list.children.length) add(600, 1140);
    hours.hidden = !box.checked;
    closed.hidden = box.checked;
  };
  box.onchange = update;
  intervals.forEach((i) => add(i.start, i.end));
  update();
  const row = el("div", { className: "day" }, el("label", { className: "switch" }, box, name), hours, closed);
  row.read = () => !box.checked ? [] : [...list.children].map((item) => {
    const [start, end] = [...item.querySelectorAll("select")].map((s) => Number(s.value));
    return { weekday, start, end };
  });
  return row;
}

function showCapacity() {
  const group = form.elements.format.value === "group";
  $("#capacity-label").hidden = !group;
  form.elements.capacity.disabled = !group;
}

function fillSchedule(data) {
  // До первого сохранения предлагаем обычную рабочую неделю: достаточно нажать «Сохранить».
  const hours = data.slug ? data.hours
    : [0, 1, 2, 3, 4].map((weekday) => ({ weekday, start: 600, end: 1140 }));
  $("#days").replaceChildren(
    ...DAYS.map((_, d) => dayRow(d, hours.filter((h) => h.weekday === d))));
  form.elements.format.value = data.format;
  if (data.format === "group") form.elements.capacity.value = data.capacity;
  showCapacity();
  const zones = new Set([data.timezone, browserZone, ...Intl.supportedValuesOf("timeZone")]);
  form.elements.timezone.replaceChildren(
    ...[...zones].map((z) => el("option", { value: z, textContent: z })));
  form.elements.timezone.value = data.timezone;
}

function showState(data) {
  $("#title").textContent = data.business_name || "Моё расписание";
  $("#link").hidden = !data.slug;
  if (data.slug) {
    const url = `${location.origin}/c/${data.slug}`;
    Object.assign($("#url"), { href: url, textContent: url.replace(/^https?:\/\//, "") });
  }
  showBookings(data);
  showEvents(data);
}

function showBookings(data) {
  const groups = new Map();
  for (const b of data.bookings) groups.set(b.starts_at, [...(groups.get(b.starts_at) || []), b]);
  $("#bookings").replaceChildren(...[...groups].map(([start, people]) =>
    el("div", { className: "group", style: "color: var(--ink)" },
      el("div", { className: "bar" }, formatStart(start, data.timezone),
        el("span", { textContent: `${people.length} из ${data.capacity}` })),
      ...people.map((p) => el("div", { className: "person" },
        el("span", { className: "avatar", ariaHidden: "true", textContent: initials(p.first_name, p.last_name) }),
        el("div", {}, el("div", { textContent: `${p.first_name} ${p.last_name}` }),
          el("a", { href: `tel:${p.phone}`, textContent: p.phone })))))));
  if (!groups.size) {
    $("#bookings").textContent = data.slug ? "Пока никого. Отправьте клиентам ссылку."
      : "Сохраните расписание, и появится ссылка для клиентов.";
  }
}

function showEvents(data) {
  const names = { "booking.created": "Новая запись", "booking.cancelled": "Отмена записи" };
  const states = { pending: "ожидает отправки", delivered: "доставлено", failed: "не доставлено" };
  $("#events").replaceChildren(...data.events.map((e) => el("details", { className: "item" },
    el("summary", {}, el("span", { className: `dot ${e.status}` }),
      el("div", {}, `${names[e.event]}: ${e.payload.client.first_name} ${e.payload.client.last_name}`,
        el("small", { textContent: `${formatStart(e.created_at, data.timezone)}, ${states[e.status]}`
          + (e.last_result ? ` (${e.last_result})` : "") + (e.attempts > 1 ? `, попыток: ${e.attempts}` : "") })),
      icon("down")),
    el("p", { className: "soft", textContent: e.received_by_mock
      ? "Встроенная имитация внешней системы получила:" : "Данные события:" }),
    el("pre", { textContent: JSON.stringify(e.payload, null, 2) }))));
  if (!data.events.length) {
    $("#events").replaceChildren(el("p", { className: "soft", textContent: "Событий пока нет." }));
  }
}

const refresh = async () => showState(await api("/api/admin"));

form.addEventListener("change", () => { showCapacity(); $("#saved").textContent = ""; });
onSubmit(form, async () => {
  $("#saved").textContent = "";
  const result = await api("/api/admin/schedule", "PUT", {
    format: form.elements.format.value,
    capacity: Number(form.elements.capacity.value) || 1,
    timezone: form.elements.timezone.value,
    hours: [...$("#days").children].flatMap((row) => row.read()),
  }).catch((error) => {
    if (error.status !== 401) throw error;
    throw new Error("Вход истёк. Войдите на главной странице в новой вкладке, "
      + "вернитесь сюда и нажмите «Сохранить» ещё раз");
  });
  await refresh();
  const outside = result.bookings_outside_schedule;
  $("#saved").textContent = "Сохранено. Ссылку для клиентов можно отправлять."
    + (outside ? ` Прежних записей вне нового расписания: ${outside}. Они остались в силе.` : "");
});
$("#refresh").onclick = () => refresh().catch((e) => { $("#fatal").textContent = e.message; });
$("#copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("#url").href);
    $("#copy span").textContent = "Готово";
    setTimeout(() => { $("#copy span").textContent = "Скопировать"; }, 2000);
  } catch {
    getSelection().selectAllChildren($("#url")); // буфер недоступен без https: выделяем ссылку
  }
};

try {
  header(await api("/api/me"));
  const data = await api("/api/admin");
  fillSchedule(data);
  showState(data);
  $("#content").hidden = false;
  $("#existing").hidden = location.hash !== "#existing";
} catch (error) {
  if (error.status === 401) location.href = "/";
  $("#fatal").textContent = error.message;
}
