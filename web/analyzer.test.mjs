import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { audit, FEATURE_IDS, features, uncovered } from "../docs/analyzer.js";

const matrix = JSON.parse(readFileSync(new URL("../results/matrix.json", import.meta.url)));
const engines = Object.keys(matrix.versions);
const ids = new Set(matrix.cases.map((c) => c.id));

test("every feature is backed by a matrix case", () => {
  for (const id of FEATURE_IDS) assert.ok(ids.has(id), id);
});

test("each backing case triggers its own feature", () => {
  for (const c of matrix.cases) if (FEATURE_IDS.includes(c.id)) assert.ok(features(c.schema).has(c.id), c.id);
});

test("known-bad matrix cells are flagged for the right engine", () => {
  for (const c of matrix.cases.filter((x) => FEATURE_IDS.includes(x.id)))
    for (const r of audit(c.schema, matrix.cases, engines)) {
      const live = c.engines[r.engine];
      const bad = live.verdict !== "SAFE" && live.findings.concat(live.verdict === "SILENT_LOSS" ? [] : [1])
        .some((f) => f.classification !== "DOCUMENTED_NARROWING");
      if (bad) assert.notEqual(r.verdict, "NO_KNOWN_ISSUE", `${c.id} ${r.engine}`);
    }
});

test("property names are not mistaken for keywords", () => {
  const s = { type: "object", properties: { not: { type: "string" }, uniqueItems: { type: "string" } },
    required: ["not"], additionalProperties: false };
  assert.deepEqual([...features(s).keys()], []);
});

test("unknown keywords are reported, not ignored", () => {
  assert.deepEqual(uncovered({ type: "string", format: "date", "x-foo": 1 }), ["format", "x-foo"]);
});
