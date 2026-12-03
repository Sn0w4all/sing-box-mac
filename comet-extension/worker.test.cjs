"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const CODE = fs.readFileSync(path.join(__dirname, "worker.js"), "utf8");
const MANIFEST = JSON.parse(fs.readFileSync(path.join(__dirname, "manifest.json"), "utf8"));
const DIRECT = { mode: "direct" };
const PROXY = {
  mode: "fixed_servers",
  rules: { singleProxy: { scheme: "http", host: "127.0.0.1", port: 7890 } },
};
const MANAGED = "controlled_by_this_extension";
const AVAILABLE = "controllable_by_this_extension";

function fixture({ config = { mode: "system" }, control = AVAILABLE, body = { enabled: false } } = {}) {
  const callbacks = {};
  const requests = [];
  const changes = [];
  const alarms = [];
  let response = body;
  let knownAlarm;

  const listener = (name) => ({
    addListener(callback) { callbacks[name] = callback; },
  });
  const chrome = {
    proxy: {
      settings: {
        async get() { return { value: config, levelOfControl: control }; },
        async set(details) {
          changes.push(structuredClone(details));
          config = structuredClone(details.value);
          control = MANAGED;
        },
      },
    },
    alarms: {
      onAlarm: listener("alarm"),
      async get() { return knownAlarm; },
      async create(name, details) {
        knownAlarm = structuredClone(details);
        alarms.push({ name, ...knownAlarm });
      },
    },
    runtime: {
      id: "our-extension",
      onInstalled: listener("install"),
      onStartup: listener("startup"),
      onMessage: listener("message"),
    },
  };

  const browserScope = {
    chrome,
    AbortSignal,
    console,
    async fetch(url, options) {
      requests.push({ url, options });
      if (response instanceof Error) throw response;
      return { ok: true, async json() { return response; } };
    },
  };
  vm.runInNewContext(CODE, browserScope, { filename: "worker.js" });

  function send(type) {
    return new Promise((resolve) => {
      const handled = callbacks.message({ type }, { id: chrome.runtime.id }, resolve);
      assert.equal(handled, true);
    });
  }

  return {
    alarms, callbacks, changes, requests, send,
    updatePanel(next) { response = next; },
  };
}

test("manifest requests access only to the local panel and two needed browser APIs", () => {
  assert.equal(MANIFEST.manifest_version, 3);
  assert.equal(MANIFEST.minimum_chrome_version, "120");
  assert.deepEqual(MANIFEST.permissions, ["alarms", "proxy"]);
  assert.deepEqual(MANIFEST.host_permissions, ["http://127.0.0.1:7892/*"]);
  assert.equal(MANIFEST.content_scripts, undefined);
});

test("first Chromium startup creates the 30-second alarm and defaults direct if offline", async () => {
  const browser = fixture({ body: new Error("offline") });
  browser.callbacks.startup();
  const status = await browser.send("refresh");
  assert.deepEqual(browser.alarms, [{ name: "sync-comet-proxy", periodInMinutes: 0.5 }]);
  assert.deepEqual(browser.changes, [{ value: DIRECT, scope: "regular" }]);
  assert.equal(browser.requests.length, 1);
  assert.equal(status.mode, "direct");
  assert.match(status.message, /Панель недоступна/);
});

test("installation enables a sole fixed HTTP proxy with no fallback", async () => {
  const browser = fixture({ body: { enabled: true } });
  browser.callbacks.install();
  const status = await browser.send("refresh");
  assert.deepEqual(browser.changes, [{ value: PROXY, scope: "regular" }]);
  assert.equal(status.mode, "proxy");
  assert.equal(browser.requests.length, 1);
  const { url, options } = browser.requests[0];
  assert.equal(url, "http://127.0.0.1:7892/api/comet");
  assert.equal(options.method, "GET");
  assert.equal(options.cache, "no-store");
  assert.equal(options.credentials, "omit");
  assert.equal(options.redirect, "error");
});

test("startup confirms an existing proxy without rewriting it", async () => {
  const browser = fixture({ config: PROXY, control: MANAGED, body: { enabled: true } });
  browser.callbacks.startup();
  const status = await browser.send("refresh");
  assert.equal(status.mode, "proxy");
  assert.match(status.message, /Режим сверён/);
  assert.deepEqual(browser.changes, []);
});

test("an unavailable panel does not overwrite another mode owned by the extension", async () => {
  const config = { mode: "fixed_servers", rules: { singleProxy: { host: "localhost", port: 9999 } } };
  const browser = fixture({ config, control: MANAGED, body: new Error("offline") });
  const status = await browser.send("refresh");
  assert.equal(status.mode, "other");
  assert.match(status.message, /Панель недоступна/);
  assert.deepEqual(browser.changes, []);
});

test("alarm refreshes only its own name and applies an explicit false", async () => {
  const browser = fixture({ config: PROXY, control: MANAGED });
  browser.callbacks.alarm({ name: "unrelated" });
  assert.equal(browser.requests.length, 0);
  browser.callbacks.alarm({ name: "sync-comet-proxy" });
  const status = await browser.send("refresh");
  assert.deepEqual(browser.changes, [{ value: DIRECT, scope: "regular" }]);
  assert.equal(status.mode, "direct");
});

test("network and protocol errors preserve the managed proxy across worker startup", async () => {
  const browser = fixture({ config: PROXY, control: MANAGED, body: new Error("offline") });
  assert.equal((await browser.send("refresh")).mode, "proxy");
  browser.updatePanel({ enabled: "false" });
  assert.equal((await browser.send("refresh")).mode, "proxy");
  assert.deepEqual(browser.changes, []);
  assert.equal(browser.requests.length, 2);
});

test("browser policy or another extension is shown as a conflict rather than overwritten", async () => {
  for (const level of ["controlled_by_other_extensions", "not_controllable"]) {
    const browser = fixture({ control: level, body: { enabled: true } });
    const status = await browser.send("refresh");
    assert.equal(status.mode, "other");
    assert.match(status.message, /другое расширение|политиками/);
    assert.deepEqual(browser.changes, []);
    assert.deepEqual(browser.requests, []);
  }
});

test("status reads the existing mode without side effects and ignores other senders", async () => {
  const browser = fixture({ config: PROXY, control: MANAGED });
  assert.equal((await browser.send("status")).mode, "proxy");
  const accepted = browser.callbacks.message({ type: "refresh" }, { id: "other-extension" }, () => {
    assert.fail("unexpected reply");
  });
  assert.equal(accepted, false);
  assert.deepEqual(browser.changes, []);
  assert.deepEqual(browser.requests, []);
});
