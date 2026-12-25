"""Download a deterministic sample of public JSON Schemas into .cache/corpus (never committed).

results/corpus_manifest.json records source URL and SHA-256 per schema, so a later run can tell
whether an upstream file changed. Selection is by hash order, not by us.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote

import jsonschema_rs

from grammardiff.oracle import Oracle

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / ".cache/corpus"
MAX_BYTES = 200_000

BENCH = {
    "Github_trivial": 90, "Github_easy": 130, "Github_medium": 130, "Github_hard": 110, "Github_ultra": 40,
    "Glaiveai2K": 130, "JsonSchemaStore": 90, "Kubernetes": 90, "Snowplow": 90, "WashingtonPost": 60,
}  # fmt: skip
N_STORE, N_MCP, N_OPENAPI = 90, 80, 120

ROWS = "https://datasets-server.huggingface.co/rows?dataset=epfl-dlab%2FJSONSchemaBench&config={}&split={}"
STORE = "https://www.schemastore.org/api/json/catalog.json"
MCP = "https://raw.githubusercontent.com/modelcontextprotocol/modelcontextprotocol/main/schema/2025-06-18/schema.json"
OPENAPI = (
    "https://raw.githubusercontent.com/github/rest-api-description/main/"
    "descriptions-next/api.github.com/api.github.com.json"
)
Item = tuple[str, str, Any]  # (id, url, schema)


def get(url: str) -> Any:
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "schema-corpus-fetch"})
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.load(r)
        except (OSError, ValueError):
            time.sleep(3 * (attempt + 1))
    return None


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def bench(config: str) -> Iterator[Item]:
    base = ROWS.format(config, "test")
    offset, total = 0, 1
    while offset < min(total, 300):
        page = get(f"{base}&offset={offset}&length=100")
        if not page:
            return
        total = page["num_rows_total"]
        for r in page["rows"]:
            yield f"bench/{config}/{r['row']['unique_id']}", base, json.loads(r["row"]["json_schema"])
        offset += 100


def store() -> Iterator[Item]:
    urls = {s["name"]: s["url"] for s in get(STORE)["schemas"] if "schemastore.org" in s["url"]}
    chosen = sorted(urls, key=digest)[: N_STORE * 2]
    with ThreadPoolExecutor(8) as pool:
        for name, schema in zip(chosen, pool.map(lambda n: get(quote(urls[n], safe=":/")), chosen), strict=True):
            if isinstance(schema, dict):
                yield f"schemastore/{name}", urls[name], schema


def mcp() -> Iterator[Item]:
    doc = get(MCP)
    for name in doc["definitions"]:
        yield f"mcp/{name}", MCP, {**doc, "$ref": f"#/definitions/{name}"}


def openapi() -> Iterator[Item]:
    for path, ops in get(OPENAPI)["paths"].items():
        for method, op in ops.items():
            body = op.get("requestBody", {}) if isinstance(op, dict) else {}
            schema = body.get("content", {}).get("application/json", {}).get("schema")
            if schema and '"#/components' not in json.dumps(schema):  # keep self-contained bodies
                yield f"openapi/{method} {path}", OPENAPI, schema


def _refuse(uri: str) -> Any:
    raise ValueError(f"needs another file: {uri}")


def self_contained(schema: Any) -> bool:
    """False when some `$ref` points into a file that is not part of the schema."""
    try:
        jsonschema_rs.validator_for(schema, validate_formats=False, retriever=_refuse)
    except ValueError as e:
        return "needs another file" not in str(e)
    return True


def select(items: Iterator[Item], n: int, seen: set[str]) -> list[tuple[Item, str]]:
    out: list[tuple[Item, str]] = []
    for item in sorted(items, key=lambda x: digest(x[0])):
        sha = digest(item[2])
        if len(out) == n:
            break
        if sha in seen or len(json.dumps(item[2])) > MAX_BYTES:
            continue
        try:
            Oracle(item[2])
        except Exception:  # noqa: BLE001, S112  not a usable JSON Schema
            continue
        seen.add(sha)
        out.append((item, sha))
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    jobs: list[tuple[Callable[[], Iterator[Item]], int]] = [(partial(bench, c), n) for c, n in BENCH.items()]
    jobs += [(store, N_STORE), (mcp, N_MCP), (openapi, N_OPENAPI)]
    with ThreadPoolExecutor(5) as pool:
        fetched = list(pool.map(lambda j: list(j[0]()), jobs))
    seen: set[str] = set()
    manifest = []
    picked = [x for (_, n), items in zip(jobs, fetched, strict=True) for x in select(iter(items), n, seen)]
    uses = Counter(item[0] for item, _ in picked)  # upstream reuses some names for different schemas
    picked = [x for x in picked if self_contained(x[0][2])]
    with (OUT / "schemas.jsonl").open("w") as f:
        for (name, url, schema), sha in picked:
            unique = name if uses[name] == 1 else f"{name}#{sha[:8]}"
            f.write(json.dumps({"id": unique, "schema": schema}, ensure_ascii=False) + "\n")
            manifest.append({"id": unique, "url": url, "sha256": sha})
    (ROOT / "results/corpus_manifest.json").write_text(json.dumps(manifest, indent=0) + "\n")
    counts: dict[str, int] = {}
    for m in manifest:
        key = "/".join(m["id"].split("/")[: 2 if m["id"].startswith("bench") else 1])
        counts[key] = counts.get(key, 0) + 1
    print(len(manifest), counts)


if __name__ == "__main__":
    main()
