import { $, api, browserZone, codeFields, el, formatDate, formatStart, header, logout, onSubmit, seats }
  from "/static/common.js";

const slug = location.pathname.split("/").pop();
const form = $("#booking form");
$(".code-place", form).outerHTML = codeFields;
const { first_name, last_name, phone, code } = form.elements;
const submit = $("button[type=submit]", form);

let calendar;
let user;
let date = null;
let month = null; // "2026-12"
let slot = null;
let codeSent = false;

// Дата календаря «2026-12-25» как текст; UTC, чтобы пояс браузера не сдвинул день.
const dateText = (day, options) => formatDate(Date.parse(day) / 1000, "UTC", options);
const capitalize = (text) => text[0].toUpperCase() + text.slice(1);

function render() {
  const { slots, format } = calendar;
  const open = new Map(); // день → есть ли свободное время
  for (const s of slots) open.set(s.date, open.get(s.date) || s.free > 0);
  if (!open.has(date)) {
    date = (slots.find((s) => s.free) || slots[0])?.date;
    month = date?.slice(0, 7);
  }
  if (!date) {
    $("#choose").textContent = "В ближайшие 30 дней свободного времени нет.";
    return;
  }
  const months = [...new Set([...open.keys()].map((day) => day.slice(0, 7)))];
  const at = months.indexOf(month);
  $("#month").textContent = capitalize(dateText(`${month}-01`, { month: "long", year: "numeric" }).replace(" г.", ""));
  $("#previous").disabled = at <= 0;
  $("#next").disabled = at >= months.length - 1;
  $("#previous").onclick = () => { month = months[at - 1]; render(); };
  $("#next").onclick = () => { month = months[at + 1]; render(); };

  const [year, number] = month.split("-").map(Number);
  const cells = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"].map((name) =>
    el("span", { className: "weekday", textContent: name }));
  const shift = (new Date(Date.UTC(year, number - 1, 1)).getUTCDay() + 6) % 7;
  for (let i = 0; i < shift; i++) cells.push(el("span"));
  for (let n = 1; n <= new Date(Date.UTC(year, number, 0)).getUTCDate(); n++) {
    const day = `${month}-${String(n).padStart(2, "0")}`;
    if (!open.has(day)) {
      cells.push(el("span", { className: "off", textContent: n }));
      continue;
    }
    cells.push(el("button", { type: "button", textContent: n, className: open.get(day) ? "" : "busy",
      ariaPressed: String(day === date),
      ariaLabel: dateText(day, { weekday: "long", day: "numeric", month: "long" })
        + (open.get(day) ? "" : ", мест нет"),
      onclick: () => { date = day; render(); } }));
  }
  $("#dates").replaceChildren(...cells);

  $("#day").textContent = capitalize(dateText(date, { weekday: "long", day: "numeric" }));
  $("#times").replaceChildren(...slots.filter((s) => s.date === date).map((s) =>
    el("button", { type: "button", className: "slot", disabled: !s.free, onclick: () => choose(s) },
      s.time, el("small", { textContent: !s.free ? "Мест нет" : format === "group" ? seats(s.free) : "" }))));
}

// Три шага на одном месте: выбор времени, форма, подтверждение.
function show(step) {
  for (const id of ["choose", "booking", "done"]) $(`#${id}`).hidden = id !== step;
  $("#when").hidden = step === "choose";
}

function choose(next) {
  slot = next;
  $(".error", form).textContent = "";
  $("#chosen").textContent = "Кто придёт";
  $("#when span").textContent = formatStart(slot.starts_at, calendar.timezone);
  show("booking");
  (user ? submit : first_name).focus({ preventScroll: true });
  $("#page").scrollIntoView({ block: "nearest" });
}

function askCode(sent) {
  codeSent = sent;
  $(".code", form).hidden = !sent;
  code.required = sent;
  code.value = "";
  submit.textContent = sent ? "Подтвердить и записаться" : "Записаться";
  if (sent) code.focus();
}

function showUser() {
  header(user);
  $("#known").hidden = !user;
  phone.readOnly = Boolean(user);
  if (user) {
    phone.value = user.phone;
    first_name.value ||= user.first_name;
    last_name.value ||= user.last_name;
  }
}

async function load() {
  calendar = await api(`/api/calendars/${encodeURIComponent(slug)}`);
  const title = calendar.business_name || calendar.admin_name;
  $("#title").textContent = title;
  $("#cover").textContent = title[0].toUpperCase();
  $("#admin").textContent = calendar.business_name ? calendar.admin_name : "";
  document.title = `Запись: ${title}`;
  $("#format").textContent = calendar.format === "group"
    ? `Группа, ${seats(calendar.capacity)}` : "Индивидуальная запись";
  $("#zone").textContent = calendar.timezone === browserZone
    ? "Ваше местное время" : `Время по поясу ${calendar.timezone}`;
  render();
}

onSubmit(form, async () => {
  const names = { first_name: first_name.value, last_name: last_name.value };
  if (!user) {
    if (!codeSent) {
      await api("/api/auth/code", "POST", { phone: phone.value });
      askCode(true);
      return;
    }
    user = await api("/api/auth/verify", "POST", { phone: phone.value, code: code.value, ...names });
    askCode(false);
    showUser();
  }
  try {
    await api(`/api/calendars/${slug}/bookings`, "POST", { starts_at: slot.starts_at, ...names });
  } catch (error) {
    if (error.status === 401) { user = null; showUser(); }
    await load(); // место могли занять: показываем свежее расписание
    throw error;
  }
  $("#done-text").textContent = `${$("#title").textContent}, ${formatStart(slot.starts_at, calendar.timezone)}`;
  show("done");
  await load();
});

phone.addEventListener("input", () => { if (codeSent) askCode(false); });
$(".resend", form).onclick = () => { askCode(false); form.requestSubmit(); };
$("#other").onclick = logout;
$("#again").onclick = $("#back").onclick = () => { askCode(false); show("choose"); };

try {
  user = await api("/api/me");
  await load();
  showUser();
  $("#page").hidden = false;
} catch (error) {
  $("#fatal").textContent = error.message;
}
