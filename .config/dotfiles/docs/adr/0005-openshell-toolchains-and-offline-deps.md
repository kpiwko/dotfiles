# ADR 0005: OpenShell Base Toolchains and Offline Dependency Staging

Status: Accepted

## Context

Generic multi-repo Python/Node workspaces and `dotfiles` offline test suites require `make`, Python `3.11` & `3.12`, `node`/`npm`, `uv`/`uvx`, and `jq` inside the deny-by-default OpenShell sandbox without widening egress to public package registries or weakening Landlock.

## Decision

- **Base vs. stack child images:** Universal developer/build tools (`make`, `python3.11`, `python3.12` via `/usr/local/bin/python3`, `node`/`npm`, `uv`/`uvx`, `jq`) live in the digest-pinned `opencode-sandbox` base image; heavy language/framework stacks remain optional child images built on top of it and selected via `--profile` in a later slice.
- **Offline dependency staging:** Host-staged architecture-matched `linux/aarch64` caches under `/sandbox/.cache/wheelhouse/<slot>/` and `/sandbox/.cache/npm/<slot>/` consumed via `UV_FIND_LINKS` + `UV_NO_INDEX=1` (and offline npm/pyright cache paths) with zero egress widening and zero registry credentials in `/sandbox`.
- **Global `SANDBOX_ENV` defaults in `sandbox-create`:** `UV_OFFLINE=1`, `UV_PYTHON_DOWNLOADS=never`, `UV_NO_MANAGED_PYTHON=1`, `PYTEST_WORKERS=2`.
- **Resource sizing:** Recommend `--cpu 2 --memory 4Gi` for larger multi-repo/typecheck sandboxes on the 4 vCPU / ~7.4 GiB Lima node while keeping `sandbox-create` defaults at `--cpu 1 --memory 2Gi`.
- **Multi-slice roadmap:**
  - Slice 1 (this ADR + image + `sandbox-create` + live proof).
  - Slice 2: `8Gi` workspace PVC (`workspaceDefaultStorageSize`, `local-path` non-expandable caveat) and `sandbox-sync` nested-slot invariants (`workspace/<repo>`).
  - Slice 3: Optional opt-in read-only forge provider profiles following ADRs `0003`/`0004` (e.g. `gitlab-ro`, `github-ro`).

## Alternatives Rejected

- Opening egress in `sandbox-policy.yaml` to `pypi.org` / `files.pythonhosted.org` / `registry.npmjs.org` / `github.com`.
- In-cluster caching proxy (package-name exfiltration side channel + Lima RAM/disk cost).
- Per-repo custom images.
- Allowing `uv` to download managed Python runtimes or query remote indexes at runtime.
- Copying only `/usr/bin/node` from a builder stage (partial copy breaks shared libs and `npm`).
- Overwriting `/usr/bin/python3` (breaks UBI9 system Python 3.9 / `dnf`).
- Mounting host caches (`~/.cache`) directly into `/sandbox` (violates ADR `0001` isolation boundary).

## Consequences

Positive: deterministic offline runs, fast failure on missing wheels, zero egress expansion, bounded memory/worker concurrency. Negative: host must pre-stage target-arch wheelhouses/npm caches before offline runs; larger base image.

## Security / Verification invariants

- Zero changes to `sandbox-policy.yaml`; `landlock.compatibility: hard_requirement` and `enforcement: enforce` preserved; stays strictly within Landlock `read_only: /usr`.
- `/usr/bin/python3` (3.9) intact; `/usr/local/bin/python3` resolves to `3.12`; `make`, `python3.11`, `node`/`npm`, `uv`/`uvx`, `jq 1.8.2` present and checksum-pinned.
- Negative offline `uv` test fails fast; `curl` to PyPI/npm denied.
- Offline `pytest` and `make check` exit `0` with zero OOMKill at `--cpu 2 --memory 4Gi`.

## References

- ADR 0001, 0002, 0003, 0004
- `.local/bin/sandbox-create`
- `.config/k8s/openshell/opencode/README.md`
- `kpiwko/opencode-sandbox`
