const $ = (id) => document.getElementById(id);

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (res.status === 401) {
    location.reload();
    throw new Error("unauthorized");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || "Ошибка " + res.status);
  return data;
}

function show(id, visible) {
  $(id).classList.toggle("hidden", !visible);
}

function urlBase64ToUint8Array(value) {
  const padding = "=".repeat((4 - (value.length % 4)) % 4);
  const raw = atob((value + padding).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

let status = null;

async function refresh() {
  status = await api("/api/status");
  const ready = status.telegram === "ready";
  show("tg-login", !ready);
  show("tg-ready", ready);
  show("messages-card", ready);
  if (ready) {
    $("me").textContent = "Аккаунт: " + status.me;
    loadMessages();
  } else {
    show("phone-form", status.telegram === "need_login");
    show("code-form", status.telegram === "code_sent");
    if (status.telegram === "connecting") {
      $("tg-error").textContent = "Сервер подключается к Telegram…";
      setTimeout(refresh, 3000);
    } else if ($("tg-error").textContent.startsWith("Сервер подключается")) {
      $("tg-error").textContent = "";
    }
  }
  updatePushStatus();
}

function isStandalone() {
  return window.navigator.standalone === true || window.matchMedia("(display-mode: standalone)").matches;
}

async function updatePushStatus() {
  const text = $("push-status");
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    text.textContent = isStandalone()
      ? "Этот браузер не поддерживает уведомления."
      : "Добавь сайт на экран «Домой» (Поделиться → На экран «Домой») и открой его оттуда — в Safari уведомления не работают.";
    show("enable-push", false);
    show("test-push", false);
    return;
  }
  const reg = await navigator.serviceWorker.getRegistration();
  const sub = reg ? await reg.pushManager.getSubscription() : null;
  if (sub && Notification.permission === "granted") {
    text.textContent = "Включены на этом устройстве. Всего устройств: " + status.subscriptions + ".";
    $("enable-push").textContent = "Переподключить уведомления";
  } else if (Notification.permission === "denied") {
    text.textContent = "Уведомления запрещены. Разреши их в Настройки → Уведомления → TG Push.";
  } else {
    text.textContent = "Выключены на этом устройстве.";
  }
}

async function enablePush() {
  $("push-error").textContent = "";
  try {
    const permission = await Notification.requestPermission();
    if (permission !== "granted") throw new Error("Разрешение не выдано");
    const reg = await navigator.serviceWorker.register("/sw.js");
    await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) {
      sub = await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(status.vapidPublicKey),
      });
    }
    await api("/api/push/subscribe", { subscription: sub.toJSON() });
    await refresh();
  } catch (e) {
    $("push-error").textContent = e.message;
  }
}

async function loadMessages() {
  const { messages } = await api("/api/messages");
  const box = $("messages");
  box.replaceChildren();
  if (!messages.length) {
    box.innerHTML = '<p class="muted">Пока пусто. Здесь будут сообщения, пришедшие после запуска сервера.</p>';
    return;
  }
  for (const m of messages) {
    const row = document.createElement("div");
    row.className = "message";
    const time = document.createElement("span");
    time.className = "time";
    time.textContent = new Date(m.date * 1000).toLocaleString("ru-RU", { hour: "2-digit", minute: "2-digit", day: "2-digit", month: "2-digit" });
    const name = document.createElement("div");
    name.className = "name";
    name.textContent = m.name;
    const text = document.createElement("div");
    text.className = "text";
    text.textContent = m.text;
    row.append(time, name, text);
    box.append(row);
  }
}

function formHandler(formId, action) {
  $(formId).addEventListener("submit", async (e) => {
    e.preventDefault();
    $("tg-error").textContent = "";
    const button = $(formId).querySelector("button");
    button.disabled = true;
    try {
      await action();
    } catch (err) {
      $("tg-error").textContent = err.message;
    } finally {
      button.disabled = false;
    }
  });
}

formHandler("phone-form", async () => {
  await api("/api/tg/phone", { phone: $("phone").value });
  show("phone-form", false);
  show("code-form", true);
});

formHandler("code-form", async () => {
  const { state } = await api("/api/tg/code", { code: $("code").value });
  if (state === "need_password") {
    show("code-form", false);
    show("password-form", true);
  } else {
    await refresh();
  }
});

formHandler("password-form", async () => {
  await api("/api/tg/password", { password: $("tg-password").value });
  show("password-form", false);
  await refresh();
});

$("logout").addEventListener("click", async () => {
  if (!confirm("Отключить Telegram-аккаунт от сервера?")) return;
  await api("/api/tg/logout", {});
  await refresh();
});

$("enable-push").addEventListener("click", enablePush);
$("test-push").addEventListener("click", async () => {
  $("push-error").textContent = "";
  try {
    await api("/api/push/test", {});
  } catch (e) {
    $("push-error").textContent = e.message;
  }
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && status && status.telegram === "ready") loadMessages();
});

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
refresh();
