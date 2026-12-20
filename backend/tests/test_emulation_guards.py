"""Static guards for the emulated providers (in the style of test_security_hardening.py): every emulation off by
default, the Wyoming stream read only by its bounded reader, no request header, key or account field in a log line,
and the protocol clients used by the tests kept out of the runtime image."""
from __future__ import annotations

import ast
import re
import tomllib
from collections.abc import Iterable, Iterator
from pathlib import Path

from app.db.models import ApiKey, User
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


# What no emulation log line may show of the account a request runs as: every field of its ApiKey or User (and
# ClientIdentity's shortcuts to them) but the ids, which are the references ("key #3", "user #7": access.log_ref), and
# a refusal's texts (`message`, `detail`), which are /v1's and name the user.
IDENTITY_FIELDS = {
    name for name in {*ApiKey.__table__.columns.keys(), *User.__table__.columns.keys(), "api_key_name", "username"}
    if name != "id" and not name.endswith("_id")
} | {"message", "detail"}
# Attribute names CodeQL's py/clear-text-logging-sensitive-data takes for a password or a secret (SensitiveDataHeuristics
# in github/codeql): such a value may reach a log line only through its `.id`, which CodeQL does not taint.
CODEQL_SENSITIVE = re.compile(r"pass(wd|word|code|.?phrase)|auth(entication|ori[sz]ation)?.?key|oauth|api.?(key|tok)|secret|confidential", re.I)
LOG_LEVELS = ("debug", "info", "warning", "error", "exception", "critical")
# Calls outside the package whose result carries their arguments (a string built from them); any other call's result
# is new data, and a method's result carries its receiver (`text.strip()`).
STRING_BUILDERS = {"str", "repr", "format", "join"}


def _callee(call: ast.Call) -> str:
    return getattr(call.func, "id", None) or getattr(call.func, "attr", "")


def _is_log(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id == "print"
    return isinstance(func, ast.Attribute) and func.attr in LOG_LEVELS and getattr(func.value, "id", "") == "log"


def _positional(fn) -> list[str]:
    names = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
    return names[1:] if names[:1] == ["self"] else names


def _bound(call: ast.Call, fn, param: str) -> list[ast.expr]:
    """The argument `call` passes for `fn`'s parameter `param`."""
    return [arg for arg, name in zip(call.args, _positional(fn)) if name == param] + [k.value for k in call.keywords if k.arg == param]


def _assignments(fn) -> dict[str, list[ast.expr]]:
    out: dict[str, list[ast.expr]] = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            for name in ast.walk(target):
                if isinstance(name, ast.Name):
                    out.setdefault(name.id, []).append(value)
    return out


class LogFlow:
    """What reaches a log line, read from the source of a package, in the way CodeQL's taint tracking follows values:
    the arguments of each `log.<level>()` (or print) and those a package function hands on to a parameter that reaches
    one (`_log_refusal(kind, ip, reason)`); through a local name, its assignments (`message = exc.message`); through a
    package function, what it returns (`_who(identity)`). `x.name` carries that attribute, not the rest of `x`, so
    `identity.api_key.id` carries an id. Calls resolve by name, so a method of another class with the same name counts
    too: more is checked, never less."""

    def __init__(self, trees: Iterable[tuple[str, ast.Module]]):
        self.defs: dict[str, list] = {}
        self.where: dict[int, str] = {}
        for module, tree in trees:
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.defs.setdefault(node.name, []).append(node)
                    self.where[id(node)] = module
        self.logged: dict[int, set[str]] = {id(fn): set() for fn in self.functions()}  # parameters that reach a log line
        changed = True
        while changed:
            changed = False
            for fn in self.functions():
                params = {*_positional(fn), *(a.arg for a in fn.args.kwonlyargs)}
                found = {name for arg in self.sinks(fn) for kind, name in self.flow(fn, arg, set(), ()) if kind == "name"} & params
                if not found <= self.logged[id(fn)]:
                    self.logged[id(fn)] |= found
                    changed = True

    def functions(self) -> list:
        return [fn for defs in self.defs.values() for fn in defs]

    def sinks(self, fn) -> list[ast.expr]:
        out: list[ast.expr] = []
        for call in (node for node in ast.walk(fn) if isinstance(node, ast.Call)):
            if _is_log(call):
                out += [*call.args, *(k.value for k in call.keywords)]
                continue
            for callee in self.defs.get(_callee(call), ()):
                out += [arg for param in self.logged[id(callee)] for arg in _bound(call, callee, param)]
        return out

    def flow(self, fn, expr: ast.AST, seen: set, inlined: tuple) -> Iterator[tuple[str, str]]:
        """("attr", name) for each attribute `expr`'s value may come from, ("name", name) for each local name of `fn`."""
        if isinstance(expr, ast.Attribute):
            yield "attr", expr.attr
            return
        if isinstance(expr, ast.Name):
            yield "name", expr.id
            if (id(fn), expr.id) not in seen:
                seen.add((id(fn), expr.id))
                for value in _assignments(fn).get(expr.id, ()):
                    yield from self.flow(fn, value, seen, inlined)
            return
        if isinstance(expr, ast.Call):
            callees = [callee for callee in self.defs.get(_callee(expr), ()) if id(callee) not in inlined]
            for callee in callees:
                for ret in (node.value for node in ast.walk(callee) if isinstance(node, ast.Return) and node.value is not None):
                    for kind, name in self.flow(callee, ret, seen, (*inlined, id(callee))):
                        if kind == "attr":
                            yield kind, name
                        for arg in _bound(expr, callee, name) if kind == "name" else ():
                            yield from self.flow(fn, arg, seen, inlined)
            if not callees and isinstance(expr.func, ast.Attribute):
                yield from self.flow(fn, expr.func.value, seen, inlined)
            if not callees and _callee(expr) in STRING_BUILDERS:
                for arg in (*expr.args, *(k.value for k in expr.keywords)):
                    yield from self.flow(fn, arg, seen, inlined)
            return
        if isinstance(expr, ast.Compare):
            return  # a bool
        if isinstance(expr, ast.IfExp):
            children = [expr.body, expr.orelse]
        elif isinstance(expr, ast.Subscript):
            children = [expr.value]
        else:
            children = list(ast.iter_child_nodes(expr))
        for child in children:
            yield from self.flow(fn, child, seen, inlined)

    def leaks(self) -> set[str]:
        return {
            f"{self.where[id(fn)]}:{arg.lineno} logs .{name}"
            for fn in self.functions() for arg in self.sinks(fn) for kind, name in self.flow(fn, arg, set(), ())
            if kind == "attr" and (name in IDENTITY_FIELDS or CODEQL_SENSITIVE.search(name))
        }


def test_a_log_line_names_a_key_or_user_by_its_id_only():
    """No log line of an emulation shows a key or a field of the account it runs as (CodeQL's clear-text logging
    alerts on wyoming_server's "no model is available to the API key 'x'"): only "key #3" / "user #7" and a reason
    code. Followed through helpers, which CodeQL does not always see (`self.server.manager.refused_request(...)`)."""
    package = [(path.name, ast.parse(path.read_text(encoding="utf-8"))) for path in sorted(EMULATION.glob("*.py"))]
    assert LogFlow(package).leaks() == set()
    # the guard itself still finds each way a name once reached the log
    leaky = ast.parse('''
def _who(identity):
    return f"the API key '{identity.api_key_name}'" if identity.api_key is not None else f"the user '{identity.username}'"
def no_model(identity):
    log.info("no model is available to %s", _who(identity))
def refused(exc):
    message = exc.message
    log.info("refused for the identity it acts as: %s", message)
class Manager:
    def _log_refusal(self, kind, ip, reason):
        log.info("%s refused %s: %s", kind, ip, reason)
    def refused_request(self, kind, host, reason, ref=None):
        self._log_refusal(kind, host, f"HTTP 403, {reason}" + (f", {ref}" if ref else ""))
def model_for(identity, manager, exc):
    manager.refused_request("ollama", identity.client_ip, f"not in the allowed models of {identity.user.name}")
    manager.refused_request("ollama", identity.client_ip, exc.detail)
    manager.refused_request("ollama", identity.client_ip, "refused", ref=f"key #{identity.api_key_id}")
    log.info("refused for key #%s (%s)", identity.api_key.id, exc.code)
''')
    assert {leak.split(" logs ")[1] for leak in LogFlow([("leaky", leaky)]).leaks()} == {".api_key_name", ".username", ".message", ".name", ".detail", ".api_key_id"}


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
