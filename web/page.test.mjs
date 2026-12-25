// Loads docs/ in a real Chrome: no console errors, no requests after load, no sideways overflow.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { chromium } from "playwright-core";

const DOCS = process.env.DOCS ?? fileURLToPath(new URL("../docs/", import.meta.url));
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css" };
const server = createServer(async (req, res) => {
  const path = req.url === "/" ? "index.html" : normalize(req.url).replace(/^[/.]+/, "");
  try {
    const body = await readFile(join(DOCS, path));
    res.writeHead(200, { "content-type": TYPES[extname(path)] ?? "text/plain" }).end(body);
  } catch {
    res.writeHead(404).end();
  }
});
await new Promise((ok) => server.listen(0, "127.0.0.1", ok));
const url = `http://127.0.0.1:${server.address().port}/`;
const browser = await chromium.launch({ channel: "chrome" });
test.after(async () => { await browser.close(); server.close(); });

const overflow = (page) => page.evaluate(() => {
  const wide = [...document.querySelectorAll("body *")].filter((n) => {
    const box = n.getBoundingClientRect();
    return box.width > 0 && !n.closest(".scroll, .grid-box, svg") && box.right > innerWidth + 1;
  });
  return { page: document.documentElement.scrollWidth - innerWidth, wide: wide.slice(0, 3).map((n) => n.outerHTML.slice(0, 120)) };
});

for (const [name, viewport, colorScheme] of [
  ["desktop", { width: 1440, height: 900 }, "light"], ["tablet", { width: 768, height: 1024 }, "dark"],
  ["mobile", { width: 390, height: 844 }, "dark"],
]) test(`${name}: every view works, with a clean console and no network`, async () => {
  const page = await browser.newPage({ viewport, colorScheme });
  const problems = [];
  page.on("console", (m) => { if (["error", "warning"].includes(m.type())) problems.push(m.text()); });
  page.on("pageerror", (e) => problems.push(String(e)));
  await page.goto(url, { waitUntil: "networkidle" });
  const late = [];
  page.on("request", (r) => late.push(r.url()));
  const fits = async (where) => {
    const o = await overflow(page);
    assert.ok(o.page <= 0 && o.wide.length === 0, `${where}: ${JSON.stringify(o)}`);
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-${where}.png`, fullPage: where !== "results" });
  };

  const presets = page.locator("#presets button");
  assert.equal(await presets.count(), 6);
  for (let i = 0; i < 6; i++) {
    await presets.nth(i).click();
    assert.match(await page.locator("#report").innerText(), /Recorded run on/);
    await fits(`preset-${i}`);
  }
  await page.locator("#schema").fill("{oops");
  assert.match(await page.locator("#parse").innerText(), /Not readable/);
  await page.locator("#schema").fill('{"type":"string","title":"<img src=x onerror=alert(1)>","x-<b>":1}');
  assert.equal(await page.locator("#report img, #report b").count(), 0);

  await page.getByRole("tab", { name: "Results" }).click();
  const all = await page.locator("#grid tr").count();
  const hidden = await page.evaluate(() => [...document.querySelectorAll("#matrix .scroll, #matrix .grid-box")].filter((n) => n.scrollWidth > n.clientWidth + 1).length);
  assert.equal(hidden, 0, "a table on the results tab is cut off");
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-results-all.png`, fullPage: true });
  await page.locator("#f-class").selectOption("bug");
  assert.ok((await page.locator("#grid tr").count()) < all);
  await page.locator("#f-engine").selectOption("xgrammar");
  await page.locator("#grid td button").last().click();
  assert.match(await page.locator("#detail").innerText(), /on xgrammar[^]*witness\.json/);
  await fits("results");

  await page.getByRole("tab", { name: "Results" }).press("ArrowRight");
  assert.ok(await page.locator("#method svg polyline").count() === 3);
  await fits("method");
  const cut = await page.evaluate(() => [...document.querySelectorAll("#method .scroll")].filter((n) => n.scrollWidth > n.clientWidth + 1).length);
  assert.equal(cut, 0, "a table on the method tab is cut off");
  assert.deepEqual(problems, []);
  assert.deepEqual(late, []);
  await page.close();
});

test("the policy blocks outgoing requests", async () => {
  const page = await browser.newPage();
  await page.goto(url);
  assert.equal(await page.evaluate(() => fetch("/data.js").then(() => "sent", () => "blocked")), "blocked");
  await page.close();
});
