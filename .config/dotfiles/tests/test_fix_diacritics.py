from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from conftest import BIN, ROOT

pytestmark = pytest.mark.binary("fix-diacritics")

SCRIPT = BIN / "fix-diacritics"
DEFAULT_MODELS = ["worker", "spade", "reviewer"]


class MockHandler(BaseHTTPRequestHandler):
    """Generic handler configured per-test via class attributes."""
    # list of (status, body_dict_or_str)
    responses: list[tuple[int, dict | str]] = []
    requests: list[dict] = []
    request_index: int = 0

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(body) if body else {}
        except Exception:
            payload = {}
        # record
        self.__class__.requests.append({
            "path": self.path,
            "headers": dict(self.headers),
            "body": body,
            "payload": payload,
        })
        idx = self.__class__.request_index
        self.__class__.request_index += 1
        if idx < len(self.__class__.responses):
            status, resp = self.__class__.responses[idx]
        else:
            status, resp = 500, {"error": "no mock response"}
        if isinstance(resp, dict):
            data = json.dumps(resp).encode()
        else:
            data = resp.encode() if isinstance(resp, str) else resp
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        pass


def start_server(responses):
    MockHandler.responses = responses
    MockHandler.requests = []
    MockHandler.request_index = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server


def make_env(clean_env, server, tmp_path, api_key="test-api-key-123", extra=None):
    port = server.server_address[1]
    env = clean_env.copy()
    env["AGENTGATEWAY_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
    env["AGENTGATEWAY_API_KEY"] = api_key
    # stub security that fails if called unexpectedly
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    sec = stubs / "security"
    sec.write_text('#!/bin/sh\necho "unexpected security call: $*" >&2; exit 1\n')
    sec.chmod(0o755)
    env["PATH"] = f"{stubs}{os.pathsep}{env.get('PATH','')}"
    if extra:
        env.update(extra)
    return env


def run(script_input, env):
    return subprocess.run([str(SCRIPT)], input=script_input, text=True, capture_output=True, env=env)


# ---- tests ----

def test_executable_and_zsh_syntax():
    assert os.access(SCRIPT, os.X_OK)
    assert os.stat(SCRIPT).st_mode & 0o100 == 0o100
    content = SCRIPT.read_text()
    assert content.startswith("#!/usr/bin/env zsh")
    result = subprocess.run(["zsh", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "omlx-" not in content
    assert "sk-" not in content
    assert not re.search(r"[0-9a-f]{64}", content)


def test_default_models_exist_in_agentgateway_config():
    data = yaml.safe_load((ROOT / ".config/k8s/base/agentgateway.yaml").read_text())
    virtual = {m["name"] for m in data["llm"]["virtualModels"]}
    for m in DEFAULT_MODELS:
        assert m in virtual, f"{m} not in virtualModels"
    assert "illusionist" not in DEFAULT_MODELS


def test_empty_input_exits_zero_without_calling_gateway(tmp_path, clean_env):
    responses = [(200, {"choices": [{"message": {"content": "should not be called"}}]})]
    server = start_server(responses)
    try:
        env = make_env(clean_env, server, tmp_path)
        result = run("", env)
        assert result.returncode == 0
        assert result.stdout == ""
        assert len(MockHandler.requests) == 0
    finally:
        server.shutdown()


def test_missing_api_key_fails_clearly(tmp_path, clean_env):
    server = start_server([])
    try:
        env = clean_env.copy()
        port = server.server_address[1]
        env["AGENTGATEWAY_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
        env.pop("AGENTGATEWAY_API_KEY", None)
        stubs = tmp_path / "stubs"
        stubs.mkdir(exist_ok=True)
        sec = stubs / "security"
        sec.write_text('#!/bin/sh\nexit 1\n')
        sec.chmod(0o755)
        env["PATH"] = f"{stubs}{os.pathsep}{env.get('PATH','')}"
        result = run("ahoj", env)
        assert result.returncode != 0
        assert "AGENTGATEWAY_API_KEY" in result.stderr
        assert len(MockHandler.requests) == 0
    finally:
        server.shutdown()


def test_keychain_lookup_via_security_stub(tmp_path, clean_env):
    server = start_server([(200, {"choices": [{"message": {"content": "Opravený text."}}]})])
    try:
        env = clean_env.copy()
        port = server.server_address[1]
        env["AGENTGATEWAY_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
        env.pop("AGENTGATEWAY_API_KEY", None)
        stubs = tmp_path / "stubs"
        stubs.mkdir(exist_ok=True)
        log = tmp_path / "sec.log"
        sec = stubs / "security"
        sec.write_text(
            f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\n'
            'if [ "$1" = "find-generic-password" ] && [ "$2" = "-s" ] && [ "$3" = "agentgateway-api-key" ] && [ "$4" = "-w" ]; then\n'
            '  printf "stub-keychain-token"\nelse\n  exit 1\nfi\n'
        )
        sec.chmod(0o755)
        env["PATH"] = f"{stubs}{os.pathsep}{env.get('PATH','')}"
        result = run("ahoj", env)
        assert result.returncode == 0
        assert result.stdout == "Opravený text."
        assert len(MockHandler.requests) == 1
        assert MockHandler.requests[0]["headers"].get("Authorization") == "Bearer stub-keychain-token"
    finally:
        server.shutdown()


def test_primary_model_request_contract_and_trailing_slash(tmp_path, clean_env):
    server = start_server([(200, {"choices": [{"message": {"content": "Opravený výstup."}}]})])
    try:
        env = clean_env.copy()
        port = server.server_address[1]
        env["AGENTGATEWAY_BASE_URL"] = f"http://127.0.0.1:{port}/v1/"
        env["AGENTGATEWAY_API_KEY"] = "test-key-xyz"
        stubs = tmp_path / "stubs"
        stubs.mkdir(exist_ok=True)
        sec = stubs / "security"
        sec.write_text('#!/bin/sh\nexit 1\n')
        sec.chmod(0o755)
        env["PATH"] = f"{stubs}{os.pathsep}{env.get('PATH','')}"
        result = run("Test input.", env)
        assert result.returncode == 0
        assert result.stdout == "Opravený výstup."
        # no extra trailing newline
        assert not result.stdout.endswith("\n")
        assert len(MockHandler.requests) == 1
        req = MockHandler.requests[0]
        assert req["path"] == "/v1/chat/completions"
        assert "//" not in req["path"]
        payload = req["payload"]
        assert payload["model"] == "worker"
        assert payload["stream"] is False
        assert payload["max_tokens"] == 4096
        assert "temperature" not in payload
        content = payload["messages"][0]["content"]
        assert "diakritiku" in content.lower() or "diakritik" in content.lower()
        assert "interpunkc" in content.lower()
        assert "<text>" in content
        assert "Test input." in content
        assert req["headers"].get("Authorization") == "Bearer test-key-xyz"
    finally:
        server.shutdown()


def test_strips_wrapper_text_tags_preserving_indentation(tmp_path, clean_env):
    for content_val, expected in [
        ("<text>\n  Odsazený text.\n\nDruhý odstavec.\n</text>", "  Odsazený text.\n\nDruhý odstavec."),
        ("<text>Krátký text.</text>", "Krátký text."),
    ]:
        server = start_server([(200, {"choices": [{"message": {"content": content_val}}]})])
        try:
            env = make_env(clean_env, server, tmp_path)
            result = run("ahoj", env)
            assert result.returncode == 0
            assert result.stdout == expected, f"failed for {content_val!r}: got {result.stdout!r}"
        finally:
            server.shutdown()


def test_fallback_chain_on_http_error_and_empty_content(tmp_path, clean_env):
    responses = [
        (502, {"error": "bad gateway"}),
        (200, {"choices": [{"message": {"content": ""}}]}),
        (200, {"choices": [{"message": {"content": "Final output."}}]}),
    ]
    server = start_server(responses)
    try:
        env = make_env(clean_env, server, tmp_path, api_key="secret-key-abc")
        result = run("test input", env)
        assert result.returncode == 0
        assert result.stdout == "Final output."
        models = [r["payload"]["model"] for r in MockHandler.requests]
        assert models == ["worker", "spade", "reviewer"]
        assert "secret-key-abc" not in result.stderr
        assert "secret-key-abc" not in result.stdout
        # stderr mentions failed attempts
        assert "worker" in result.stderr or "spade" in result.stderr
    finally:
        server.shutdown()


def test_all_models_fail_exits_nonzero_without_leaking_key(tmp_path, clean_env):
    responses = [
        (500, {"error": "fail"}),
        (500, {"error": "fail"}),
    ]
    server = start_server(responses)
    try:
        env = make_env(clean_env, server, tmp_path, api_key="super-secret-key-999")
        env["FIX_DIACRITICS_MODELS"] = "m1 m2"
        result = run("ahoj", env)
        assert result.returncode != 0
        assert len(MockHandler.requests) == 2
        assert "super-secret-key-999" not in result.stdout
        assert "super-secret-key-999" not in result.stderr
    finally:
        server.shutdown()
