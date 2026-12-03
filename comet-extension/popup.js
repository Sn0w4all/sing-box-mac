"use strict";

const mode = document.getElementById("mode");
const message = document.getElementById("message");
const refresh = document.getElementById("refresh");
const titles = {
  direct: "Применённый режим — напрямую",
  proxy: "Применённый режим — через sing-box",
  other: "Применённый режим неизвестен",
};

async function update(type) {
  refresh.disabled = true;
  try {
    const status = await chrome.runtime.sendMessage({ type });
    mode.textContent = titles[status.mode] ?? titles.other;
    message.textContent = status.message;
  } catch {
    mode.textContent = titles.other;
    message.textContent = "Не удалось связаться с расширением.";
  } finally {
    refresh.disabled = false;
  }
}

refresh.addEventListener("click", () => { void update("refresh"); });
void update("status");
