# grammardiff specification

## What is compared

For a schema S, an engine E and a JSON text w:

* **Engine verdict.** E compiles S with its default options. w is driven two ways: its canonical `cl100k_base` BPE tokens then EOS, each checked against E's token mask *and* consumed; and one token per byte, consume only.
* **Oracle verdict.** Python `jsonschema`, with the overrides listed below.

| Finding | Condition |
|---|---|
| false accept | the masked BPE path accepts w, and the oracle says w is invalid |
| false reject | both paths refuse every spelling of w that we try, and the oracle says w is valid |
| tokenization-dependent | the two paths disagree; reported separately, never as either of the above |

The two conditions are deliberately asymmetric. An accept through the real mask is proof that a model can emit the text. A reject is only claimed when no spelling or tokenization we try gets through.

*Spellings tried* are the ones standard serializers emit for the same value: the given key order, compact and with spaces, integral floats also as integers, and non-ASCII text both raw and escaped. If all of those are refused, a depth-first search tries every key order at every level, cutting a branch as soon as the engine refuses its prefix. The search stops after 4,000 steps and then reports *undecided*, which is counted and never a finding. The same happens when a compile with relaxed options passes the time limit. A value refused in all of these can still be reachable through an unusual spelling: llguidance 1.11.0 refuses `0.5` under `multipleOf: 0.25` but accepts `0.50`.

## Oracle rules (each one abstains rather than guesses)

1. A text is *invalid* only if it is invalid under the schema's declared draft **and** Draft 2020-12, with `format` treated as an annotation.
2. A text is *valid* only if it is valid under both, with `format` asserted.
3. Anything else is *ambiguous*, is counted, and never produces a finding.
4. `multipleOf` is evaluated in exact decimal arithmetic (binary floats make `0.3` a non-multiple of `0.1`).
5. An empty `patternProperties` key is spelled `(?:)`, because jsonschema 4.26 forgets it when applying `additionalProperties`.
6. `pattern` and `patternProperties` abstain when Python `re` and ECMA-262 could differ: ASCII and Unicode character classes disagree, the regex does not compile, or the string ends in a newline.
7. Remote `$ref`s are never fetched; such schemas are excluded.

## Classification

| Class | Meaning |
|---|---|
| `EXPLICIT_UNSUPPORTED` | the engine returned an error: fail-closed, safe |
| `DOCUMENTED_NARROWING` | the engine documents refusing this valid text (property order, `strict_mode`) |
| `SILENT_DROP_DOCUMENTED` | docs, source or a runtime warning say the keyword is ignored, but compilation succeeds |
| `SILENT_BUG_UNEXPECTED` | wrong verdict where the engine claims support, or a native crash or panic |
| `COMPILE_TIMEOUT_OR_BLOWUP` | the compile exceeded the time or memory budget |

Only `SILENT_BUG_UNEXPECTED` is a claim against an engine. The documented classes are still hazards for whoever ships the schema, so `check --strict` fails on `SILENT_DROP_DOCUMENTED` too. It does not fail on `DOCUMENTED_NARROWING`, where the output stays valid.

For xgrammar, a refused text is first retried with `any_order=True, strict_mode=False`. If that accepts it, the refusal is the documented effect of the defaults.

## Independent re-check

`study/standalone_check.py` contains no grammardiff code. It drives each engine's public API directly and re-tests every `SILENT_BUG_UNEXPECTED` finding from the census, the fuzz campaign and the minimizer. Both Python `jsonschema` and Rust `jsonschema-rs` must agree with the claim. Results are in `results/raw/reverify.*.jsonl`.

`study/minimize_findings.py` shrinks a size-ordered sample of the findings, up to six per kind of violation. Some large ones stop at a time limit before they are fully minimal. They are still valid findings. `study/root_causes.py` groups them by cause and names the upstream issue or pull request, where one was found.

## Pre-mortem

| # | How this project could be wrong | Guard |
|---|---|---|
| 1 | BPE boundaries invent rejects | byte path must also refuse; tests re-cut each text 40 random ways and need one answer |
| 2 | EOS mishandled (outlines-core offers EOS but cannot advance on it) | per-engine EOS rule, checked by 50 calibration schemas |
| 3 | Native abort kills the fuzzer | one subprocess per engine; signals recorded; tested with SIGSEGV |
| 4 | Compile hangs | hard kill from the parent; tested with SIGSTOP |
| 5 | Memory growth takes down the machine | parent polls resident memory and kills over the cap |
| 6 | Draft-07 vs 2020-12 semantics | both drafts must agree, otherwise ambiguous |
| 7 | The oracle itself is wrong | a second validator re-checks every bug-class finding |
| 8 | Generated "invalid" witness is really valid, or the reverse | every witness is judged by the oracle; the generator's intent is ignored |
| 9 | Property order or whitespace reported as a bug | all spellings tried; documented narrowing has its own class |
| 10 | SARIF drifts from the standard | validated against the vendored official schema in tests |
| 11 | Overclaiming (novelty, "0-day") | upstream issue lookup per finding; prior tools named in the README |
