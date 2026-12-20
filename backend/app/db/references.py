"""Lists of user, API key and backend server ids kept without a foreign key, and how they lose the id of a deleted row.

SQLite gives the highest deleted id of a table to its next row (RMT's tables have no AUTOINCREMENT), so an id left in
one of these lists would quietly apply to whatever row gets it next: a server access grant, an admin's limit on a key,
kiosk visibility. Every such list is registered in `ID_LISTS`, and every other JSON column says in `NOT_ID_JSON` why it
holds none (tests/test_stale_id_references.py fails on a JSON column in neither, and on an `*_id` column without a
foreign key). Three paths keep the lists clean, each in turn with the others (`turn`):

* deleting a user, key or server: `release`, in the delete's own transaction (a user's keys go with it);
* saving a list: `keep_existing` (a form left open in another tab still lists the deleted row);
* every start of RMT: `prune_dangling` (ids left by an older version, a partial restore or a hand edit).

Entries that name no id ("*", anything else) are kept, so is the order; only a row that loses an entry is written.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKey, BackendServer, GatewaySettings, User

log = logging.getLogger("rmt.db")


@dataclass(frozen=True)
class IdList:
    model: type
    column: str
    target: type
    # Inside a JSON object: the list at this key.
    key: str | None = None
    # How the list's reader matches an entry against an id: "acl" as `acl_allows` does (str(entry) == str(id)), "int"
    # as `KioskPrivacy` does (int(entry)).
    match: str = "acl"

    @property
    def table(self) -> str:
        return self.model.__tablename__

    @property
    def name(self) -> str:
        return f"{self.table}.{self.column}"


ID_LISTS: tuple[IdList, ...] = (
    IdList(User, "allowed_backends", BackendServer),
    IdList(ApiKey, "allowed_backends", BackendServer),
    IdList(ApiKey, "admin_limits", BackendServer, key="allowed_backends"),  # the admin's limit on the key's servers
    IdList(GatewaySettings, "kiosk_shown_users", User, match="int"),
    IdList(GatewaySettings, "kiosk_hidden_keys", ApiKey, match="int"),
)

# Every other JSON column, and why it holds no row id.
NOT_ID_JSON: dict[tuple[str, str], str] = {
    ("users", "allowed_models"): "model names",
    ("api_keys", "allowed_models"): "model names",
    ("api_keys", "recent_ips"): "client addresses",
    ("backend_servers", "discovered_models"): "model names the server reported",
    ("backend_servers", "capabilities"): "capability names",
    ("backend_servers", "manual_models"): "model and voice names",
    ("model_routes", "balanced_models"): "legacy model names, always empty",
    ("model_routes", "primary_params"): "generation parameters, extra body and encrypted header values",
    ("model_routes", "fallback_params"): "generation parameters, extra body and encrypted header values",
    ("model_routes", "applies_to"): "capability names",
    ("model_route_race_targets", "params"): "generation parameters, extra body and encrypted header values",
    ("request_logs", "detail"): "what happened to one request (history, never read as a setting)",
    ("emulation_settings", "allow_cidrs"): "network ranges",
    ("emulation_settings", "options"): "limits, languages, voice and model names",
}

# Reference writes take turns with each other (in this process) and with rule writes (across replicas, through the
# gateway settings row): see `turn`.
WRITES = asyncio.Lock()


async def lock_gateway_row(session: AsyncSession) -> None:
    """Hold the gateway settings row FOR UPDATE until the commit, in a transaction that starts with it. The request's
    session already read the account (authentication), and on MySQL / MariaDB (REPEATABLE READ) a transaction reads one
    snapshot from its first read on: a row another replica committed while this one waited for the lock would stay
    invisible. So that read's transaction ends first (the session keeps its objects: expire_on_commit is off) and every
    read after this sees what was committed before the lock was granted. Rule writes (`admin_routes._lock_rules`) and
    reference writes (`turn`) take this lock."""
    await session.commit()
    await session.execute(select(GatewaySettings.id).with_for_update())


@asynccontextmanager
async def turn(session: AsyncSession, needed: bool = True) -> AsyncIterator[None]:
    """A write that deletes a referenced row or stores a registered list, taking turns with every other one until it
    commits (nothing when not `needed`). Load what the write changes inside it: it reads what is committed."""
    if not needed:
        yield
        return
    async with WRITES:
        await lock_gateway_row(session)
        yield


def _named_id(entry: Any, match: str) -> int | None:
    """The id a list entry names, read the way the list's reader reads it; None for "*" and anything else."""
    if match == "int":
        try:
            return int(entry)
        except (TypeError, ValueError):
            return None
    text = str(entry)
    return int(text) if text.isdigit() and str(int(text)) == text else None


def _pruned(value: Any, ref: IdList, gone: Callable[[int], bool]) -> Any:
    """`value` without the entries naming a gone id, or None when it keeps all of them."""
    if ref.key is not None:
        if not isinstance(value, dict):
            return None
        inner = _pruned(value.get(ref.key), replace(ref, key=None), gone)
        return None if inner is None else {**value, ref.key: inner}
    if not isinstance(value, list):
        return None
    kept = [entry for entry in value if (named := _named_id(entry, ref.match)) is None or not gone(named)]
    return kept if len(kept) != len(value) else None


async def _prune(session: AsyncSession, gone: dict[type, Callable[[int], bool]]) -> dict[str, int]:
    """Drop the gone ids from every registered list that points at one of `gone`'s tables: rows changed per list."""
    counts: dict[str, int] = {}
    for ref in ID_LISTS:
        check = gone.get(ref.target)
        if check is None:
            continue
        counts[ref.name] = 0
        rows = (await session.execute(select(ref.model).execution_options(populate_existing=True))).scalars().all()
        for row in rows:
            pruned = _pruned(getattr(row, ref.column), ref, check)
            if pruned is not None:
                setattr(row, ref.column, pruned)
                counts[ref.name] += 1
    return counts


async def release(
    session: AsyncSession, *, users: Collection[int] = (), keys: Collection[int] = (), backends: Collection[int] = (),
) -> dict[str, int]:
    """Remove the ids of rows this transaction is deleting from every registered list (inside `turn`, before the
    delete; the caller commits both together)."""
    gone: dict[type, Callable[[int], bool]] = {}
    for target, ids in ((User, users), (ApiKey, keys), (BackendServer, backends)):
        if ids:
            gone[target] = set(ids).__contains__
    return await _prune(session, gone)


async def keep_existing(session: AsyncSession, column: Any, values: list | None) -> list | None:
    """`values` for the registered list `column` (e.g. `User.allowed_backends`) without the entries naming a row that
    does not exist: what a form still lists after the row was deleted elsewhere. Call it inside `turn`."""
    ref = next(r for r in ID_LISTS if r.model is column.class_ and r.column == column.key and r.key is None)
    named = {n for v in values or () if (n := _named_id(v, ref.match)) is not None}
    if not named:
        return values
    found = set((await session.execute(select(ref.target.id).where(ref.target.id.in_(named)))).scalars())
    return [v for v in values if (n := _named_id(v, ref.match)) is None or n in found]


async def prune_dangling(session: AsyncSession) -> dict[str, int]:
    """Drop every id whose row is gone from every registered list, in a turn of its own (every start of RMT runs it;
    a database without any changes nothing and writes nothing). Returns the rows changed per list."""
    async with turn(session):
        existing = {
            target: set((await session.execute(select(target.id))).scalars())
            for target in (User, ApiKey, BackendServer)
        }
        counts = await _prune(session, {target: (lambda n, ids=ids: n not in ids) for target, ids in existing.items()})
        await session.commit()
    changed = {name: n for name, n in counts.items() if n}
    if changed:
        log.info("removed the ids of deleted rows from %s", ", ".join(f"{name} ({n} row(s))" for name, n in changed.items()))
    return counts
