// Static schema audit. Pure functions, no DOM.
//
// Each feature is named after a case in the conformance matrix, and what it means for an engine is
// read from that case's recorded live result. Nothing here simulates an engine, so a clean audit
// means "no feature with a known problem", not "safe".

const MAPS = ["properties", "patternProperties", "$defs", "definitions", "dependentSchemas"];
const LISTS = ["allOf", "anyOf", "oneOf", "prefixItems"];
const SINGLES = ["items", "additionalItems", "additionalProperties", "unevaluatedProperties",
  "unevaluatedItems", "propertyNames", "contains"];
const OPAQUE = ["not", "if", "then", "else"]; // engines handle or drop these whole, so do not look inside
const NUMERIC = ["minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"];
const ANNOTATIONS = new Set(["title", "description", "default", "examples", "$comment", "$schema", "$id",
  "$defs", "definitions", "$anchor", "deprecated", "readOnly", "writeOnly"]);
const COVERED = new Set([...MAPS, ...LISTS, ...SINGLES, ...OPAQUE, ...NUMERIC, "type", "enum", "const", "required",
  "minItems", "maxItems", "uniqueItems", "minContains", "minLength", "maxLength", "pattern",
  "minProperties", "maxProperties", "dependentRequired", "$ref"]);

const isObject = (x) => x !== null && typeof x === "object" && !Array.isArray(x);
const has = (s, k) => Object.hasOwn(s, k);
const typeIs = (s, t) => s.type === t || (Array.isArray(s.type) && s.type.includes(t));
const jsonType = (v) => v === null ? "null" : Array.isArray(v) ? "array"
  : typeof v === "number" ? (Number.isInteger(v) ? "integer" : "number") : typeof v;

export function* subschemas(schema, path = "#") {
  if (!isObject(schema)) return;
  yield [schema, path];
  for (const k of MAPS) if (isObject(schema[k]))
    for (const [name, sub] of Object.entries(schema[k])) yield* subschemas(sub, `${path}/${k}/${name}`);
  for (const k of LISTS) if (Array.isArray(schema[k]))
    for (const [i, sub] of schema[k].entries()) yield* subschemas(sub, `${path}/${k}/${i}`);
  for (const k of SINGLES) if (isObject(schema[k])) yield* subschemas(schema[k], `${path}/${k}`);
}

const fits = (s, v) => typeIs(s, jsonType(v)) || (jsonType(v) === "integer" && typeIs(s, "number"));
const others = (s, ...skip) => Object.keys(s).filter((k) => !skip.includes(k) && !ANNOTATIONS.has(k));
const nullable = (branch) => isObject(branch) && typeof branch.type === "string";

// feature id (= matrix case id) -> does this subschema have it?
const FEATURES = {
  "multipleOf-int": (s) => has(s, "multipleOf") && typeIs(s, "integer"),
  "multipleOf-half-open": (s) => has(s, "multipleOf") && typeIs(s, "integer")
    && (has(s, "minimum") || has(s, "exclusiveMinimum")) !== (has(s, "maximum") || has(s, "exclusiveMaximum")),
  "integer-fractional-bound": (s) => typeIs(s, "integer")
    && ["minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"].some((k) => has(s, k) && !Number.isInteger(s[k])),
  "unsatisfiable-type": (s) => has(s, "type") && Array.isArray(s.enum) && !s.enum.some((v) => fits(s, v)),
  "unsatisfiable-required": (s) => s.additionalProperties === false && !has(s, "patternProperties")
    && Array.isArray(s.required) && s.required.some((r) => !has(s.properties ?? {}, r)),
  "minProperties-optional": (s) => (s.minProperties > 0 || has(s, "maxProperties")) && s.additionalProperties !== false
    && Object.keys(s.properties ?? {}).some((k) => !(s.required ?? []).includes(k)),
  "multipleOf-decimal": (s) => has(s, "multipleOf") && !typeIs(s, "integer"),
  "minimum": (s) => has(s, "minimum") && has(s, "type"),
  "maximum": (s) => has(s, "maximum") && has(s, "type"),
  "exclusiveMinimum": (s) => has(s, "exclusiveMinimum") && has(s, "type"),
  "exclusiveMaximum-number": (s) => has(s, "exclusiveMaximum") && has(s, "type"),
  "untyped-minimum": (s) => !has(s, "type") && !has(s, "$ref") && NUMERIC.some((k) => has(s, k)),
  "uniqueItems": (s) => s.uniqueItems === true,
  "contains": (s) => has(s, "contains") && !has(s, "minContains"),
  "minContains": (s) => has(s, "minContains"),
  "prefixItems-short": (s) => has(s, "prefixItems") && s.items !== false,
  "prefixItems-closed": (s) => has(s, "prefixItems") && s.items === false,
  "items-false-min": (s) => typeIs(s, "array") && !has(s, "items") && !has(s, "prefixItems") && s.minItems > 0,
  "not-type": (s) => has(s, "not"),
  "if-then-else": (s) => has(s, "if"),
  "dependentRequired": (s) => has(s, "dependentRequired"),
  "dependentSchemas": (s) => has(s, "dependentSchemas"),
  "allOf-intersection": (s) => Array.isArray(s.allOf) && s.allOf.length > 1,
  "oneOf-overlap": (s) => Array.isArray(s.oneOf) && s.oneOf.length > 1 && !disjointTypes(s.oneOf),
  "anyOf-sibling": (s) => ["anyOf", "oneOf", "allOf"].some((k) => has(s, k) && others(s, k).length > 0),
  "ref-sibling": (s) => has(s, "$ref") && others(s, "$ref").length > 0,
  "ref-escaped-pointer": (s) => typeof s.$ref === "string" && s.$ref.includes("~"),
  "ref-anchor": (s) => typeof s.$ref === "string" && /^#[^/]/.test(s.$ref),
  "enum-type-conflict": (s) => Array.isArray(s.enum) && has(s, "type")
    && s.enum.some((v) => !fits(s, v)),
  "enum-sibling-minLength": (s) => (has(s, "enum") || has(s, "const")) && others(s, "enum", "const", "type").length > 0,
  "const-object": (s) => [s.const, ...(Array.isArray(s.enum) ? s.enum : [])]
    .some((v) => isObject(v) && Object.keys(v).length > 1),
  "pattern-unanchored": (s) => typeof s.pattern === "string" && !(s.pattern.startsWith("^") || s.pattern.endsWith("$")),
  "pattern-half-anchored": (s) => typeof s.pattern === "string"
    && s.pattern.startsWith("^") !== s.pattern.endsWith("$"),
  "pattern-alternation": (s) => typeof s.pattern === "string" && /^\^[^()]*\|[^()]*\$$/.test(s.pattern),
  "pattern-with-length": (s) => has(s, "pattern") && (has(s, "minLength") || has(s, "maxLength")),
  "string-newline": (s) => typeIs(s, "string") && !["pattern", "format", "enum", "const"].some((k) => has(s, k))
    && (has(s, "minLength") || has(s, "maxLength")) && s.maxLength !== 0,
  "additionalProperties-default": (s) => has(s, "properties") && !has(s, "additionalProperties"),
  "additionalProperties-schema": (s) => has(s, "properties") && has(s, "additionalProperties") && s.additionalProperties !== false,
  "patternProperties": (s) => has(s, "patternProperties"),
  "propertyNames": (s) => has(s, "propertyNames"),
  "minProperties": (s) => s.minProperties > 0,
  "maxProperties": (s) => has(s, "maxProperties") && !has(s, "properties"),
  "maxProperties-declared": (s) => has(s, "maxProperties") && has(s, "properties"),
  "required-undeclared": (s) => Array.isArray(s.required) && s.required.some((r) => !has(s.properties ?? {}, r)),
  "unevaluatedProperties": (s) => has(s, "unevaluatedProperties"),
  "escaped-property-name": (s) => Object.keys(s.properties ?? {}).some((n) => JSON.stringify(n) !== `"${n}"`),
  "false-schema-property": (s) => Object.values(s.properties ?? {}).includes(false),
  "object-keywords-untyped": (s) => has(s, "properties") && !has(s, "type"),
};

function disjointTypes(branches) {
  if (!branches.every(nullable)) return false;
  const types = branches.map((b) => (b.type === "integer" ? "number" : b.type));
  return new Set(types).size === types.length;
}

export const FEATURE_IDS = Object.keys(FEATURES);

export function features(schema) {
  const found = new Map();
  for (const [sub, path] of subschemas(schema))
    for (const [id, test] of Object.entries(FEATURES))
      if (test(sub) && !found.has(id)) found.set(id, path);
  return found;
}

export function uncovered(schema) {
  const out = new Set();
  for (const [sub] of subschemas(schema))
    for (const k of Object.keys(sub)) if (!COVERED.has(k) && !ANNOTATIONS.has(k)) out.add(k);
  return [...out].sort();
}

const isLoss = (cell) => cell.findings.some((f) => f.classification !== "DOCUMENTED_NARROWING");

// matrix: results/matrix.json "cases". Returns one entry per engine.
export function audit(schema, cases, engines) {
  const byId = new Map(cases.map((c) => [c.id, c]));
  const found = features(schema);
  return engines.map((engine) => {
    const issues = [];
    for (const [id, path] of found) {
      const row = byId.get(id);
      const cell = row.engines[engine];
      if (cell.verdict === "SAFE" || cell.verdict === "UNTESTED") continue;
      const kind = cell.verdict !== "SILENT_LOSS" ? cell.verdict : isLoss(cell) ? "SILENT_LOSS" : "NARROWED";
      issues.push({ id, path, keyword: row.keyword, kind, cell });
    }
    const order = ["REJECTED", "CRASH", "TIMEOUT", "SILENT_LOSS", "NARROWED"];
    issues.sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind));
    return { engine, verdict: issues[0]?.kind ?? "NO_KNOWN_ISSUE", issues };
  });
}
