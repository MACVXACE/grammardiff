import DATA from "./data.js";
import { audit, uncovered } from "./analyzer.js";

const { matrix, census, benchmarks, findings, presets, analyzer } = DATA;
const ENGINES = Object.keys(matrix.versions);
const $ = (id) => document.getElementById(id);

// Every string reaches the page as text, never as markup.
function el(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k in node ? (node[k] = v) : node.setAttribute(k, v);
  node.append(...kids.filter((x) => x !== null && x !== undefined && x !== false));
  return node;
}
const row = (cells, tag = "td", from = 1) =>
  el("tr", {}, ...cells.map((c, i) => el(tag, { className: i >= from ? "num" : "" }, c)));
const pretty = (x) => JSON.stringify(x, null, 2);
const n = (x) => x.toLocaleString("en-US");
const ms = (x) => (x >= benchmarks.timeout_ms ? "over 10\u00a0s" : x >= 1000 ? `${(x / 1000).toFixed(1)}\u00a0s` : `${x.toFixed(x < 10 ? 1 : 0)}\u00a0ms`);

const VERDICT = {
  NO_KNOWN_ISSUE: "No known issue", NARROWED: "Narrower than the schema", SILENT_LOSS: "Silent loss",
  REJECTED: "Refuses the schema", CRASH: "Crashes", TIMEOUT: "Hits the limit",
};

// ---- tabs
const tabs = [...document.querySelectorAll("[role=tab]")];
function show(tab, focus = false) {
  for (const t of tabs) {
    const on = t === tab;
    t.setAttribute("aria-selected", on);
    t.tabIndex = on ? 0 : -1;
    $(t.getAttribute("aria-controls")).hidden = !on;
  }
  if (focus) tab.focus();
}
for (const [i, t] of tabs.entries()) {
  t.addEventListener("click", () => show(t));
  t.addEventListener("keydown", (e) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (step) show(tabs[(i + step + tabs.length) % tabs.length], true);
  });
}

// ---- audit
function example(cell) {
  const m = cell.minimal[0];
  if (m) {
    const verb = m.kind === "false_accept" ? "accepts invalid" : "refuses valid";
    return el("div", {}, `Recorded: ${verb} `, el("code", {}, m.witness), " under ", el("code", {}, JSON.stringify(m.schema)));
  }
  if (cell.error) return el("div", {}, "Recorded: ", el("code", {}, cell.error.trim().split("\n")[0].slice(0, 140)));
  return el("div", { className: "hint" }, cell.findings[0]?.reason ?? "");
}

function renderAudit() {
  const text = $("schema").value;
  $("schema").rows = Math.min(36, Math.max(14, text.split("\n").length + 1));
  const active = presets.find((p) => pretty(p.schema) === text);
  for (const b of $("presets").children) b.setAttribute("aria-pressed", b.dataset.id === active?.id);
  let schema;
  try {
    schema = JSON.parse(text);
    if (schema === null || typeof schema !== "object" || Array.isArray(schema)) throw new Error("a schema here must be a JSON object");
    $("parse").textContent = "";
  } catch (e) {
    $("parse").textContent = `Not readable: ${e.message}`;
    $("report").replaceChildren();
    return;
  }
  const out = [];
  if (active) {
    out.push(el("p", {}, "Recorded run on ", el("code", {}, active.witness), `, which the schema makes ${active.oracle}:`));
    out.push(el("table", {}, ...ENGINES.map((e) => el("tr", {}, el("td", {}, e),
      el("td", { className: { agrees: "ok", rejected: "drop" }[active.engines[e].outcome] ?? "bug" }, active.engines[e].outcome)))));
  }
  for (const r of audit(schema, matrix.cases, ENGINES)) {
    out.push(el("div", { className: "engine" },
      el("h3", {}, r.engine, el("span", { className: { SILENT_LOSS: "bug", CRASH: "bug", NO_KNOWN_ISSUE: "ok" }[r.verdict] ?? "drop" }, VERDICT[r.verdict])),
      r.issues.length > 0 && el("ul", {}, ...r.issues.map((i) =>
        el("li", {}, el("code", {}, i.keyword), ` at `, el("code", {}, i.path), `: ${VERDICT[i.kind].toLowerCase()}`, example(i.cell))))));
  }
  const skipped = uncovered(schema);
  if (skipped.length) out.push(el("p", { className: "hint" }, `Not covered by this check: ${skipped.join(", ")}.`));
  out.push(el("p", { className: "hint" }, "This is a static lookup of known problems. Run grammardiff check for a live test of your schema."));
  $("report").replaceChildren(...out);
}
for (const p of presets) {
  const b = el("button", { type: "button" }, p.title);
  b.dataset.id = p.id;
  b.addEventListener("click", () => { $("schema").value = pretty(p.schema); renderAudit(); });
  $("presets").append(b);
}
$("schema").addEventListener("input", renderAudit);
$("schema").value = pretty(presets[0].schema);
renderAudit();

// ---- census
{
  const c = ENGINES.map((e) => census.engines[e].census);
  const share = (x, k) => `${x[k].schemas_affected_pct}% (${n(x[k].schemas_affected)} of ${n(x[k].schemas_tested)})`;
  $("census").append(el("div", { className: "scroll" }, el("table", {},
    row([`${n(c[0].schemas)} schemas`, ...ENGINES.map((e) => `${e} ${matrix.versions[e]}`)], "th"),
    row(["Compiled", ...c.map((x) => `${x.compiled_pct}%`)]),
    row(["Refused with an error", ...c.map((x) => n(x.verdicts.REJECTED ?? 0))]),
    row(["Hit the 10 s or 1.5 GB limit", ...c.map((x) => n(x.verdicts.TIMEOUT ?? 0))]),
    row(["Crashed", ...c.map((x) => n(x.verdicts.CRASH ?? 0))]),
    row(["Accepts some invalid JSON", ...c.map((x) => share(x, "false_accept"))]),
    row(["Refuses some valid JSON", ...c.map((x) => share(x, "false_reject"))]),
    row(["Median compile", ...ENGINES.map((e) => ms(benchmarks.engines[e].p50_ms))]),
    row(["99th percentile compile", ...ENGINES.map((e) => ms(benchmarks.engines[e].p99_ms))]))),
  el("p", { className: "hint prose" }, "The two loss rows count compiled schemas and include documented behaviour, such as a fixed property order. The method tab splits them by cause."));
}

// ---- matrix
const OUTCOMES = {
  bug: "Unexpected loss", drop: "Documented drop", narrow: "Documented narrowing", refused: "Refuses the schema", ok: "Correct",
};
function outcome(cell) {
  const has = (c) => cell.findings.some((f) => f.classification === c);
  if (has("SILENT_BUG_UNEXPECTED") || cell.verdict === "CRASH") return "bug";
  if (has("SILENT_DROP_DOCUMENTED")) return "drop";
  if (cell.findings.length) return "narrow";
  return cell.verdict === "SAFE" ? "ok" : "refused";
}
const option = (value, label = value) => el("option", { value }, label);
$("f-engine").append(option("", "All"), ...ENGINES.map((e) => option(e)));
$("f-class").append(option("", "All"), ...Object.entries(OUTCOMES).map(([k, v]) => option(k, v)));
$("f-keyword").append(option("", "All"), ...[...new Set(matrix.cases.map((c) => c.keyword))].sort().map((k) => option(k)));

function detail(c, e, button) {
  for (const b of $("grid").querySelectorAll("button")) b.setAttribute("aria-pressed", b === button);
  const cell = c.engines[e];
  const kids = [el("h3", {}, `${c.id} on ${e}`)];
  if (c.note) kids.push(el("p", {}, `Rule: ${c.note}.`));
  if (cell.minimal.length === 0) kids.push("schema.json", el("pre", {}, pretty(c.schema)));
  for (const m of cell.minimal) {
    const verb = m.kind === "false_accept" ? "Accepts this invalid document" : "Refuses this valid document";
    kids.push(el("strong", {}, `${verb}`), el("p", { className: "hint" }, `${m.classification}: ${m.reason}`),
      "schema.json", el("pre", {}, pretty(m.schema)), "witness.json", el("pre", {}, m.witness));
  }
  if (cell.error) kids.push("Engine output", el("pre", {}, cell.error));
  if (!cell.minimal.length && cell.findings.length)
    kids.push(el("p", {}, cell.findings[0].reason), "witness.json", el("pre", {}, cell.findings[0].witness));
  if (!cell.error && !cell.findings.length) kids.push(el("p", {}, "Agreed with the oracle on every document in this case."));
  $("detail").replaceChildren(...kids);
}

function renderGrid() {
  const [fe, fc, fk] = ["f-engine", "f-class", "f-keyword"].map((id) => $(id).value);
  const shown = fe ? [fe] : ENGINES;
  const rows = matrix.cases.filter((c) => (!fk || c.keyword === fk) && (!fc || shown.some((e) => outcome(c.engines[e]) === fc)));
  $("f-count").textContent = `${rows.length} of ${matrix.cases.length} cases`;
  $("grid").replaceChildren(row(["Case", ...shown], "th", 9), ...rows.map((c) =>
    el("tr", {}, el("td", { className: "mono" }, c.id), ...shown.map((e) => {
      const o = outcome(c.engines[e]);
      const b = el("button", { type: "button", className: o }, OUTCOMES[o]);
      b.addEventListener("click", () => detail(c, e, b));
      return el("td", {}, b);
    }))));
  $("grid").querySelector("td button")?.click();
}
$("filters").addEventListener("change", renderGrid);
$("filters").addEventListener("submit", (e) => e.preventDefault());
renderGrid();

$("findings").append(row(["Engine", "Cause", "Schema", "Document", "Upstream"], "th", 9), ...findings.map((f) =>
  el("tr", {}, el("td", {}, f.engine), el("td", {}, f.title, el("div", { className: "hint" }, `${f.kind === "false_accept" ? "Accepts invalid" : "Refuses valid"}, ${f.count} minimized`)),
    el("td", { className: "mono" }, JSON.stringify(f.schema)), el("td", { className: "mono" }, f.witness),
    el("td", {}, f.upstream || "none found"))));

// ---- method
const NS = "http://www.w3.org/2000/svg";
function svg(tag, attrs, text) {
  const node = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text) node.textContent = text;
  return node;
}
function latencyChart() {
  const narrow = innerWidth < 600; // drawn near 1:1 on a phone, so the labels stay readable
  const [W, H, L, B, R] = narrow ? [360, 300, 54, 36, 14] : [760, 320, 58, 40, 14];
  const x = (q) => L + ((W - L - R) * q) / 100;
  const y = (v) => H - B - ((H - B - 16) * (Math.log10(Math.max(v, 0.1)) + 1)) / 5;
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Compile time by percentile for each engine, log scale" });
  for (const [v, label] of [[0.1, "0.1 ms"], [1, "1 ms"], [10, "10 ms"], [100, "100 ms"], [1000, "1 s"], [10000, "10 s"]])
    root.append(svg("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), class: "axis" }), svg("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end" }, label));
  for (const [q, anchor] of [[25, "middle"], [50, "middle"], [75, "middle"], [100, "end"]])
    root.append(svg("text", { x: x(q), y: H - 14, "text-anchor": anchor }, `p${q}`));
  for (const [i, e] of ENGINES.entries()) {
    const curve = benchmarks.engines[e].curve_ms;
    root.append(svg("polyline", { points: curve.map((v, k) => `${x((k + 1) * 5)},${y(v)}`).join(" "), "stroke-dasharray": ["none", "7 4", "2 3"][i] }),
      svg("text", { x: x(50), y: y(curve[9]) - 10, "text-anchor": "end", class: "name" }, e));
  }
  return root;
}
const p = (...kids) => el("p", { className: "prose" }, ...kids);
const list = (...items) => el("ul", { className: "prose" }, ...items.map((x) => el("li", {}, x)));
const m = benchmarks.machine;
const [BUG, DROP, NARROW] = ["SILENT_BUG_UNEXPECTED", "SILENT_DROP_DOCUMENTED", "DOCUMENTED_NARROWING"];
const byClass = (kind, c) => ENGINES.map((e) => `${census.engines[e].census[kind].by_class_pct[c] ?? 0}%`);
$("method").append(
  el("h2", {}, "How a result is decided"),
  p("Each document is judged by Python jsonschema and then driven through the engine twice: as real cl100k_base tokens checked against the engine's mask at every step, and as single bytes. A false accept needs the real mask to let the invalid document through. A false reject needs both paths to refuse the valid document in every key order. Where the specification is unclear, the oracle abstains."),
  p(`Before any fuzzing, every engine had to agree with the oracle on 50 simple schemas. The matrix holds ${matrix.cases.length} harder cases written by hand.`),
  el("h2", {}, "Public schemas affected, by cause"),
  el("div", { className: "scroll" }, el("table", {}, row(["Share of schemas tested", ...ENGINES], "th"),
    row(["Accepts invalid, undocumented", ...byClass("false_accept", BUG)]),
    row(["Accepts invalid, documented", ...byClass("false_accept", DROP)]),
    row(["Refuses valid, undocumented", ...byClass("false_reject", BUG)]),
    row(["Refuses valid, documented", ...byClass("false_reject", NARROW)]))),
  p("Undocumented losses are engine bugs. Documented ones are the engine working as its docs or source describe, and are still a hazard for your schema."),
  el("h2", {}, "Compile time"),
  latencyChart(),
  el("div", { className: "scroll" }, el("table", {}, row(["", ...ENGINES], "th"),
    ...[["Schemas timed", "timed"], ["Over 1 s", "over_1s"]].map(([t, k]) => row([t, ...ENGINES.map((e) => n(benchmarks.engines[e][k]))])),
    ...[["Median", "p50_ms"], ["p95", "p95_ms"], ["p99", "p99_ms"], ["Maximum", "max_ms"]].map(([t, k]) =>
      row([t, ...ENGINES.map((e) => ms(benchmarks.engines[e][k]))])))),
  p(`Measured one engine at a time on an ${m.cpu} with ${m.memory_gb} GB, ${m.os}, Python ${m.python}. Server hardware will differ; the shape of the curve matters more than the values.`),
  el("h2", {}, "Where compiling blows up"),
  p("Each row doubles one size until the engine fails or reaches the largest size tried. The cell gives the largest size that compiled and its time."),
  el("div", { className: "scroll" }, el("table", {}, row(["", ...ENGINES], "th"), ...benchmarks.cliffs.map((c) =>
    row([c.family, ...ENGINES.map((e) => {
      const x = c.engines[e];
      const stop = { timeout: ", then 10\u00a0s limit", oom: ", then 1.5\u00a0GB limit", rejected: ", then refused", crash: ", then crashed", panic: ", then crashed" }[x.stopped_by] ?? "";
      return x.compiled_size === null ? `none${stop}` : `${n(x.compiled_size)} in ${ms(x.ms)}${stop}`;
    })])))),
  el("h2", {}, "How far to trust the schema check"),
  p("The first tab looks up known problems and does not run an engine. Scored against live runs on random schemas it was not tuned on:"),
  el("div", { className: "scroll" }, el("table", {}, row(["", ...ENGINES], "th"),
    row(["Problem schemas it flags", ...ENGINES.map((e) => `${analyzer[e].recall_pct}%`)]),
    row(["Clean schemas it passes", ...ENGINES.map((e) => `${analyzer[e].specificity_pct}%`)]))),
  el("h2", {}, "What this does not show"),
  list("A clean result means no counterexample was found, not that none exists.",
    "Engines run with their default options. Several differences are documented options, and are labelled that way.",
    "Results hold for the pinned versions only.",
    "Accepting invalid JSON means a model could write it, not that a given model will.",
    "format is treated as an annotation, so accepting a malformed date is not counted."));
