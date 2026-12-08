// Built-in browser on a Windows WebView2 shell. Composition stays in the page
// textarea: the Win32 editor is not activated, English keys still reach the
// guest, and a Chinese phrase is inserted once.
import assert from "node:assert/strict";
import { createWorkbench } from "./workbench-fixture.mjs";
import { startDisplay } from "./rfb-wire-fixture.mjs";

const display = await startDisplay(process.env.CAGE_UI_URL || "http://127.0.0.1:5198");
const host = { activations: 0, inputPolls: 0 };
const { browser, page, errors, state } = await createWorkbench({
  mockWebSockets: false,
  url: display.url,
  clientContext: { mode: "local", connection_id: "local", client_platform: "windows", server_platform: "linux", connection: { state: "disconnected" } },
  nativeRequest: request => {
    if (request.action === "remoteInput" && request.operation === "activate") host.activations++;
    return true;
  },
  async beforeNavigate(page, state) {
    state.status.ready = state.status.vm_running = true;
    state.status.keyboard = state.settings.keyboard = "native";
    state.active = "first";
    state.tabs = [{ id: "first", kind: "web", title: "First site", url: "https://example.test/first" }];
    await page.addInitScript(() => {
      localStorage.setItem("cage.audio", JSON.stringify({ muted: true, volume: 1 }));
      Object.defineProperty(navigator, "platform", { value: "Win32" });
      window.chrome ??= {};
      window.chrome.webview = {};
      window.cageNativeIMEAvailable = true;
      window.EventSource = class extends EventTarget {
        constructor() { super(); queueMicrotask(() => this.onopen?.()); }
        close() {}
      };
    });
    await page.route("**/api/input", route => {
      host.inputPolls++;
      return route.fulfill({ json: { available: true, rect: [16, 20, 1, 24], width: 640, height: 480 } });
    });
  },
});
page.setDefaultTimeout(10000);
const until = async (predicate, message) => {
  for (let attempt = 0; attempt < 200; attempt++) {
    if (predicate()) return;
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  assert.fail(message);
};
try {
  await page.getByRole("button", { name: "打开浏览器", exact: true }).click();
  const canvas = page.locator(".remote-canvas canvas");
  await canvas.waitFor();
  await canvas.click({ position: { x: 50, y: 50 } });
  await until(() => host.inputPolls > 0, "caret poll did not run");
  assert.equal(host.activations, 0, "WebView2 browser must not focus the Win32 editor");
  await page.locator(".remote-text-input").focus();
  await page.keyboard.press("x");
  await until(() => display.stats.keys.some(key => key.symbol === 120 && key.down), "English key did not reach the guest");
  await page.locator(".remote-text-input").evaluate(node => {
    node.focus();
    node.dispatchEvent(new CompositionEvent("compositionstart"));
    node.value = "zhong";
    node.dispatchEvent(new InputEvent("input", { data: "zhong", inputType: "insertCompositionText", bubbles: true }));
    node.dispatchEvent(new CompositionEvent("compositionend", { data: "中" }));
  });
  await until(
    () => state.requests.some(request => request.path === "/browser/insert-text" && request.body?.text === "中"),
    "Chinese phrase was not inserted",
  );
  assert.equal(host.activations, 0);
  assert.equal(state.requests.filter(request => request.path === "/browser/insert-text" && request.body?.text === "中").length, 1);
  await page.keyboard.down("Control");
  await page.keyboard.press("l");
  await page.keyboard.up("Control");
  await page.getByRole("textbox", { name: "网页地址或搜索", exact: true }).evaluate(node => {
    if (document.activeElement !== node) throw new Error("Ctrl+L did not focus the address bar");
  });
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({
    result: "PASS",
    checks: [
      "browser caret does not activate the Win32 editor",
      "English key reaches the guest",
      "Chinese phrase is inserted once",
      "Ctrl+L still focuses the address bar",
    ],
  }));
} finally {
  await browser.close();
  await display.close();
}
