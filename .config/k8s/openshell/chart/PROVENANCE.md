# Vendored OpenShell chart provenance

`helm-chart-0.1.8.tgz` is the unmodified OpenShell Helm chart, vendored so that
rendering and deployment never depend on a registry, repository, or network.

| Field | Value |
| --- | --- |
| Source | `oci://ghcr.io/nvidia/openshell/helm-chart` |
| Version | `0.1.8` |
| Chart `appVersion` | `0.1.8` |
| OCI manifest digest | `sha256:39a56c77b78edd2a5c4ac7e17720b5720e1649e5e9f63743342a53940c01be81` |
| Tarball SHA-256 | `271368019433b7e5c0668757cdd880302a044924eb37077aef82a95d814efd84` |

Reproduced with:

```text
helm pull oci://ghcr.io/nvidia/openshell/helm-chart --version 0.1.8
```

`helm pull` reported the OCI digest above. The tarball SHA-256 is the local file
identity checked by `render.sh` and by the test suite; the OCI digest identifies
the registry artifact and cannot be recomputed from the extracted tarball.

Do not edit bytes inside the tarball. To move to another release, replace the
tarball, update this file, the `CHART_SHA256` value in `render.sh`, the pinned
digest in `render.sh`/`deploy` documentation, and the pin assertions in
`.config/dotfiles/tests/test_openshell_gateway.py` together.
