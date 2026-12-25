# Changelog

## 1.0.0 (2026-12-25)

First release.

**Command line**
- `check`, `diff`, `fuzz` and `minimize` for llguidance 1.11.0, xgrammar 0.2.9 and outlines-core 0.2.14.
- Exit code 0 is clean, 1 is a finding under `--strict`, 2 is bad input or a broken setup.
- Deterministic JSON, and SARIF 2.1.0 checked against the official schema.
- A GitHub Action that builds its own environment.

**Study**
- 1,222 public schemas and 1,500 random schemas on each engine. No engine crashed.
- 8,372 bug claims re-checked by a script that uses only the engines' public APIs and two JSON Schema validators. All were confirmed. 1,667 of them are shrunk versions of others.
- 29 causes. 27 match an existing upstream issue or pull request.
- 250 published values recomputed from the raw records, with no mismatch.

**Workbench**
- A static page with a schema lookup, the conformance matrix and the method: <https://macvxace.github.io/grammardiff/>

**Known limits**
- `SAFE` means no counterexample was found. It is not a proof.
- The page's schema check is a lookup of known problems, not a live run. On held-out random schemas it flagged 66.7% of llguidance problems, 96.0% for xgrammar and 97.5% for outlines-core.
- Compile times come from one laptop.
