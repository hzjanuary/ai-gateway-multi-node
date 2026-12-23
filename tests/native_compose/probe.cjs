"use strict";

const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const { chromium } = require("./playwright/driver/package");

const { tokens, modules } = JSON.parse(fs.readFileSync(0, "utf8"));
const origin = "http://admin-ui:8502";
const backend = "http://backend:8000";
let stage = "backend-health";

async function main() {
  for (const path of ["/health", "/ready"]) {
    const response = await fetch(backend + path, { signal: AbortSignal.timeout(8000) });
    assert.equal(response.status, 200, path);
  }
  stage = "consumer-api";
  const response = await fetch(backend + "/v1/inference", {
    method: "POST",
    headers: { "Authorization": "Bearer " + tokens.inference, "Content-Type": "application/json" },
    body: JSON.stringify({ prompt: "Please respond using the local fixture." }),
    signal: AbortSignal.timeout(8000),
  });
  assert.equal(response.status, 200);
  assert.equal((await response.json()).response, "offline image transport verified");
  stage = "chromium-launch";
  const browser = await chromium.launch({ headless: true, timeout: 12000 });
  try {
    const context = await browser.newContext({ serviceWorkers: "block" });
    const unexpected = [];
    await context.route("**/*", (route) => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      unexpected.push("http");
      return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    page.on("websocket", (socket) => {
      if (socket.url() !== origin.replace("http:", "ws:") + "/_stcore/stream") {
        unexpected.push("websocket");
      }
    });
    const expectedAsset = (url) =>
      Object.keys(modules).find((path) => new URL(url).pathname === "/" + path);
    stage = "admin-entrypoint";
    const [script] = await Promise.all([
      page.waitForResponse((response) => expectedAsset(response.url())),
      page.goto(origin + "/", { waitUntil: "domcontentloaded", timeout: 12000 }),
    ]);
    assert.equal(script.status(), 200);
    const asset = expectedAsset(script.url());
    assert.equal(crypto.createHash("sha256").update(await script.body()).digest("hex"), modules[asset]);

    stage = "admin-sign-in";
    await page.getByText("A valid admin token is required.").waitFor();
    const input = page.getByLabel("Admin token");
    await input.fill(tokens.admin);
    await input.press("Enter");

    stage = "admin-rendered-workflow";
    await page.getByRole("tab", { name: "Dashboard", exact: true }).waitFor();
    await page.getByText("Requests started", { exact: true }).waitFor();
    assert.equal(await page.getByRole("textbox", { name: "Message", exact: true }).count(), 0);
    await page.getByRole("tab", { name: "Providers", exact: true }).click();
    await page.getByText("Hosted provider nodes", { exact: true }).waitFor();
    await page.getByRole("tab", { name: "Settings", exact: true }).click();
    await page.getByRole("button", { name: "Apply strategy", exact: true }).waitFor();
    assert.equal(unexpected.length, 0, "Unexpected request origin");
    await context.close();
    console.log(JSON.stringify({ consumer_api: true, admin: true, verified_asset_digests: modules }));
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  // Assertion targets and stack details are not persisted; tokens never leave this process.
  console.error("Native Chromium verification failed:", stage, error.name);
  process.exitCode = 1;
});
