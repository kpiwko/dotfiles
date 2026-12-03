from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
BIN = ROOT / ".local" / "bin"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--binary",
        action="append",
        default=[],
        help="run only tests owned by the named .local/bin executable; repeatable",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    # binary filter (from tests/conftest.py)
    selected = set(config.getoption("--binary"))
    if selected:
        keep: list[pytest.Item] = []
        drop: list[pytest.Item] = []
        for item in items:
            markers = [m.args[0] for m in item.iter_markers("binary") if m.args]
            if any(marker in selected for marker in markers):
                keep.append(item)
            else:
                drop.append(item)
        items[:] = keep
        config.hook.pytest_deselected(items=drop)

    # live_eval skip (from evals/agent-workflows/tests/conftest.py)
    markexpr = config.option.markexpr or ""
    if "live_eval" in markexpr:
        return
    for item in items:
        if item.get_closest_marker("live_eval"):
            item.add_marker(pytest.mark.skip(reason="live_eval requires -m live_eval"))


@pytest.fixture
def clean_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith(("AI_DEV_", "DEVCLUSTER_", "CF_", "CLOUDFLARE_")) or key in {
            "ENMAAS_KEY",
            "ENMAAS_URL",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "AGENTGATEWAY_API_KEY",
            "OPENAI_API_KEY",
            "UV_WORKING_DIRECTORY",
            "UV_PROJECT_ENVIRONMENT",
            "VERTEX_LOCATION",
            "VERTEX_PROJECT",
        }:
            env.pop(key, None)
    return env


def run_script(path: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy() if env is None else env.copy()
    env.pop("UV_WORKING_DIRECTORY", None)
    return subprocess.run(
        [str(path), *args],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
