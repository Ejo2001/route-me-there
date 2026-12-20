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


def test_a_development_database_gains_the_identity_reference_and_the_save_counter(tmp_path):
    """A table made by an earlier build of 0022 gets `acting_ref` and `revision` at startup; its acting identity has no
    reference yet, so it fails closed until an admin picks it again."""
    import sqlalchemy as sa

    from app.db.schema_sync import apply_0022

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'dev.db'}")
    with engine.begin() as conn:
        for table in ("users", "api_keys", "request_logs"):
            conn.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql(
            "CREATE TABLE emulation_settings (id INTEGER PRIMARY KEY, kind VARCHAR(32) NOT NULL, enabled BOOLEAN NOT NULL, bind_host VARCHAR(64) NOT NULL,"
            " port INTEGER NOT NULL, allow_cidrs JSON NOT NULL, auth_mode VARCHAR(16) NOT NULL, acting_kind VARCHAR(8), acting_user_id INTEGER,"
            " acting_api_key_id INTEGER, options JSON, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        )
        conn.exec_driver_sql(
            "INSERT INTO emulation_settings (kind, enabled, bind_host, port, allow_cidrs, auth_mode, acting_kind, acting_user_id, created_at, updated_at)"
            " VALUES ('wyoming', 1, '0.0.0.0', 10300, '[\"10.0.0.5/32\"]', 'none', 'user', 1, '2026-12-18 10:00:00', '2026-12-18 10:00:00')"
        )
        apply_0022(conn)
        apply_0022(conn)  # idempotent
        row = conn.execute(sa.text("SELECT * FROM emulation_settings")).mappings().one()
    engine.dispose()
    assert row["revision"] == 0 and row["acting_ref"] is None

    class Row:
        pass

    stored = Row()
    for name, value in row.items():
        setattr(stored, name, value)
    stored.allow_cidrs = ["10.0.0.5/32"]
    assert config_from_row("wyoming", stored).identity_missing is True


def test_every_code_a_speech_session_may_be_stopped_with_is_listed():
    """`detail.stopped` comes from a Stop's code, a refusal code or RMT's own ending of a connection; each must be in
    STOP_CODES, which the Logs page has a sentence for (frontend/src/test/logs-page.test.tsx checks that side)."""
    from app.services.emulation.wyoming_server import CUT_SHORT, STOP_CODES

    tree = ast.parse((EMULATION / "wyoming_server.py").read_text(encoding="utf-8"))

    def constants(node) -> set[str]:
        return {n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}

    found: set[str] = set(CUT_SHORT)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Stop" and len(node.args) > 1:
            found |= constants(node.args[1])
        elif isinstance(node, ast.Assign) and any(getattr(t, "attr", "") == "stopped" for t in node.targets):
            if isinstance(node.value, ast.Tuple) and len(node.value.elts) == 2:
                found |= constants(node.value.elts[1])
        elif isinstance(node, ast.FunctionDef) and node.name == "_refusal_code":
            found |= {c for r in ast.walk(node) if isinstance(r, ast.Return) for c in constants(r)}
    assert found == set(STOP_CODES), (found - STOP_CODES, STOP_CODES - found)


def test_the_home_assistant_guide_answers_what_a_real_setup_ran_into():
    """Found with Home Assistant 2026.12.2 against this branch: each gets a troubleshooting entry, kept from rotting."""
    guide = (BACKEND.parent / "docs" / "HOME_ASSISTANT.md").read_text(encoding="utf-8")
    troubleshooting = guide[guide.index("## Troubleshooting"):guide.index("## Security notes")]
    entries = {entry.split("**", 2)[1]: entry for entry in troubleshooting.split("\n\n") if entry.startswith("**")}
    expected = {
        "port 0": ("Wyoming form", "10300"),  # HA's Wyoming form starts at port 0
        "Unexpected error": ("401", "key", "Last rejected"),  # HA's only word for a refused key
        "Model downloading failed": ("suggestions", "visible to Home Assistant"),  # HA mixes in models of its own
        "same host": ("bridge gateway", "Last rejected", "Allow this address"),  # HA in Docker next to RMT
        "one entity": ("speech to text", "text to speech", "advertised"),  # no backend of the other kind
        "firewall": ("VLAN", "tcpdump"),  # dropped silently between networks
    }
    for topic, words in expected.items():
        found = [entry for title, entry in entries.items() if topic.lower() in title.lower()]
        assert len(found) == 1, f"no single troubleshooting entry about {topic!r}: {list(entries)}"
        for word in words:
            assert word in found[0], (topic, word)
