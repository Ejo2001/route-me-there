"""Phase 5: deployment artifacts are well-formed and internally consistent."""
from __future__ import annotations

import ipaddress
import re
import subprocess
from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
# registry[:port]/path:tag@sha256:<digest>; the tag documents the source, the digest is what gets pulled
PINNED_IMAGE = r"[\w.-]+(?::\d+)?(?:/[\w.-]+)*:[\w.-]+@sha256:[0-9a-f]{64}"


def _load_all(path: Path) -> list[dict]:
    return [doc for doc in yaml.safe_load_all(path.read_text()) if doc]


def test_dockerfile_is_multistage_and_runs_as_non_root():
    text = (DEPLOY / "Dockerfile").read_text()
    assert re.search(r"^FROM node:22-alpine@sha256:[0-9a-f]{64} AS frontend$", text, re.M) and "npm run build" in text
    assert re.search(r"^FROM python:3.12-slim@sha256:[0-9a-f]{64} AS runtime$", text, re.M)
    assert "uv sync --frozen --no-dev" in text
    assert "COPY --from=frontend /build/dist /app/static" in text
    assert "USER rmt" in text and 'VOLUME ["/data"]' in text
    assert "EXPOSE 8443 8000" in text and 'CMD ["python", "-m", "app"]' in text
    assert "API_PORT=8000" in text
    assert "HEALTHCHECK" in text and (DEPLOY / "healthcheck.py").is_file()


def test_dockerfile_pulls_only_digest_pinned_images():
    """A tag can be re-pointed upstream, a digest cannot: every image the build pulls (the `# syntax=` frontend, FROM,
    COPY --from, RUN --mount from=) carries one, and a remote ADD its checksum. Build stages are referenced by name."""
    text = (DEPLOY / "Dockerfile").read_text()
    syntax = re.match(r"#\s*syntax=(\S+)", text)
    assert syntax and re.fullmatch(PINNED_IMAGE, syntax.group(1)), "pin the # syntax= frontend image by digest"
    stages = {name.lower() for name in re.findall(r"^FROM\s.*\bAS\s+(\S+)\s*$", text, re.M | re.I)}
    bases = re.findall(r"^FROM\s+(?:--platform=\S+\s+)?(\S+)", text, re.M | re.I)
    copied = re.findall(r"^(?:COPY|ADD)\s.*?--from=(\S+)", text, re.M | re.I)
    mounted = re.findall(r"^RUN\s.*?--mount=\S*?\bfrom=([^,\s]+)", text, re.M | re.I)
    assert len(bases) >= 2 and "frontend" in copied, (bases, copied)
    unpinned = [ref for ref in bases + copied + mounted if ref.lower() not in stages and not re.fullmatch(PINNED_IMAGE, ref)]
    assert not unpinned, f"pin these images by digest: {unpinned}"
    remote = [line for line in re.findall(r"^ADD\s.*$", text, re.M | re.I) if "://" in line and "--checksum=sha256:" not in line]
    assert not remote, f"a remote ADD needs --checksum=sha256:...: {remote}"


def _dockerignored(path: str, patterns: list[str]) -> bool:
    """Docker's .dockerignore matching: `**` spans directories, `*` and `?` stay within one, a pattern that matches a
    directory covers everything below it, and the last matching line wins (`!` takes a path back in)."""
    ignored = False
    prefixes = ["/".join(path.split("/")[: n + 1]) for n in range(path.count("/") + 1)]
    for line in patterns:
        pattern = line.removeprefix("!")
        regex = re.escape(pattern).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
        if any(re.fullmatch(regex, prefix) for prefix in prefixes):
            ignored = not line.startswith("!")
    return ignored


def test_dockerignore_keeps_host_installs_and_secrets_out_of_the_build():
    root = DEPLOY.parent
    patterns = [line.strip() for line in (root / ".dockerignore").read_text().splitlines() if line.strip() and not line.startswith("#")]
    for junk in (
        "frontend/node_modules/esbuild/bin/esbuild",  # would replace the image's own `npm ci` install
        "frontend/dist/index.html",
        "backend/.venv/bin/python",
        "backend/app/__pycache__/main.cpython-312.pyc",
        ".git/config",
        ".env",
        "deploy/.env",
        "frontend/.env.local",
        ".data/.secret_key",
        "backend/.data/db_config.json",
        "data/rmt.db",
        "backend/rmt.sqlite3-wal",
        "certs/key.pem",
    ):
        assert _dockerignored(junk, patterns), f".dockerignore must exclude {junk}"
    # Everything the Dockerfile copies from the context reaches the builder: every tracked file under each COPY source.
    text = (DEPLOY / "Dockerfile").read_text()
    sources = [src for args in re.findall(r"^COPY\s+(?!--from)(.+)$", text, re.M) for src in args.split()[:-1]]
    assert "frontend/" in sources and "backend/app" in sources, sources
    try:
        listed = subprocess.run(["git", "ls-files", "-z", "--", *sources], cwd=root, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    tracked = [name for name in listed.stdout.decode().split("\0") if name]
    assert len(tracked) > 50, tracked
    dropped = [name for name in tracked if _dockerignored(name, patterns)]
    assert not dropped, f".dockerignore drops files the Dockerfile copies: {dropped}"


def test_docker_compose_is_zero_config():
    text = (DEPLOY / "docker-compose.yml").read_text()
    compose = yaml.safe_load(text)
    svc = compose["services"]["rmt"]
    # The published image, following the 1.x line (check_pins.py allows exactly this tag here); building from source
    # stays one uncomment away.
    assert svc["image"] == "ejo2001/route-me-there:1" and "build" not in svc
    assert "#   dockerfile: deploy/Dockerfile" in text and "#   context: .." in text
    env = svc["environment"]
    # No `${VAR:?error}` required variables anywhere: `docker compose up` must work with no .env file.
    assert ":?" not in text
    assert env["RMT_ADMIN_USER"] == "${RMT_ADMIN_USER:-}" and env["RMT_ADMIN_PASSWORD"] == "${RMT_ADMIN_PASSWORD:-}"
    assert env["TLS_ENABLED"] == "${TLS_ENABLED:-true}"
    assert env["PORT"] == "${PORT:-8443}" and env["API_PORT"] == "${API_PORT:-8000}"
    assert svc["network_mode"] == "host" or {"8443:8443", "8000:8000"} <= set(svc.get("ports", []))
    assert "8000:8000" in text  # documented port mapping for Docker Desktop
    assert "rmt_data:/data" in svc["volumes"] and "rmt_data" in compose["volumes"]
    assert svc["healthcheck"]["test"][-1] == "/app/healthcheck.py"
    assert (DEPLOY / ".env.example").read_text().startswith("#")


EMULATION_PORTS = ("11434", "10300")


def test_emulation_ports_are_documented_but_never_published():
    """An emulated provider is off until an admin turns it on, and its port is never published by default: in the
    compose file only as a commented line, never EXPOSEd by the image (`docker run -P` would publish it), only as
    comments in the k8s Service and Deployments."""
    text = (DEPLOY / "docker-compose.yml").read_text()
    svc = yaml.safe_load(text)["services"]["rmt"]
    published = " ".join(svc.get("ports", []) or [])
    for port in EMULATION_PORTS:
        assert port not in published
        assert f'#   - "{port}:{port}"' in text
    assert "bridge gateway" in text and "Last rejected" in text
    expose = next(line for line in (DEPLOY / "Dockerfile").read_text().splitlines() if line.startswith("EXPOSE"))
    assert not any(port in expose for port in EMULATION_PORTS)
    service = yaml.safe_load((DEPLOY / "k8s" / "base" / "service.yaml").read_text())
    assert not any(str(p["port"]) in EMULATION_PORTS for p in service["spec"]["ports"])
    assert "# - name: ollama" in (DEPLOY / "k8s" / "base" / "service.yaml").read_text()
    for flavour in ("standard", "ha"):
        deployment = yaml.safe_load((DEPLOY / "k8s" / flavour / "deployment.yaml").read_text())
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        assert not any(str(p["containerPort"]) in EMULATION_PORTS for p in container["ports"]), flavour


def test_empty_admin_env_does_not_bootstrap_user(tmp_path, monkeypatch):
    """Compose passes empty strings; Settings must treat them as unset so the setup wizard is used."""
    from app.core.config import Settings

    for var in ("RMT_ADMIN_USER", "RMT_ADMIN_PASSWORD", "RMT_SECRET_KEY", "TLS_ENABLED", "PORT"):
        monkeypatch.setenv(var, "")
    s = Settings(RMT_DATA_DIR=str(tmp_path))
    assert not s.rmt_admin_user and not s.rmt_admin_password and not s.rmt_secret_key
    assert s.tls_enabled is True and s.effective_port == 8443
    assert s.effective_api_port == 8000 and s.api_tls_enabled is False


def _compose_environment(environment: dict[str, str], dotenv: dict[str, str]) -> dict[str, str]:
    """The container environment `docker compose` builds from the service's `environment:` and deploy/.env:
    `${NAME:-default}` becomes the .env value, or the default when the variable is unset *or* empty."""
    resolve = lambda m: dotenv.get(m.group(1)) or m.group(2)  # noqa: E731
    resolved = {name: re.sub(r"\$\{(\w+):-([^}]*)\}", resolve, str(value)) for name, value in environment.items()}
    assert not any("$" in value for value in resolved.values()), resolved  # the file only uses ${NAME:-default}
    return resolved


@pytest.mark.parametrize(
    "dotenv",
    [{}, {"DATABASE_URL": ""}, {"DATABASE_URL": "postgresql+asyncpg://rmt:pw@postgres:5432/rmt"}],
    ids=["unset", "empty", "set"],
)
def test_database_url_in_deploy_env_reaches_the_container(tmp_path, monkeypatch, dotenv):
    """DATABASE_URL in deploy/.env selects the engine, which needs compose's `environment:` to list it. Left unset or
    empty (as deploy/.env.example ships it), compose passes an empty string, and RMT must behave as if nothing were
    set: SQLite in the data directory (or the engine the setup wizard stored)."""
    from app.core.config import Settings

    environment = yaml.safe_load((DEPLOY / "docker-compose.yml").read_text())["services"]["rmt"]["environment"]
    assert environment["DATABASE_URL"] == "${DATABASE_URL:-}"
    assert re.search(r"^DATABASE_URL=$", (DEPLOY / ".env.example").read_text(), re.M)
    container = _compose_environment(environment, dotenv)
    for name, value in container.items():
        monkeypatch.setenv(name, value)
    settings = Settings(RMT_DATA_DIR=str(tmp_path))  # the container's /data
    if dotenv.get("DATABASE_URL"):
        assert settings.database_url_is_forced and settings.effective_database_url == dotenv["DATABASE_URL"]
    else:
        assert container["DATABASE_URL"] == ""
        assert settings.database_url is None and not settings.database_url_is_forced and settings.is_sqlite
        assert settings.effective_database_url == f"sqlite+aiosqlite:///{tmp_path.as_posix()}/rmt.db"


def test_api_port_can_be_disabled_or_collapsed(tmp_path, monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("API_PORT", "0")
    assert Settings(RMT_DATA_DIR=str(tmp_path)).effective_api_port is None
    monkeypatch.setenv("API_PORT", "8443")  # same socket as the admin listener -> single listener
    assert Settings(RMT_DATA_DIR=str(tmp_path)).effective_api_port is None
    monkeypatch.setenv("API_PORT", "9000")
    monkeypatch.setenv("API_ENABLED", "false")
    assert Settings(RMT_DATA_DIR=str(tmp_path)).effective_api_port is None
    monkeypatch.setenv("API_ENABLED", "true")
    assert Settings(RMT_DATA_DIR=str(tmp_path)).effective_api_port == 9000


def _kustomize(directory: Path) -> list[dict]:
    """The objects a kustomization lists, following directory resources (`../base`) like `kubectl apply -k`."""
    kustomization = yaml.safe_load((directory / "kustomization.yaml").read_text())
    docs: list[dict] = []
    for name in kustomization["resources"]:
        path = directory / name
        docs.extend(_kustomize(path) if path.is_dir() else _load_all(path))
    return docs


def _dockerfile_ids() -> tuple[int, int]:
    match = re.search(r"groupadd --system --gid (\d+) rmt && useradd --system --uid (\d+) ", (DEPLOY / "Dockerfile").read_text())
    assert match, "deploy/Dockerfile must pin the rmt user's uid and gid (the k8s manifests run as them)"
    return int(match.group(2)), int(match.group(1))


def test_kubernetes_has_a_standard_and_an_ha_path():
    k8s = DEPLOY / "k8s"
    assert sorted(p.name for p in k8s.iterdir() if p.is_dir()) == ["base", "ha", "standard"]
    # no kustomization at the top: `kubectl apply -k deploy/k8s` fails instead of picking a storage mode silently
    assert not (k8s / "kustomization.yaml").exists()
    base = {doc["kind"] for doc in _kustomize(k8s / "base")}
    assert base == {"Namespace", "ConfigMap", "Service", "Ingress"}


@pytest.mark.parametrize("variant", ["standard", "ha"])
def test_kubernetes_manifests_are_consistent(variant):
    docs, ingresses = {}, []
    for doc in _kustomize(DEPLOY / "k8s" / variant):
        if doc["kind"] == "Ingress":
            ingresses.append(doc)  # one per host, see below
            continue
        assert doc["kind"] not in docs, f"{doc['kind']} listed twice"
        docs[doc["kind"]] = doc
    assert set(docs) == {"Namespace", "ConfigMap", "Secret", "PersistentVolumeClaim", "Deployment", "Service"}
    for doc in (*(docs[k] for k in ("ConfigMap", "Secret", "PersistentVolumeClaim", "Deployment", "Service")), *ingresses):
        assert doc["metadata"]["namespace"] == docs["Namespace"]["metadata"]["name"] == "rmt"

    config = docs["ConfigMap"]["data"]
    secret = docs["Secret"]["stringData"]
    assert config["TLS_ENABLED"] == "false" and config["PORT"] == "8080" and config["API_PORT"] == "8000"
    assert {"RMT_SECRET_KEY", "RMT_ADMIN_USER", "RMT_ADMIN_PASSWORD"} <= set(secret)

    deployment = docs["Deployment"]
    claim = docs["PersistentVolumeClaim"]
    if variant == "standard":
        # SQLite: one process, its volume released before the next pod starts, plain single-node storage
        assert deployment["spec"]["replicas"] == 1 and deployment["spec"]["strategy"]["type"] == "Recreate"
        assert claim["spec"]["accessModes"] == ["ReadWriteOnce"]
        assert "DATABASE_URL" not in secret and "REDIS_URL" not in secret
    else:
        # several replicas share PostgreSQL, Redis and the avatar volume
        assert deployment["spec"]["replicas"] >= 2 and deployment["spec"]["strategy"]["type"] == "RollingUpdate"
        assert claim["spec"]["accessModes"] == ["ReadWriteMany"]
        assert secret["DATABASE_URL"].startswith("postgresql+asyncpg://") and secret["REDIS_URL"].startswith("redis://")
        assert secret["RMT_SECRET_KEY"]  # every replica must sign and decrypt with the same key
    pod = deployment["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False  # RMT never calls the Kubernetes API
    uid, gid = _dockerfile_ids()
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert (pod["securityContext"]["runAsUser"], pod["securityContext"]["runAsGroup"], pod["securityContext"]["fsGroup"]) == (uid, gid, gid)
    volumes = {v["name"]: v for v in pod["volumes"]}
    container = pod["containers"][0]
    refs = {list(ref.values())[0]["name"] for ref in container["envFrom"]}
    assert refs == {docs["ConfigMap"]["metadata"]["name"], docs["Secret"]["metadata"]["name"]}
    assert container["ports"][0]["containerPort"] == int(config["PORT"])
    ports_by_name = {p["name"]: p["containerPort"] for p in container["ports"]}
    assert ports_by_name["inference"] == int(config["API_PORT"])
    assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    mounts = {m["mountPath"]: m["name"] for m in container["volumeMounts"]}
    data_volume = volumes[mounts[config["RMT_DATA_DIR"]]]
    # /data survives restarts: the database (standard) and uploaded avatars live there
    assert data_volume["persistentVolumeClaim"]["claimName"] == claim["metadata"]["name"]
    labels = deployment["spec"]["selector"]["matchLabels"]
    assert deployment["spec"]["template"]["metadata"]["labels"] == labels

    service = docs["Service"]
    assert service["spec"]["selector"] == labels
    assert service["spec"]["ports"][0]["targetPort"] == container["ports"][0]["name"]
    service_ports = {p["name"]: p for p in service["spec"]["ports"]}
    assert service_ports["inference"]["targetPort"] == "inference" and service_ports["inference"]["port"] == 8000

    # One Ingress per host, so a policy never covers both: the admin UI (and its first-run wizard) for private networks
    # only, the inference API on a host of its own.
    by_port = {i["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]["port"]["name"]: i for i in ingresses}
    assert len(ingresses) == 2 and set(by_port) == {"http", "inference"}
    admin, inference = by_port["http"], by_port["inference"]
    for ingress in ingresses:
        assert len(ingress["spec"]["rules"]) == 1
        rule = ingress["spec"]["rules"][0]
        assert rule["http"]["paths"][0]["backend"]["service"]["name"] == service["metadata"]["name"]
        assert ingress["spec"]["tls"][0]["hosts"] == [rule["host"]]
        assert ingress["metadata"]["annotations"]["nginx.ingress.kubernetes.io/proxy-buffering"] == "off"
    assert admin["spec"]["rules"][0]["host"] != inference["spec"]["rules"][0]["host"]
    assert admin["spec"]["tls"][0]["secretName"] != inference["spec"]["tls"][0]["secretName"]
    assert admin["metadata"]["name"] == "rmt"  # the old single Ingress' name: re-applying narrows it in place
    private = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")]
    allowed = [ipaddress.ip_network(n) for n in admin["metadata"]["annotations"]["nginx.ingress.kubernetes.io/whitelist-source-range"].split(",")]
    assert allowed and all(any(n.version == p.version and n.subnet_of(p) for p in private) for n in allowed)
    assert "nginx.ingress.kubernetes.io/whitelist-source-range" not in inference["metadata"]["annotations"]


def test_media_caps_are_documented_and_wired_everywhere():
    """Every place an operator configures RMT names the media caps with their defaults, and compose passes them on: a
    variable in deploy/.env only reaches the container when compose's `environment:` lists it."""
    from app.core.config import Settings

    caps = {"MAX_UPLOAD_MB": "max_upload_mb", "MAX_JSON_BODY_KB": "max_json_body_kb"}
    compose = yaml.safe_load((DEPLOY / "docker-compose.yml").read_text())["services"]["rmt"]["environment"]
    config = next(doc for doc in _load_all(DEPLOY / "k8s" / "base" / "configmap.yaml") if doc["kind"] == "ConfigMap")["data"]
    for name, field_name in caps.items():
        default = str(Settings.model_fields[field_name].default)
        for example in (DEPLOY.parent / ".env.example", DEPLOY / ".env.example"):
            assert re.search(rf"^{name}={default}$", example.read_text(), re.M), f"{name}={default} missing from {example}"
        assert compose.get(name) == f"${{{name}:-{default}}}", f"compose does not pass {name} on"
        assert config.get(name) == default, f"{name} missing from the k8s ConfigMap"
        assert f"| `{name}` | `{default}` |" in (DEPLOY / "README.md").read_text()


def test_kubernetes_source_address_rewriting_is_explained_next_to_the_allow_list():
    """A NodePort or LoadBalancer Service with externalTrafficPolicy: Cluster (the default) shows clients as a node IP:
    allowing that address admits everyone who reaches the Service. The manifest and the guides say so where the
    emulation ports and the allow-list advice are."""
    service = (DEPLOY / "k8s" / "base" / "service.yaml").read_text()
    comment = service[service.index("# Emulated providers"):]
    assert "externalTrafficPolicy: Local" in comment and "node" in comment
    docs = DEPLOY.parent / "docs"
    for guide in ("HOME_ASSISTANT.md", "ARCHITECTURE.md"):
        text = (docs / guide).read_text(encoding="utf-8")
        assert "externalTrafficPolicy: Local" in text and "kube-proxy" in text, guide
