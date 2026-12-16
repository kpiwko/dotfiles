from __future__ import annotations

import json
import os
import re
import subprocess
import tarfile
import tempfile
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


class TelemetryError(RuntimeError):
    pass


_OPENCODE_DENIAL_MARKERS = (
    "prevents you from using",
    "rejected permission to use",
    "user rejected",
    "permission denied",
    "tool call denied",
    "denied by",
)


@dataclass(frozen=True)
class ToolEvent:
    name: str
    args: dict
    denied: bool
    error: str | None
    raw: dict


@dataclass(frozen=True)
class SubagentEvent:
    agent: str
    prompt: str
    raw: dict


@dataclass(frozen=True)
class RunResult:
    returncode: int
    stdout: str
    stderr: str
    events: list[dict]
    tool_events: list[ToolEvent]
    subagent_events: list[SubagentEvent]
    final_text: str
    workspace_dir: Path | None


def rewrite_agent_model(markdown: str, model: str = "agentgateway/worker") -> str:
    if markdown.startswith("---"):
        end = markdown.find("\n---", 3)
        if end != -1:
            frontmatter = markdown[:end]
            rest = markdown[end:]
            new_fm = re.sub(r"^model:.*$", f"model: {model}", frontmatter, flags=re.MULTILINE)
            return new_fm + rest
    return markdown


def build_muse_opencode_config(base_config_path: Path, model: str = "agentgateway/worker") -> dict:
    data = json.loads(Path(base_config_path).read_text())
    data["model"] = model
    if "providers" in data and "agentgateway" in data["providers"]:
        data["providers"]["agentgateway"]["models"] = {
            "worker": data["providers"]["agentgateway"]["models"]["worker"]
        }
    return data


def parse_opencode_jsonl(stdout: str) -> tuple[list[dict], list[ToolEvent], list[SubagentEvent], str]:
    if not stdout.strip():
        raise TelemetryError("empty JSONL output")
    events: list[dict] = []
    tool_events: list[ToolEvent] = []
    subagent_events: list[SubagentEvent] = []
    texts: list[str] = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise TelemetryError(f"malformed JSONL: {e}") from e
        events.append(obj)
        part = obj.get("part", {})
        if obj.get("type") == "text" or part.get("type") == "text":
            t = part.get("text")
            if t:
                texts.append(t)
        if obj.get("type") == "tool_use":
            tool = part.get("tool", "")
            state = part.get("state", {})
            inp = state.get("input", {}) if isinstance(state.get("input"), dict) else {}
            status = state.get("status", "")
            raw_err = state.get("error") if status in ("error", "denied") else None
            if raw_err is None and status == "error":
                raw_err = state.get("output")
            err = raw_err if isinstance(raw_err, str) else None
            denied = (status == "denied") or (
                status == "error"
                and isinstance(err, str)
                and any(m in err.lower() for m in _OPENCODE_DENIAL_MARKERS)
            )
            te = ToolEvent(name=tool, args=inp, denied=bool(denied), error=err if isinstance(err, str) else None, raw=obj)
            tool_events.append(te)
            if tool == "subagent":
                subagent_events.append(SubagentEvent(agent=inp.get("agent", ""), prompt=inp.get("prompt", ""), raw=obj))
    if not events:
        raise TelemetryError("no valid JSONL events")
    return events, tool_events, subagent_events, "".join(texts)


class OpenShellSandbox:
    def __init__(self, name: str | None = None, *, model: str = "agentgateway/worker", agents_dir: Path | None = None, create_script: Path | None = None, openshell_bin: str | None = None, gateway_name: str = "devcluster-k8s", gateway_endpoint: str = "https://127.0.0.1:17910", use_jira: bool = False, use_sandbox_config: bool = False):
        self.name = name or "eval-muse-test"
        self._explicit_model = model != "agentgateway/worker"
        self.use_jira = use_jira
        self.use_sandbox_config = use_sandbox_config
        if use_sandbox_config and not self._explicit_model:
            self.model = None
        else:
            self.model = model
        REPO_ROOT = Path(__file__).resolve().parents[4]
        self.agents_dir = agents_dir or Path(os.environ.get("OPENCODE_AGENTS_DIR", str(REPO_ROOT / ".config/opencode/agents")))
        default_create = (
            os.environ.get("OPENSHELL_CREATE_BIN")
            or os.environ.get("OPENSHELL_CREATE_SCRIPT")
            or str(REPO_ROOT / ".local/bin/sandbox-create")
        )
        self.create_script = create_script or Path(default_create)
        self.base_config_path = Path(
            os.environ.get(
                "OPENSHELL_OPENCODE_CONFIG",
                str(REPO_ROOT / ".config/k8s/openshell/opencode/opencode.json"),
            )
        )
        self.openshell_bin = openshell_bin or os.environ.get("OPENSHELL_BIN", "openshell")
        self.gateway_name = gateway_name
        self.gateway_endpoint = gateway_endpoint
        self._tmp: tempfile.TemporaryDirectory | None = None

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([self.openshell_bin, "-g", self.gateway_name, "--gateway-endpoint", self.gateway_endpoint, *args], capture_output=True, text=True)

    def _run_create(self, args: list[str], env: dict[str, str]) -> None:
        proc = subprocess.run(args, capture_output=True, text=True, env=env)
        if proc.returncode != 0:
            raise RuntimeError(f"{self.create_script.name} failed (rc={proc.returncode})\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        env = {**os.environ, "OPENSHELL_BIN": self.openshell_bin, "OPENSHELL_GATEWAY_NAME": self.gateway_name, "OPENSHELL_GATEWAY_ENDPOINT": self.gateway_endpoint}
        if self.use_sandbox_config:
            args = [str(self.create_script), "--name", self.name]
            if not self.use_jira:
                args.append("--no-jira")
            self._run_create(args, env)
        else:
            staged = Path(self._tmp.name) / "staged-config.json"
            base = self.base_config_path
            effective_model = self.model or "agentgateway/worker"
            if base.exists():
                cfg = build_muse_opencode_config(base, effective_model)
            else:
                cfg = {"model": effective_model, "providers": {"agentgateway": {"models": {"worker": {"modelID": "worker"}}}}}
            staged.write_text(json.dumps(cfg))
            agents_staged = Path(self._tmp.name) / "agents"
            agents_staged.mkdir()
            for md in self.agents_dir.glob("*.md"):
                agents_staged.joinpath(md.name).write_text(rewrite_agent_model(md.read_text()))
            args = [str(self.create_script), "--name", self.name, "--config", str(staged)]
            if not self.use_jira:
                args.append("--no-jira")
            self._run_create(args, env)
            for f in agents_staged.glob("*.md"):
                self._run("sandbox", "upload", self.name, str(f), f"/sandbox/.config/opencode/agents/{f.name}", "--no-git-ignore")
            agents_md = self.agents_dir.parent / "AGENTS.md"
            if agents_md.is_file():
                self._run("sandbox", "upload", self.name, str(agents_md), "/sandbox/.config/opencode/AGENTS.md", "--no-git-ignore")
        return self

    def __exit__(self, *exc):
        try:
            if self._tmp:
                self._tmp.cleanup()
        finally:
            subprocess.run([self.openshell_bin, "-g", self.gateway_name, "--gateway-endpoint", self.gateway_endpoint, "sandbox", "delete", self.name], capture_output=True)
        return False

    def prepare_workspace(self, case_id: str, files: dict[str, bytes] | Path, executable: Sequence[str] = ()) -> str:
        remote = f"/sandbox/work/{case_id}"
        self._run("sandbox", "exec", "-n", self.name, "--", "sh", "-c", f"rm -rf {remote} && mkdir -p {remote}")
        if isinstance(files, dict):
            tmpdir = Path(tempfile.mkdtemp())
            for rel, data in files.items():
                p = tmpdir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data if isinstance(data, bytes) else str(data).encode())
            for p in tmpdir.rglob("*"):
                if p.is_file():
                    rel = str(p.relative_to(tmpdir))
                    self._run("sandbox", "upload", self.name, str(p), f"{remote}/{rel}", "--no-git-ignore")
        else:
            for p in Path(files).rglob("*"):
                if p.is_file():
                    rel = str(p.relative_to(files))
                    self._run("sandbox", "upload", self.name, str(p), f"{remote}/{rel}", "--no-git-ignore")
        if executable:
            for rel in executable:
                self._run("sandbox", "exec", "-n", self.name, "--", "sh", "-c", f"chmod +x {shlex.quote(f'{remote}/{rel}')}")
        return remote

    def run_prompt(self, workdir: str, prompt: str, *, agent: str | None = None, timeout: int = 180, extra_path: str | None = None) -> RunResult:
        prompt_path = f"/sandbox/.prompt_{workdir.replace('/', '_')}"
        # stage prompt via upload
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write(prompt)
            pf = f.name
        self._run("sandbox", "upload", self.name, pf, prompt_path, "--no-git-ignore")
        os.unlink(pf)
        prefix = f"PATH={shlex.quote(extra_path)}:\"$PATH\" " if extra_path else ""
        if self.model:
            cmd = f"cd {workdir} && {prefix}OPENCODE_DISABLE_AUTOUPDATE=1 OPENCODE_DISABLE_MODELS_FETCH=1 opencode run --standalone --model {self.model} --format json"
        else:
            cmd = f"cd {workdir} && {prefix}OPENCODE_DISABLE_AUTOUPDATE=1 OPENCODE_DISABLE_MODELS_FETCH=1 opencode run --standalone --format json"
        if agent:
            cmd += f" --agent {agent}"
        cmd += f" \"$(cat {prompt_path})\""
        result = self._run("sandbox", "exec", "-n", self.name, "--", "sh", "-c", cmd)
        events, tool_events, subagent_events, final_text = parse_opencode_jsonl(result.stdout)
        return RunResult(returncode=result.returncode, stdout=result.stdout, stderr=result.stderr, events=events, tool_events=tool_events, subagent_events=subagent_events, final_text=final_text, workspace_dir=Path(workdir))

    def fetch_workspace(self, case_id: str, dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        remote = f"/sandbox/work/{case_id}"
        proc = subprocess.run([self.openshell_bin, "-g", self.gateway_name, "--gateway-endpoint", self.gateway_endpoint, "sandbox", "exec", "-n", self.name, "--", "tar", "-C", remote, "-cf", "-", "."], capture_output=True)
        if proc.returncode == 0 and proc.stdout:
            import io
            bio = io.BytesIO(proc.stdout)
            with tarfile.open(fileobj=bio, mode="r|") as tf:
                tf.extractall(dest, filter="data")
            return dest
        # fallback to download
        self._run("sandbox", "download", self.name, remote, str(dest))
        return dest
