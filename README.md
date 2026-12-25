# grammardiff

Constrained-decoding engines turn a JSON Schema into a token mask, so a model can only write matching JSON. Sometimes an engine compiles your schema without an error and still lets invalid JSON through, or blocks valid JSON. grammardiff finds those cases before you deploy.

It drives the real `llguidance`, `xgrammar` and `outlines-core` builds token by token, and compares them with Python `jsonschema`.

```console
$ grammardiff check tests/examples/tags.json --strict
tests/examples/tags.json
  llguidance     REJECTED     Unimplemented keys: ["uniqueItems"]
  xgrammar       SILENT_LOSS  12 valid, 12 invalid tried
      accepts invalid: {"tags":["0","0","hé"]}
      production hazard, SILENT_DROP_DOCUMENTED: ignored by the engine: uniqueItems
  outlines-core  SILENT_LOSS  12 valid, 12 invalid tried
      accepts invalid: {"tags":["0","0","hé"]}
      production hazard, SILENT_DROP_DOCUMENTED: ignored by the engine: uniqueItems
```

## Install

Python 3.11 or later:

```sh
pip install 'grammardiff[engines] @ git+https://github.com/MACVXACE/grammardiff@v1.0.0'
```

## Use

```sh
grammardiff check schemas/ --target all --strict        # generated documents, exit 1 on any finding
grammardiff check app.models:Order                      # a Pydantic model
grammardiff check schemas/ --sarif out.sarif --json     # SARIF 2.1.0 and deterministic JSON
grammardiff diff schema.json '{"tags":["x","x"]}'       # one document on every engine
grammardiff minimize schema.json '{"tags":["x","x"]}' --target xgrammar
grammardiff fuzz --count 200                            # random schemas, prints undocumented losses
```

Exit codes: 0 clean, 1 a finding under `--strict`, 2 bad input or a broken setup. `--strict` also fails on `REJECTED`, `CRASH`, `TIMEOUT` and `UNTESTED`, since the schema was not shown to work. `module:Model` imports that module, so only point it at code you trust.

| Verdict | Meaning |
|---|---|
| `SAFE` | No counterexample found |
| `SILENT_LOSS` | Compiles, but accepts invalid JSON or refuses valid JSON |
| `REJECTED` | Refuses the schema with an error |
| `CRASH`, `TIMEOUT` | Crashed, or passed the time or memory limit |
| `UNTESTED` | No valid or no invalid document could be generated |
| `AGREES` | `diff` only: the engine and the oracle agree on your document |

Each finding also says what kind of problem it is:

| Category | Class | What to do |
|---|---|---|
| production hazard | `SILENT_DROP_DOCUMENTED` | The engine's docs, source or log say it ignores the rule. Change the schema, or validate the output yourself. |
| engine bug | `SILENT_BUG_UNEXPECTED` | Wrong, and nothing documents it. Report it upstream. |
| safe narrowing | `DOCUMENTED_NARROWING` | Output stays valid, but some valid JSON is never produced. Never fails `--strict`. |

"Documented" can mean a code comment that users never see.

### GitHub Action

```yaml
- uses: MACVXACE/grammardiff@v1
  with:
    schemas: schemas/
    sarif: grammardiff.sarif
- uses: github/codeql-action/upload-sarif@v4   # optional, needs `security-events: write`
  if: always()
  with:
    sarif_file: grammardiff.sarif
```

The step fails on a finding. Its `exit-code` output tells a finding (1) from a broken setup (2).

## Results

1,222 public schemas from JSONSchemaBench, SchemaStore, MCP servers and OpenAPI files, with engine defaults:

| | llguidance 1.11.0 | xgrammar 0.2.9 | outlines-core 0.2.14 |
|---|---|---|---|
| Compiled | 83.06% | 98.53% | 70.13% |
| Refused with an error | 207 | 15 | 182 |
| Hit the 10 s or 1.5 GB limit | 0 | 3 | 183 |
| Crashed | 0 | 0 | 0 |
| Accepts invalid JSON, undocumented | 0.0% | 5.66% | 3.97% |
| Accepts invalid JSON, documented | 0.0% | 5.91% | 10.28% |
| Refuses valid JSON, undocumented | 0.2% | 14.62% | 73.82% |
| Refuses valid JSON, documented | 0.4% | 60.69% | 0.47% |
| Median compile | 0.4 ms | 9.0 ms | 189.9 ms |
| 99th percentile compile | 6.1 ms | 3.2 s | over 10 s |

The four loss rows are shares of the compiled schemas that could be tested. One schema can be in several rows.

- llguidance accepted no invalid document. It refuses more schemas up front, which is the safer failure.
- xgrammar compiles nearly everything. By default it documents refusing keys that `properties` does not list. The most common undocumented loss among the shrunk findings is strings with a length bound, which cannot contain escaped characters such as quotes or newlines.
- outlines-core often hits the time limit on large schemas. The 73.82% is mostly one known gap: 553 of its 686 shrunk refusals are extra keys, or values that are not objects, beside `properties` ([#279](https://github.com/dottxt-ai/outlines-core/issues/279)).
- No engine crashed.

Every undocumented loss was re-checked by `study/standalone_check.py`, which uses only the engines' public APIs and two JSON Schema validators. A sample was then shrunk to small schemas and grouped by cause, in `results/findings.json`. Most causes already have an upstream issue or pull request, listed there.

`study/verify_results.py` recomputes the published numbers from the raw records without sharing code with the scripts that made them.

## Browser workbench

<https://macvxace.github.io/grammardiff/> is a static page: check a schema against known problems, browse the conformance matrix, and read the method. It makes no network requests after loading. The schema check there is a lookup, not a live run. On held-out random schemas it flagged 66.7% of llguidance problems, 96.0% for xgrammar and 97.5% for outlines-core.

## Limits

- `SAFE` means no counterexample was found. It is not a proof.
- Engines run with default options. Some losses go away with other settings.
- Accepting invalid JSON means a model could write it, not that it will.
- `format` is treated as an annotation, so a malformed date is not a finding.
- Where the specification is unclear, the oracle abstains. See `SPEC.md`.
- Compile times come from one laptop and will differ on a server.

## Related work

- [maskcheck](https://github.com/alk0x1/maskcheck) also checks token-level soundness and completeness on these engines, with a CI exit code.
- [grammar-conformance](https://github.com/Dera219/grammar-conformance) runs the official JSON Schema test suite across engines.
- [MaskBench](https://github.com/guidance-ai/jsonschemabench/tree/main/maskbench) measures mask speed and correctness on JSONSchemaBench.

grammardiff adds one verdict across engines, shrinking of your own failing schema and document, a split between documented drops and bugs, SARIF output, and the workbench.

## AI assistance

Claude (Anthropic) was used for code, tests and drafting documents in this repository. The study design, the engines and settings tested, and the decision to publish each result are the author's. Every number in this README comes from `results/`, and a test fails if one does not.

## License

MIT
