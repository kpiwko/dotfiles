---
name: code-quality
description: Language-agnostic formatting, linting, maintainability, and data modeling guidance.
---

# Code quality

Apply these principles to every language and repository. Detect the project's actual
runtime, package manager, formatter, linter, and test command before making changes;
never assume Python tooling.

## Universal data modeling principles

- Treat external input, API responses, telemetry, and persisted records as schemas,
  not anonymous nested mappings.
- Prefer named models appropriate to the language (`dataclass`/`TypedDict`, TypeScript
  types or schemas, Go structs, Rust structs/enums, or validated shell variables).
- Validate required fields, types, bounds, and unknown-field policy at boundaries.
- Keep transformations explicit and shallow; avoid deep anonymous access such as
  `payload["a"]["b"]["c"]` and opaque tuple/index conventions.
- Document unavoidable schema assumptions and preserve source context in errors.
- Redact secrets, credentials, tokens, and personal data before logs, artifacts, or
  telemetry leave the process.

## Tooling detection matrix

| Language | Detect | Format | Lint/type checks | Tests |
| --- | --- | --- | --- | --- |
| Python | `pyproject.toml`, `uv.lock`, `requirements*.txt` | `ruff format` (or configured formatter) | `ruff check`, configured mypy/pyright | `pytest` or project command |
| TypeScript/JavaScript | `package.json`, `tsconfig.json`, lockfile | configured Prettier/Biome | ESLint/Biome, `tsc --noEmit` | package `test` script |
| Go | `go.mod` | `gofmt`/`goimports` | `go vet`, configured staticcheck | `go test ./...` |
| Rust | `Cargo.toml` | `cargo fmt --check` | `cargo clippy -- -D warnings` | `cargo test` |
| Shell | `.sh`, shell shebang, shell config | configured shfmt | `shellcheck` | project scripts or targeted execution |

Use repository-local configuration and lockfiles. If a tool is unavailable, report it
rather than silently substituting an incompatible command.

## Universal checklist

### Worker

- [ ] Detect the language, package manager, formatter, linter, type checker, and tests.
- [ ] Format only changed files with the repository's configured formatter.
- [ ] Run deterministic lint/type checks and relevant tests.
- [ ] Model external data with named types and validate boundary inputs.
- [ ] Add parsing, validation, and failure-path tests where applicable.
- [ ] Keep optional services from preventing deterministic checks.
- [ ] Never upload unredacted secrets, credentials, tokens, or personal data.

### Reviewer

- [ ] Verify formatter, lint, type-check, and test results rather than intent.
- [ ] Search for deep anonymous access, magic indexes, and opaque tuple conventions.
- [ ] Check that external schemas have named models or clear boundary documentation.
- [ ] Confirm error handling preserves useful context without leaking sensitive data.
- [ ] Confirm logs, artifacts, and telemetry are redacted.
- [ ] Confirm generated files and dependency changes are intentional and reproducible.
