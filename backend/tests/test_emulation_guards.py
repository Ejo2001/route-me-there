"""Static guards for the emulated providers (in the style of test_security_hardening.py): every emulation off by
default, the Wyoming stream read only by its bounded reader, no request header or key in a log line, and the
protocol clients used by the tests kept out of the runtime image."""
from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

from app.services.emulation.config import EMULATIONS, config_from_row

BACKEND = Path(__file__).resolve().parents[1]
EMULATION = BACKEND / "app" / "services" / "emulation"
# Test-only protocol clients, pinned at the versions Home Assistant 2026.12.2 pins.
DEV_ONLY = {"ollama": "0.6.2", "wyoming": "1.11.0"}


def test_every_emulation_is_off_until_an_admin_turns_it_on():
    for kind in EMULATIONS:
        config = config_from_row(kind, None)
        assert config.enabled is False and config.allow_cidrs == () and config.acting_kind is None, kind
    source = (BACKEND / "app" / "db" / "schema_sync.py").read_text(encoding="utf-8")
    assert 'sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false())' in source


def test_only_the_bounded_reader_reads_a_wyoming_stream():
    """`readexactly` / `readline` take a length or a line from the peer: only wyoming_codec.read_event, which caps both."""
    for path in EMULATION.glob("*.py"):
        if path.name == "wyoming_codec.py":
            continue
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"\.(readexactly|readline|readuntil|read)\(", source), path.name


def test_no_request_header_or_key_reaches_a_log_line():
    for path in EMULATION.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("debug", "info", "warning", "error", "exception"):
                if getattr(node.func.value, "id", "") != "log":
                    continue
                text = ast.unparse(node).lower()
                for word in ("header", "authorization", "token", "raw_key", "bearer", "api_key"):
                    assert word not in text, f"{path.name}:{node.lineno} logs {word}"


def test_protocol_clients_are_test_dependencies_only():
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))
    runtime = {re.split(r"[=<>\[]", d)[0].lower() for d in project["project"]["dependencies"]}
    dev = {re.split(r"==", d)[0].lower(): d.split("==")[1] for d in project["dependency-groups"]["dev"]}
    for name, version in DEV_ONLY.items():
        assert name not in runtime, name
        assert dev.get(name) == version, name
    lock = (BACKEND / "uv.lock").read_text(encoding="utf-8")
    for name, version in DEV_ONLY.items():
        assert f'name = "{name}"\nversion = "{version}"' in lock, name
