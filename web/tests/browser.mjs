// Run via npm run test:browser in the development shell, with Chromium on PATH.
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { chromium } from "playwright-core";
import v8toIstanbul from "v8-to-istanbul";
import istanbul from "istanbul-lib-coverage";

const webRoot = path.resolve(import.meta.dirname, "..");

async function sessionUrl(workspace, server) {
  const deadline = Date.now() + 60000;
  while (server.exitCode === null && Date.now() < deadline) {
    try {
      const json = await readFile(path.join(workspace, ".offshape", "session.json"));
      const { local_url } = JSON.parse(json);
      if ((await fetch(new URL("/api/health", local_url))).ok) return local_url;
    } catch { /* The initial CAD build runs before the HTTP listener starts. */ }
    await delay(100);
  }
  throw new Error("Review server did not become ready");
}

async function reportCoverage(page) {
  const scripts = await page.coverage.stopJSCoverage();
  const apps = scripts.filter((script) => script.url.endsWith("/assets/app.js"));
  assert.ok(apps.length, "The browser loaded the app bundle");
  const file = path.join(webRoot, "dist/assets/app.js");
  const coverage = istanbul.createCoverageMap({});
  for (const app of apps) {
    const converter = v8toIstanbul(file, 0);
    await converter.load();
    converter.applyCoverage(app.functions);
    coverage.merge(converter.toIstanbul());
  }
  coverage.filter((file) => file.startsWith(path.join(webRoot, "src") + path.sep));
  assert.ok(coverage.files().length, "Build the browser bundle with source maps");
  for (const file of coverage.files().sort()) {
    console.log(path.basename(file), coverage.fileCoverageFor(file).toSummary().lines.pct + "%");
  }
  const lines = coverage.getCoverageSummary().lines;
  console.log(`Browser line coverage: ${lines.covered}/${lines.total} (${lines.pct}%)`);
}

test("reviewer marks up the bracket drawing and submits the sketch", async (t) => {
  const workspace = await mkdtemp(path.join(tmpdir(), "offshape-review-"));
  const server = spawn("python", ["-m", "offshape.cli", "serve",
    path.join(webRoot, "../examples/bracket.py"), "--no-watch-model", "--workspace", workspace],
    { stdio: ["ignore", "ignore", "inherit"] });
  t.after(async () => {
    if (server.exitCode === null && server.signalCode === null) {
      const exited = once(server, "exit");
      server.kill();
      await exited;
    }
    await rm(workspace, { recursive: true, force: true });
  });
  const url = await sessionUrl(workspace, server);
  const executablePath = process.env.CHROMIUM_BIN || execFileSync("which", ["chromium"], {encoding:"utf8"}).trim();
  const browser = await chromium.launch({ executablePath, args: ["--enable-unsafe-swiftshader"] });
  t.after(() => browser.close());
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    permissions: ["clipboard-read", "clipboard-write"],
  });
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  await page.coverage.startJSCoverage({ resetOnNavigation: false });
  await page.goto(new URL(url).origin);
  assert.equal(await page.locator("#os-copy-btn").isDisabled(), true);
  await page.locator('[data-mode="inspect"]').click();
  await page.goto("about:blank");
  const connected = page.waitForEvent("websocket");
  await page.goto(url);
  const socket = await connected;
  await page.locator("#os-health-badge.is-ok").waitFor();
  const idleWrites = await page.locator(".os-3d-overlay").evaluate(async (overlay) => {
    let writes = 0;
    const observer = new MutationObserver(() => writes++);
    observer.observe(overlay, { childList: true });
    for (let frame = 0; frame < 4; frame++) {
      await new Promise(requestAnimationFrame);
    }
    observer.disconnect();
    return writes;
  });
  assert.equal(idleWrites, 0, "An empty annotation overlay stays idle");
  const viewport = await page.locator("#os-pane-3d canvas").boundingBox();
  const pick = (u, v) => page.mouse.dblclick(
    viewport.x + viewport.width * u, viewport.y + viewport.height * v,
  );
  await page.locator('[data-mode="pin"]').click();
  await pick(0.4, 0.5); // counterbore in the base of the example bracket
  await page.locator(".os-pin-marker").waitFor();
  await page.locator(".os-card-note").first().fill("Enlarge this counterbore");
  await page.locator('[data-axis="0"]').fill("2");
  await page.locator('[data-axis="0"]').dispatchEvent("change");
  await page.locator('[data-mode="dimension"]').click();
  await pick(0.5, 0.5);
  await pick(0.6, 0.6);
  await page.locator(".os-dim-marker").waitFor();
  await page.getByRole("tab", { name: "2D Views" }).click();
  await page.locator("#view-front").waitFor();
  await page.locator('[data-scope="front"]').click();
  await page.locator('[data-scope="all"]').click();
  await page.locator('[data-act="zoom-in"]').click();
  await page.getByRole("button", { name: "Fit", exact: true }).click();
  await page.locator("#os-sketch-trigger").click();
  const canvas = page.locator(".konvajs-content").first();
  await canvas.waitFor();
  const box = await canvas.boundingBox();
  const x = box.x + box.width / 3, y = box.y + box.height / 3;
  for (const tool of ["arrow", "freehand", "rect", "ellipse"]) {
    await page.locator(`[data-tool="${tool}"]`).click();
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + 40, y + 25, { steps: 3 });
    await page.mouse.up();
  }
  await page.locator('[data-act="undo"]').click();
  await page.locator(".os-sketch-comment").fill("Increase the gusset thickness");
  await page.locator('[data-act="save"]').click();
  await page.locator(".os-sketch-thumb").waitFor();
  assert.equal(await page.locator("#os-queue-count").textContent(), "3");
  await page.getByRole("tab", { name: "3D Assembly" }).click();
  await page.locator("#os-copy-btn").click();
  await page.waitForFunction(() => document.querySelector("#os-copy-btn").textContent === "Copied");
  const copiedPrompt = await page.evaluate(() => navigator.clipboard.readText());
  assert.match(copiedPrompt, /Enlarge this counterbore/);
  assert.match(copiedPrompt, /Δ=\(2\.00, 0\.00, 0\.00\) mm/);
  assert.match(copiedPrompt, /Increase the gusset thickness/);
  const snapsRoot = path.join(workspace, ".offshape/snapshots");
  const snapDirs = (await readdir(snapsRoot)).sort();
  assert.ok(snapDirs.length >= 1, "Snapshot directory created");
  const snapDir = path.join(snapsRoot, snapDirs[snapDirs.length - 1]);
  const png = await readFile(path.join(snapDir, "overview.png"));
  // Verify the Yosemite red pin badge (#D93025) and amber dimension (#C97A00) are in the snapshot.
  const colors = await page.evaluate(async (base64) => {
    const image = new Image();
    image.src = "data:image/png;base64," + base64;
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = image.width;
    canvas.height = image.height;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(image, 0, 0);
    const pixels = ctx.getImageData(0, 0, image.width, image.height).data;
    const counts = [0, 0];
    for (let i = 0; i < pixels.length; i += 4) {
      const rgb = (pixels[i] << 16) | (pixels[i + 1] << 8) | pixels[i + 2];
      if (rgb === 0xd93025) counts[0]++;
      if (rgb === 0xc97a00) counts[1]++;
    }
    return counts;
  }, png.toString("base64"));
  assert.ok(colors.every((count) => count > 10), "PNG includes both annotation colors");
  assert.equal((await readFile(path.join(snapDir, "sketch_01.png"))).subarray(1,4).toString(), "PNG");
  // A new build arrives while the reviewer has the page open.
  execFileSync("python", ["-m", "offshape.cli", "build", path.join(webRoot, "../examples/bracket.py"),
    "--workspace", workspace], { stdio: "ignore" });
  await page.waitForFunction(() => document.querySelector("#os-rev-select").value === "2");
  const previousRevision = socket.waitForEvent("framereceived", ({payload}) => {
    const frame = JSON.parse(payload);
    return frame.type === "scene" && frame.rev === 1;
  });
  await page.locator("#os-rev-select").selectOption("1");
  await previousRevision;
  const token = new URLSearchParams(new URL(url).hash.slice(1)).get("token");
  const response = await fetch(new URL(`/api/export/html?rev=1&token=${token}`, url));
  assert.ok(response.ok);
  const offlineFile = path.join(workspace, "viewer.html");
  await writeFile(offlineFile, await response.text());
  const offline = await context.newPage();
  await offline.goto(pathToFileURL(offlineFile).href);
  await offline.locator("#os-health-badge.is-ok").waitFor();
  assert.equal(await offline.locator("#os-conn-label").textContent(), "Offline");
  assert.equal(await offline.locator("#os-copy-btn").isDisabled(), true);
  await offline.close();
  await reportCoverage(page);
});
