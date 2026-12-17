"""Rule writes of several replicas: the overlap check of one write sees every rule another replica committed while it
waited for the rule-write lock (the gateway settings row, FOR UPDATE).

On MySQL / MariaDB (REPEATABLE READ) a transaction reads one snapshot from its first read on, and a request's session
has already read the account (authentication) when it asks for the lock: `_lock_rules` ends that transaction first.
The two-replica test needs a database server (CI's Migrations jobs run this module against PostgreSQL, MySQL and
MariaDB); on SQLite it is skipped (one process, no snapshot across reads)."""
from __future__ import annotations

import ast
import asyncio
import inspect
import os
import textwrap

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

from app.api import admin_routes
from app.api.admin_routes import _check_scope, _lock_rules
from app.db.models import ModelRoute, User
from tests.test_upgrade_no_regression import _drop_everything, _run_sync

pytestmark = pytest.mark.external_db
EXTERNAL = os.environ.get("RMT_TEST_DATABASE_URL") or None


@pytest.fixture
def empty_database():
    """An external test database starts empty (the app fixture then creates the schema); SQLite files are new anyway."""
    if EXTERNAL:
        _run_sync(EXTERNAL, _drop_everything)


async def test_the_second_replica_sees_the_rule_the_first_committed_while_it_waited(empty_database, app):
    db = app.state.db
    if db.engine.dialect.name == "sqlite":
        pytest.skip("needs a database server with row locks and snapshots (CI: PostgreSQL, MySQL, MariaDB)")
    async with db.session_factory() as first, db.session_factory() as second:
        await second.execute(sa.select(User.id))  # replica 2's request reads the account (its authentication)
        await _lock_rules(first)  # replica 1 is saving a rule
        waiting = asyncio.create_task(_lock_rules(second))
        await asyncio.sleep(0.5)
        assert not waiting.done(), "the second writer waits for the lock"
        first.add(ModelRoute(public_model_name="assistant", applies_to=["chat", "tts"]))
        await first.commit()
        await asyncio.wait_for(waiting, timeout=10)
        with pytest.raises(HTTPException) as refused:
            await _check_scope(second, ModelRoute(public_model_name="assistant", applies_to=["tts", "image"]))
        assert refused.value.status_code == 409
        assert "already handles text to speech requests" in refused.value.detail
        await second.rollback()


async def test_a_rule_write_reads_what_was_committed_after_its_authentication_read(empty_database, app):
    """The same, one step after the other, on every engine. SQLite (WAL) keeps a snapshot from a transaction's first
    read like MySQL / MariaDB do, once a transaction is open: the authentication read is made in one here."""
    db = app.state.db
    async with db.session_factory() as first, db.session_factory() as second:
        if db.engine.dialect.name == "sqlite":
            await second.execute(sa.text("BEGIN"))
        await second.execute(sa.select(User.id))  # the request's authentication read: its snapshot starts here
        first.add(ModelRoute(public_model_name="assistant", applies_to=["chat", "tts"]))
        await first.commit()  # another replica saves a rule of the name
        await _lock_rules(second)
        with pytest.raises(HTTPException) as refused:
            await _check_scope(second, ModelRoute(public_model_name="assistant", applies_to=["tts", "image"]))
        assert refused.value.status_code == 409 and "already handles text to speech requests" in refused.value.detail
        await second.rollback()


def test_objects_survive_ending_the_authentication_transaction(app):
    """`_lock_rules` commits the request's open transaction; the account loaded before must stay usable."""
    assert app.state.db.session_factory.kw["expire_on_commit"] is False


@pytest.mark.parametrize("handler", ["create_route", "update_route", "save_route_group"])
def test_every_rule_write_takes_the_lock_before_reading_anything(handler):
    """The lock is the first database call of every handler that writes rules (anything read before it would be read
    in the old snapshot, or before another replica's commit)."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(getattr(admin_routes, handler))))
    awaited = [node.value for node in ast.walk(tree) if isinstance(node, ast.Await) and isinstance(node.value, ast.Call)]
    first = min(awaited, key=lambda call: (call.lineno, call.col_offset))
    assert ast.unparse(first.func) == "_lock_rules", f"{handler} awaits {ast.unparse(first)} before the lock"
