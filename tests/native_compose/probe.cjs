"use strict";

const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const { chromium } = require("./playwright/driver/package");

const { tokens, modules } = JSON.parse(fs.readFileSync(0, "utf8"));
const uiTargets = ["http://chat-ui:8501", "http://admin-ui:8502"];
const backend = "http://backend:8000";
let stage = "backend-health";

async function main() {
  for (const path of ["/health", "/ready"]) {
    const response = await fetch(backend + path, { signal: AbortSignal.timeout(8000) });
    assert.equal(response.status, 200, path);
  }
  stage = "chromium-launch";
  const browser = await chromium.launch({ headless: true, timeout: 12000 });
  try {
    const result = {};
    for (const [index, origin] of uiTargets.entries()) {
      const role = index === 0 ? "inference" : "admin";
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
      stage = role + "-entrypoint";
      const [script] = await Promise.all([
        page.waitForResponse((response) => expectedAsset(response.url())),
        page.goto(origin + "/", { waitUntil: "domcontentloaded", timeout: 12000 }),
      ]);
      assert.equal(script.status(), 200);
      const asset = expectedAsset(script.url());
      assert.equal(crypto.createHash("sha256").update(await script.body()).digest("hex"), modules[asset]);

      stage = role + "-sign-in";
      const label = role === "admin" ? "Admin token" : "Inference token";
      // Password fields are identified by their user-visible label, not a test-only selector.
      await page.getByText("A valid role token is required.").waitFor();
      const input = page.getByLabel(label);
      await input.fill(tokens[role]);
      await input.press("Enter");

      stage = role + "-rendered-workflow";
      if (role === "inference") {
        const message = page.getByPlaceholder("Message", { exact: true });
        await message.fill("Please respond using the local fixture.");
        await message.press("Enter");
        await page.getByText("offline image transport verified", { exact: true }).waitFor();
        result.chat = true;
      } else {
        await page.getByText("Selection strategy", { exact: true }).waitFor();
        await page.getByRole("button", { name: "Apply strategy", exact: true }).waitFor();
        result.admin = true;
      }
      assert.equal(unexpected.length, 0, "Unexpected request origin");
      await context.close();
    }
    console.log(JSON.stringify({ ...result, verified_asset_digests: modules }));
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  // Assertion targets and stack details are not persisted; tokens never leave this process.
  console.error("Native Chromium verification failed:", stage, error.name);
  process.exitCode = 1;
});
