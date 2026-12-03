"use strict";

const MODE_URL = "http://127.0.0.1:7892/api/comet";
const ALARM = "sync-comet-proxy";
const DIRECT = { mode: "direct" };
const SINGLE_PROXY = { scheme: "http", host: "127.0.0.1", port: 7890 };
const PROXY = { mode: "fixed_servers", rules: { singleProxy: SINGLE_PROXY } };
const MANAGED = "controlled_by_this_extension";
const AVAILABLE = "controllable_by_this_extension";

let inFlight = null;
let panelMessage = "Режим панели ещё не проверен.";

function readSettings() {
  return chrome.proxy.settings.get({ incognito: false });
}

function managedMode(value) {
  if (value?.mode === "direct") return "direct";
  const rules = value?.rules;
  const proxy = rules?.singleProxy;
  if (value?.mode === "fixed_servers" &&
      proxy?.host === SINGLE_PROXY.host && proxy?.port === SINGLE_PROXY.port &&
      (proxy?.scheme ?? "http") === SINGLE_PROXY.scheme &&
      Object.keys(rules).every((key) => key === "singleProxy" ||
        (key === "bypassList" && Array.isArray(rules[key]) && rules[key].length === 0))) {
    return "proxy";
  }
  return "other";
}

function controlConflict(settings) {
  if (settings.levelOfControl === "controlled_by_other_extensions") {
    return "Настройки прокси контролирует другое расширение.";
  }
  return "Настройки прокси ограничены браузером или его политиками.";
}

async function actualStatus() {
  const settings = await readSettings();
  const control = settings.levelOfControl;
  return {
    mode: control === MANAGED ? managedMode(settings.value) : "other",
    message: control === MANAGED || control === AVAILABLE ? panelMessage : controlConflict(settings),
  };
}

async function setMode(mode) {
  await chrome.proxy.settings.set({
    value: mode === "proxy" ? PROXY : DIRECT,
    scope: "regular",
  });
  const settings = await readSettings();
  if (settings.levelOfControl !== MANAGED || managedMode(settings.value) !== mode) {
    throw new Error("Comet did not accept the requested proxy mode");
  }
  return settings;
}

async function requestedMode() {
  const response = await fetch(MODE_URL, {
    method: "GET",
    cache: "no-store",
    credentials: "omit",
    redirect: "error",
    signal: AbortSignal.timeout(3500),
  });
  if (!response.ok) throw new Error("Invalid response status");
  const body = await response.json();
  if (typeof body?.enabled !== "boolean") throw new Error("Invalid response body");
  return body.enabled ? "proxy" : "direct";
}

async function synchronize() {
  const settings = await readSettings();
  if (![MANAGED, AVAILABLE].includes(settings.levelOfControl)) {
    return actualStatus();
  }

  // Chromium bypasses the proxy for loopback. Read the saved mode before
  // writing anything so a requested proxy goes straight to fixed_servers.
  let desired;
  try {
    desired = await requestedMode();
  } catch {
    if (settings.levelOfControl === AVAILABLE) {
      await setMode("direct");
      panelMessage = "Панель недоступна. Применён начальный прямой режим.";
    } else {
      panelMessage = "Панель недоступна. Сохранён последний режим Comet.";
    }
    return actualStatus();
  }

  if (settings.levelOfControl !== MANAGED || managedMode(settings.value) !== desired) {
    await setMode(desired);
  }
  panelMessage = "Режим сверён с локальной панелью.";
  return actualStatus();
}

function syncOnce() {
  if (inFlight === null) {
    inFlight = synchronize().catch(async (error) => {
      console.warn("Comet sing-box: could not update browser proxy settings", error);
      panelMessage = "Comet не подтвердил смену прокси. Проверь настройки браузера.";
      return actualStatus();
    }).finally(() => { inFlight = null; });
  }
  return inFlight;
}

async function ensureAlarm() {
  const current = await chrome.alarms.get(ALARM);
  if (!current || current.periodInMinutes !== 0.5) {
    await chrome.alarms.create(ALARM, { periodInMinutes: 0.5 });
  }
}

function reportError(error) {
  console.warn("Comet sing-box:", error);
}

function refresh() {
  void syncOnce().catch(reportError);
}

chrome.runtime.onInstalled.addListener(refresh);
chrome.runtime.onStartup.addListener(refresh);
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) refresh();
});
chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.id !== chrome.runtime.id || !["status", "refresh"].includes(message?.type)) {
    return false;
  }
  const request = message.type === "refresh" ? syncOnce() : actualStatus();
  void request.then(respond, () => respond({
    mode: "other", message: "Не удалось прочитать настройки прокси Comet.",
  }));
  return true;
});

void ensureAlarm().catch(reportError);
