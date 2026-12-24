// Общие функции страниц. Текст пользователя попадает в DOM только через textContent.

export const $ = (selector, root = document) => root.querySelector(selector);

export function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

export async function api(path, method = "GET", body) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body && JSON.stringify(body),
    });
  } catch {
    throw new Error("Нет связи с сервером. Попробуйте ещё раз");
  }
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { /* не JSON: ответ с ошибкой сервера */ }
  if (!response.ok) {
    const error = new Error(data?.detail || "Ошибка сервера. Попробуйте ещё раз");
    error.status = response.status;
    throw error;
  }
  return data;
}

// Выполнить действие формы: заблокировать кнопку на время запроса, показать ошибку.
export function onSubmit(form, action) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("button[type=submit]", form);
    const error = $(".error", form);
    error.textContent = "";
    button.disabled = true;
    try {
      await action();
    } catch (problem) {
      error.textContent = problem.message;
    } finally {
      button.disabled = false;
    }
  });
}

// Форма в два шага: данные и телефон, затем код подтверждения.
export function phoneForm(form, onVerified, extra = () => ({})) {
  const codeBlock = $(".code", form);
  const button = $("button[type=submit]", form);
  const { phone, code } = form.elements;
  const firstLabel = button.textContent;
  let sentTo = null;

  const reset = () => {
    sentTo = null;
    codeBlock.hidden = true;
    code.required = false;
    code.value = "";
    button.textContent = firstLabel;
  };
  phone.addEventListener("input", reset);
  $(".resend", form).addEventListener("click", () => { reset(); form.requestSubmit(); });

  onSubmit(form, async () => {
    if (!sentTo) {
      await api("/api/auth/code", "POST", { phone: phone.value });
      sentTo = phone.value;
      codeBlock.hidden = false;
      code.required = true;
      button.textContent = "Подтвердить";
      code.focus();
      return;
    }
    const user = await api("/api/auth/verify", "POST", {
      phone: phone.value, code: code.value, ...extra(),
    });
    await onVerified(user);
  });
  return reset;
}

export const codeFields = `
  <div class="code" hidden>
    <label>Код подтверждения
      <input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="4">
    </label>
    <p>SMS в прототипе не отправляются, код всегда 0000.
      <button type="button" class="link resend">Запросить новый</button></p>
  </div>`;

const ICONS = {
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  person: '<circle cx="12" cy="8" r="4"/><path d="M4 21c.6-4 3.700-6 8-6s7.400 2 8 6"/>',
  people: '<circle cx="9" cy="8" r="3.500"/><path d="M2.500 20c.5-3.500 3-5.500 6.500-5.500s6 2 6.500 5.500M16 4.800a3.500 3.500 0 0 1 0 6.400M18 15c2 .8 3.200 2.500 3.500 5"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.500 2.500 3.800 5.500 3.800 9s-1.300 6.500-3.800 9c-2.500-2.500-3.800-5.500-3.800-9S9.500 5.500 12 3"/>',
  calendar: '<rect x="3.500" y="5" width="17" height="15.500" rx="3"/><path d="M3.500 10h17M8 2.800V6M16 2.800V6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  copy: '<rect x="8.500" y="8.500" width="12" height="12" rx="3"/><path d="M15.500 5.500v-.200a2 2 0 0 0-2-2h-8a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h.200"/>',
  check: '<path d="m5 12.500 4.700 4.700L19.500 7.500"/>',
  left: '<path d="m14.500 5.500-6.500 6.500 6.500 6.500"/>',
  right: '<path d="m9.500 5.500 6.500 6.500-6.500 6.500"/>',
  down: '<path d="m6 9.500 6 6 6-6"/>',
  refresh: '<path d="M20 11.500A8 8 0 0 0 5.700 7L4 9M4 4v5h5M4 12.500A8 8 0 0 0 18.300 17l1.700-2M20 20v-5h-5"/>',
};

export function icon(name) {
  const holder = document.createElement("template");
  holder.innerHTML = `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;
  return holder.content.firstChild;
}

// Иконки в разметке страниц: <i data-icon="clock"></i>
for (const place of document.querySelectorAll("[data-icon]")) place.replaceWith(icon(place.dataset.icon));

export const initials = (first, last) => `${first[0] || ""}${last[0] || ""}`.toUpperCase();

export function seats(count) {
  const form = new Intl.PluralRules("ru").select(count);
  return `${count} ${{ one: "место", few: "места" }[form] || "мест"}`;
}

export async function logout() {
  await api("/api/auth/logout", "POST");
  location.reload();
}

// На открытом адресе код 0000 пускает под любым номером: предупреждаем посетителей.
if (location.hostname !== "localhost" && location.hostname !== "127.0.0.1") {
  document.body.prepend(el("p", { className: "demo",
    textContent: "Демонстрационная версия. Не вводите настоящие имена и телефоны." }));
}

export function header(user) {
  const brand = el("a", { href: "/", className: "brand", ariaLabel: "Онлайн-запись, на главную" },
    el("span", { textContent: "Онлайн-запись" }));
  $("header").replaceChildren(brand);
  if (!user) return;
  brand.classList.toggle("short", user.is_admin); // на телефоне рядом с двумя ссылками тесно
  const link = (href, textContent) => {
    const node = el("a", { href, textContent });
    if (location.pathname === href) node.setAttribute("aria-current", "page");
    return node;
  };
  if (user.is_admin) $("header").append(link("/admin", "Расписание"));
  $("header").append(link("/my", "Мои записи"),
    el("button", { type: "button", textContent: "Выйти", title: user.phone, onclick: logout }));
}

export function formatDate(seconds, timeZone, options) {
  return new Intl.DateTimeFormat("ru-RU", { timeZone, ...options }).format(seconds * 1000);
}

export function formatStart(seconds, timeZone) {
  return formatDate(seconds, timeZone, {
    weekday: "short", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit",
  });
}

export const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
