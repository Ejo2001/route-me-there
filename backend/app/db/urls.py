"""Build and normalise async SQLAlchemy URLs for the engines RMT supports (SQLite, PostgreSQL, MySQL/MariaDB)."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

SUPPORTED_ENGINES = ("sqlite", "postgresql", "mysql")
DEFAULT_PORTS = {"postgresql": 5432, "mysql": 3306}
ASYNC_DRIVERS = {"sqlite": "sqlite+aiosqlite", "postgresql": "postgresql+asyncpg", "mysql": "mysql+aiomysql"}

# scheme (lower-cased, as written by users / other tools) -> async scheme SQLAlchemy must see
_SCHEME_ALIASES = {
    "sqlite": "sqlite+aiosqlite",
    "sqlite+aiosqlite": "sqlite+aiosqlite",
    "sqlite+pysqlite": "sqlite+aiosqlite",
    "postgres": "postgresql+asyncpg",
    "postgresql": "postgresql+asyncpg",
    "postgresql+asyncpg": "postgresql+asyncpg",
    "postgresql+psycopg2": "postgresql+asyncpg",
    "postgresql+psycopg": "postgresql+asyncpg",
    "mysql": "mysql+aiomysql",
    "mysql+aiomysql": "mysql+aiomysql",
    "mysql+pymysql": "mysql+aiomysql",
    "mysql+mysqldb": "mysql+aiomysql",
    "mariadb": "mysql+aiomysql",
    "mariadb+aiomysql": "mysql+aiomysql",
    "mariadb+pymysql": "mysql+aiomysql",
}


class DatabaseUrlError(ValueError):
    pass


def engine_of(url: str) -> str:
    scheme = url.split("://", 1)[0].lower()
    if scheme.startswith("sqlite"):
        return "sqlite"
    if scheme.startswith(("postgres", "postgresql")):
        return "postgresql"
    if scheme.startswith(("mysql", "mariadb")):
        return "mysql"
    raise DatabaseUrlError(f"Unsupported database URL scheme '{scheme}'. Use sqlite, postgresql or mysql.")


def normalize_database_url(url: str) -> str:
    """Rewrite sync/alias schemes (postgres://, mysql://, mariadb://, ...) to the async driver RMT ships."""
    url = url.strip()
    if "://" not in url:
        raise DatabaseUrlError("Connection URI must look like postgresql://user:pass@host:5432/dbname")
    scheme, rest = url.split("://", 1)
    target = _SCHEME_ALIASES.get(scheme.lower())
    if target is None:
        raise DatabaseUrlError(f"Unsupported database URL scheme '{scheme}'. Use sqlite, postgresql or mysql.")
    if target != "sqlite+aiosqlite" and not rest.split("/", 1)[0]:
        raise DatabaseUrlError("Connection URI is missing the host")
    return f"{target}://{rest}"


def build_database_url(
    engine: str,
    *,
    host: str | None = None,
    port: int | None = None,
    database: str | None = None,
    username: str | None = None,
    password: str | None = None,
    uri: str | None = None,
) -> str:
    """Assemble the async URL for the wizard's inputs. A full `uri` wins over the individual fields."""
    engine = (engine or "").strip().lower()
    if engine not in SUPPORTED_ENGINES:
        raise DatabaseUrlError(f"Unknown database engine '{engine}'")
    if uri and uri.strip():
        normalized = normalize_database_url(uri)
        if engine_of(normalized) != engine:
            raise DatabaseUrlError(f"The connection URI is not a {engine} URL")
        return normalized
    if engine == "sqlite":
        raise DatabaseUrlError("SQLite uses the data directory; no connection details are needed")
    host = (host or "").strip()
    database = (database or "").strip()
    username = (username or "").strip()
    if not host:
        raise DatabaseUrlError("Host is required")
    if not database:
        raise DatabaseUrlError("Database name is required")
    if not username:
        raise DatabaseUrlError("Username is required")
    port = int(port or DEFAULT_PORTS[engine])
    if not 1 <= port <= 65535:
        raise DatabaseUrlError("Port must be between 1 and 65535")
    auth = quote(username, safe="")
    if password:
        auth += ":" + quote(password, safe="")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"  # bare IPv6 literal
    return f"{ASYNC_DRIVERS[engine]}://{auth}@{host}:{port}/{quote(database, safe='')}"


def ensure_sqlite_inside(url: str, directory: Path) -> str:
    """Refuse a SQLite URL whose file lies outside `directory` (the data directory): no absolute path or `..` to
    elsewhere on the host, no in-memory database, no SQLite URI filename (`file:...`, `?uri=true`). Other engines
    pass through unchanged."""
    if engine_of(url) != "sqlite":
        return url
    try:
        parsed = make_url(url)
    except ArgumentError as exc:
        raise DatabaseUrlError("Malformed SQLite URL") from exc
    database = parsed.database or ""
    if not database or database == ":memory:" or database.startswith("file:") or "uri" in parsed.query:
        raise DatabaseUrlError("A SQLite URL must name a database file inside the data directory (RMT_DATA_DIR)")
    root = Path(directory).resolve()
    target = Path(database).resolve()
    if root not in target.parents:
        raise DatabaseUrlError("The SQLite database file must be inside the data directory (RMT_DATA_DIR)")
    return url


def redact_database_url(url: str) -> str:
    """Hide the password for logs and API responses."""
    if "://" not in url or "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    creds, hostpart = rest.rsplit("@", 1)
    user = creds.split(":", 1)[0]
    return f"{scheme}://{user}:***@{hostpart}" if ":" in creds else f"{scheme}://{user}@{hostpart}"
