# Python code style

Applies to every Python component. `make -C <component> lint` enforces it.

## Rules

1. **Object oriented.** Model each concept as a class with one responsibility (a job spec,
   a reader, a writer, a pipeline step). Module-level functions are fine for small pure
   helpers; state and behaviour that belong together live in one class.
2. **Semantic names.** Classes are nouns (`BronzeJob`, `ParquetWriter`), methods are verbs
   that say what they return or do (`load_spec`, `write_batch`, `is_partitioned`). No
   abbreviations except well-known ones (`sql`, `url`, `s3`); no `data`, `info`, `tmp`,
   `do_*`, `handle_*` without an object.
3. **Comments record decisions, not mechanics.** Write a comment only for a *why* the code
   cannot say: a trade-off, a workaround, a spec rule, a known engine bug. Do not narrate
   what the next line does; rename or extract instead. Docstrings are for public classes
   and methods whose contract is not obvious from the signature, kept to one or two lines.
4. **Flat control flow.** At most two levels of nested loops/conditionals inside a method;
   use guard clauses, early returns, comprehensions and extracted methods. Cyclomatic
   complexity ≤ 10 per function (`C901`), cognitive complexity ≤ 12 (flake8 `CCR001`).
5. **No dead code.** No commented-out code (`ERA001`), no unused names.

## Tools

| Tool | Rules | Why |
|---|---|---|
| ruff | `E,W,F,I,B,UP,N,SIM,C90,RET,BLE,PL,ERA,PIE,TRY` | lint + formatter, the main gate |
| flake8 | `flake8-cognitive-complexity` (`CCR001`), `flake8-expression-complexity` (`ECE001`) | nesting and expression smells ruff does not cover |

Shared settings: `max-complexity = 10`, `max-cognitive-complexity = 12`,
`max-expression-complexity = 7`, `max-nested-blocks`(PLR1702) = 3, line length 110.
Exceptions live in the component's `pyproject.toml` / `.flake8` with the reason next to them.

Rust components use `cargo clippy -- -D warnings`, with `pedantic` and its exceptions in
`Cargo.toml [lints.clippy]`. The same naming, comment and nesting rules apply.
