#!/usr/bin/env python3
"""Dependency pin check: fails when a manifest lets a dependency float.

RMT pins everything it pulls, so a build today and a build next month install the same bytes (AGENT.md §6.4,
"Dependency Locking"). `.github/workflows/dependency-pin-check.yml` runs this on every pull request:

* Python   pyproject.toml: every requirement in [project] dependencies, optional dependencies and
           [dependency-groups] is an exact `==` pin, and uv.lock sits next to it. [build-system] requires is
           reported as a warning: uv.lock does not cover build backends.
* npm      package.json: dependencies, devDependencies, optionalDependencies and overrides are exact versions
           (no ^ ~ * x, ranges, dist-tags or URLs); package-lock.json sits next to it and resolves every package
           from https://registry.npmjs.org with an integrity hash; .npmrc keeps save-exact=true.
* Docker   Dockerfiles: the # syntax= frontend, FROM, COPY --from and RUN --mount from= images carry an @sha256
           digest, a remote ADD carries --checksum. Compose services that do not build their own image, Kubernetes
           manifests and kustomize image overrides reference images by digest.
* Actions  every `uses:` in .github/workflows and .github/actions is a full 40-character commit SHA; job and
           service containers carry a digest, and so does every `env:` value whose name ends in _IMAGE (images that
           `run:` steps or action inputs pull, such as the BuildKit image both docker workflows build with).

Run it from the repository root (PyYAML comes from the backend's locked dev group):

    uv run --project backend --locked --only-group dev python .github/scripts/check_pins.py
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yaml

# name[:port]/path[:tag]@sha256:<64 hex>: the digest is what gets pulled, the tag only records where it came from.
PINNED_IMAGE = re.compile(r"[\w.-]+(?::\d+)?(?:/[\w.-]+)*(?::[\w.-]+)?@sha256:[0-9a-f]{64}")
# An exact npm version: 1.2.3, 1.2.3-rc.1, 1.2.3+build.5
EXACT_NPM = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
# name[extras] <specifier> [; markers]
PYTHON_REQUIREMENT = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*([^;]*?)\s*(?:;.*)?")
PYTHON_PIN = re.compile(r"==[A-Za-z0-9.+!_-]+")
ACTION_SHA = re.compile(r"[0-9a-f]{40}")
NPM_REGISTRY = "registry.npmjs.org"
NPM_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies")
COMPOSE_FILE = re.compile(r"(?:docker-)?compose(?:\.[\w-]+)?\.ya?ml")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", ".pytest_cache"}

# Image references allowed without a digest, keyed by (file, image), with the reason. Keep it short and explained.
PLACEHOLDER_IMAGE_REASON = (
    "placeholder for the operator's own published image; deploy it as <registry>/<name>:<tag>@sha256:<digest> "
    "(for example a kustomize `images:` override with `digest:`)"
)
ALLOWED_UNPINNED_IMAGES: dict[tuple[str, str], str] = {
    ("deploy/k8s/standard/deployment.yaml", "ghcr.io/example/rmt:1.0.0"): PLACEHOLDER_IMAGE_REASON,
    ("deploy/k8s/ha/deployment.yaml", "ghcr.io/example/rmt:1.0.0"): PLACEHOLDER_IMAGE_REASON,
    # The user-facing Compose file follows the 1.x line on purpose: `docker compose pull` brings every 1.x patch and
    # minor release (no breaking changes within 1.x), which a digest would freeze. Only this file and this tag.
    ("deploy/docker-compose.yml", "ejo2001/route-me-there:1"): (
        "RMT's own published image, tracking the 1.x line on purpose so users get its patches with `docker compose pull`; "
        "pin it as ejo2001/route-me-there:<version>@sha256:<digest> to freeze a deployment"
    ),
}


@dataclass
class Finding:
    level: str  # "error" | "warning" | "notice"
    path: str
    line: int
    message: str


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    checked: dict[str, int] = field(default_factory=dict)

    def add(self, level: str, path: str, line: int, message: str) -> None:
        self.findings.append(Finding(level, path, max(1, line), message))

    def count(self, what: str, n: int = 1) -> None:
        self.checked[what] = self.checked.get(what, 0) + n

    def of(self, level: str) -> list[Finding]:
        return [f for f in self.findings if f.level == level]


# ---------------------------------------------------------------------------------------------------------- helpers
def repository_files(root: Path) -> list[Path]:
    """Tracked and new (not ignored) files: node_modules, virtualenvs and build output never count."""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            check=True, capture_output=True,
        ).stdout
        files = [root / name for name in out.decode("utf-8").split("\0") if name]
    except (OSError, subprocess.CalledProcessError):
        files = []
        for directory, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            files.extend(Path(directory) / name for name in names)
    return sorted(f for f in files if f.is_file())


def first_line(lines: list[str], *needles: str) -> int:
    """1-based number of the first line containing every needle (1 when none does)."""
    for number, line in enumerate(lines, 1):
        if all(needle in line for needle in needles):
            return number
    return 1


def yaml_documents(text: str) -> list[yaml.Node]:
    return [doc for doc in yaml.compose_all(text, Loader=yaml.SafeLoader) if doc is not None]


def mget(node: yaml.Node | None, key: str) -> yaml.Node | None:
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            if isinstance(k, yaml.ScalarNode) and k.value == key:
                return v
    return None


def line_of(node: yaml.Node) -> int:
    return node.start_mark.line + 1


def check_image(report: Report, path: str, line: int, ref: str, what: str) -> None:
    report.count("container images")
    if "$" in ref:
        report.add("warning", path, line, f"{what}: '{ref}' is built from a variable, so its pin cannot be verified here")
        return
    if PINNED_IMAGE.fullmatch(ref):
        return
    reason = ALLOWED_UNPINNED_IMAGES.get((path, ref))
    if reason:
        report.add("notice", path, line, f"{what}: '{ref}' is allowed without a digest: {reason}")
        return
    report.add(
        "error", path, line,
        f"{what}: '{ref}' has no @sha256 digest, and a tag can be re-pointed upstream. Pin it as name:tag@sha256:<digest> "
        "(`docker buildx imagetools inspect <name:tag>`, first Digest:)",
    )


# ----------------------------------------------------------------------------------------------------------- Python
def python_pin_problem(requirement: str) -> str | None:
    """None for `name[extras]==version[; markers]`, else what is wrong with it."""
    if "@" in requirement.split(";", 1)[0]:
        return "is a direct URL reference"
    match = PYTHON_REQUIREMENT.fullmatch(requirement)
    if match is None:
        return "cannot be parsed"
    spec = match.group(3).replace(" ", "")
    if not spec:
        return "has no version at all"
    if "*" in spec:
        return f"uses the wildcard '{spec}'"
    if not PYTHON_PIN.fullmatch(spec):
        return f"uses the range '{spec}'"
    return None


def check_pyproject(report: Report, root: Path, path: Path) -> None:
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    data = tomllib.loads(text)
    project = data.get("project") or {}
    sections: dict[str, list] = {"[project] dependencies": project.get("dependencies") or []}
    for extra, requirements in (project.get("optional-dependencies") or {}).items():
        sections[f"[project.optional-dependencies] {extra}"] = requirements
    for group, requirements in (data.get("dependency-groups") or {}).items():
        sections[f"[dependency-groups] {group}"] = requirements
    legacy = (data.get("tool") or {}).get("uv", {}).get("dev-dependencies")
    if legacy:
        sections["[tool.uv] dev-dependencies"] = legacy
    for section, requirements in sections.items():
        for requirement in requirements:
            if not isinstance(requirement, str):
                continue  # {include-group = "..."}: its members are checked in their own group
            report.count("Python requirements")
            problem = python_pin_problem(requirement)
            if problem:
                report.add(
                    "error", rel, first_line(lines, f'"{requirement}"'),
                    f"{section}: '{requirement}' {problem}. Pin it exactly ('name==1.2.3') and re-lock with `uv lock`",
                )
    for requirement in (data.get("build-system") or {}).get("requires") or []:
        report.count("Python build requirements")
        problem = python_pin_problem(requirement)
        if problem:
            report.add(
                "warning", rel, first_line(lines, f'"{requirement}"'),
                f"[build-system] requires: '{requirement}' {problem}. uv.lock does not cover build backends: uv resolves the "
                "newest release whenever it builds this project (the image's final `uv sync --frozen --no-dev` installs it). "
                "Pin it to make builds reproducible",
            )
    if project and not (path.parent / "uv.lock").is_file():
        report.add("error", rel, 1, "no uv.lock next to this pyproject.toml: run `uv lock` and commit it")


# -------------------------------------------------------------------------------------------------------------- npm
def exact_npm(spec: object) -> bool:
    if not isinstance(spec, str):
        return False
    if spec.startswith("npm:"):  # alias: "npm:other-package@1.2.3"
        spec = spec.rsplit("@", 1)[-1]
    return EXACT_NPM.fullmatch(spec) is not None


def iter_overrides(overrides: dict, trail: tuple[str, ...] = ()) -> Iterator[tuple[str, str, object]]:
    for key, value in overrides.items():
        if isinstance(value, dict):
            yield from iter_overrides(value, (*trail, key))
        else:
            yield " > ".join((*trail, key)), key, value


def check_package_json(report: Report, root: Path, path: Path) -> None:
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    data = json.loads(text)
    for section in NPM_SECTIONS:
        for name, spec in (data.get(section) or {}).items():
            report.count("npm dependencies")
            if not exact_npm(spec):
                report.add(
                    "error", rel, first_line(lines, f'"{name}"', ":"),
                    f'{section}: "{name}": "{spec}" is not an exact version. Pin it: npm install --save-exact {name}@<version>',
                )
    for trail, name, spec in iter_overrides(data.get("overrides") or {}):
        report.count("npm dependencies")
        if not (exact_npm(spec) or (isinstance(spec, str) and spec.startswith("$"))):
            report.add("error", rel, first_line(lines, f'"{name}"', ":"), f'overrides: {trail} = "{spec}" is not an exact version')
    if not any(data.get(section) for section in NPM_SECTIONS):
        return
    lock = next((path.parent / n for n in ("package-lock.json", "npm-shrinkwrap.json") if (path.parent / n).is_file()), None)
    if lock is None:
        report.add("error", rel, 1, "no package-lock.json next to this package.json: run `npm install` and commit the lockfile (CI installs with `npm ci`)")
    else:
        check_lockfile(report, root, lock, data)
    npmrc = path.parent / ".npmrc"
    if not (npmrc.is_file() and re.search(r"^\s*save-exact\s*=\s*true\s*$", npmrc.read_text(encoding="utf-8"), re.M)):
        report.add(
            "error", (npmrc if npmrc.is_file() else path).relative_to(root).as_posix(), 1,
            "save-exact=true is missing from .npmrc next to package.json: `npm install <pkg>` would save a ^ range",
        )


def check_lockfile(report: Report, root: Path, lock: Path, manifest: dict) -> None:
    rel = lock.relative_to(root).as_posix()
    text = lock.read_text(encoding="utf-8")
    lines = text.splitlines()
    data = json.loads(text)
    packages = data.get("packages")
    if not isinstance(packages, dict):
        report.add("error", rel, 1, f"lockfileVersion {data.get('lockfileVersion')} has no 'packages' map: regenerate it with npm 7 or newer")
        return
    # The lockfile's root entry repeats what package.json declared when it was written: a difference means a manifest
    # edit that was never re-locked (`npm ci` would refuse it too, this just says so before anything is installed).
    for section in NPM_SECTIONS:
        declared, locked = manifest.get(section) or {}, (packages.get("") or {}).get(section) or {}
        changed = sorted(name for name in declared.keys() | locked.keys() if declared.get(name) != locked.get(name))
        if changed:
            report.add(
                "error", rel, 1,
                f"{section} differ from package.json ({', '.join(changed)}): run `npm install` and commit package-lock.json",
            )
    for name, meta in packages.items():
        if not name or not isinstance(meta, dict) or meta.get("link") or meta.get("inBundle"):
            continue  # the root project, workspace links and bundled copies are not downloaded on their own
        report.count("npm lockfile entries")
        resolved = str(meta.get("resolved") or "")
        url = urlparse(resolved)
        if url.scheme != "https" or url.hostname != NPM_REGISTRY:
            report.add(
                "error", rel, first_line(lines, f'"{name}": {{'),
                f"{name} resolves from '{resolved or 'nowhere'}', not https://{NPM_REGISTRY}: a lockfile may only point at the public registry",
            )
        if not meta.get("integrity"):
            report.add("error", rel, first_line(lines, f'"{name}": {{'), f"{name} has no integrity hash, so `npm ci` cannot verify the download")


# ----------------------------------------------------------------------------------------------------------- Docker
def is_dockerfile(name: str) -> bool:
    return name in ("Dockerfile", "Containerfile") or name.startswith(("Dockerfile.", "Containerfile.")) or name.endswith(".Dockerfile")


def dockerfile_instructions(text: str) -> list[tuple[int, str]]:
    """(line, instruction) with backslash continuations joined; comments and blank lines dropped."""
    out: list[tuple[int, str]] = []
    buffer, start = "", 0
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue  # Docker ignores comment lines inside a continuation as well
        if not buffer:
            start = number
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        out.append((start, buffer + line))
        buffer = ""
    if buffer:
        out.append((start, buffer))
    return out


def substitute(ref: str, args: dict[str, str]) -> str:
    return re.sub(r"\$\{(\w+)\}|\$(\w+)", lambda m: args.get(m.group(1) or m.group(2), m.group(0)), ref)


def check_dockerfile(report: Report, root: Path, path: Path) -> None:
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8")
    for number, raw in enumerate(text.splitlines(), 1):  # parser directives come before the first instruction
        stripped = raw.strip()
        if stripped and not stripped.startswith("#"):
            break
        directive = re.match(r"#\s*syntax\s*=\s*(\S+)", stripped, re.I)
        if directive:
            check_image(report, rel, number, directive.group(1), "the # syntax= frontend")
    args: dict[str, str] = {}
    stages: set[str] = set()

    def pulled(number: int, ref: str, what: str) -> None:
        if ref.lower() in stages or ref.isdigit() or ref == "scratch":
            return  # a build stage of this Dockerfile (by name or index), or the empty image
        resolved = substitute(ref, args)
        if "$" in resolved:
            report.count("container images")
            report.add("error", rel, number, f"{what}: '{ref}' uses a build argument without a default; give the ARG a digest-pinned default")
            return
        check_image(report, rel, number, resolved, what)

    for number, instruction in dockerfile_instructions(text):
        keyword, _, rest = instruction.partition(" ")
        keyword = keyword.upper()
        if keyword == "ARG":
            for name, value in re.findall(r"(\w+)=(\S+)", rest):
                args[name] = value.strip("\"'")
        elif keyword == "FROM":
            tokens = [t for t in rest.split() if not t.startswith("--")]
            if tokens:
                pulled(number, tokens[0], "FROM")
            if len(tokens) >= 3 and tokens[1].upper() == "AS":
                stages.add(tokens[2].lower())
        elif keyword in ("COPY", "ADD"):
            source = re.search(r"--from=(\S+)", rest)
            if source:
                pulled(number, source.group(1), f"{keyword} --from")
            if keyword == "ADD" and "://" in rest and "--checksum=sha256:" not in rest:
                report.add("error", rel, number, "ADD of a remote URL needs --checksum=sha256:<digest>, or the download can change under the same URL")
        elif keyword == "RUN":
            for ref in re.findall(r"--mount=\S*?\bfrom=([^,\s]+)", rest):
                pulled(number, ref, "RUN --mount from=")


def check_compose(report: Report, root: Path, path: Path) -> None:
    rel = path.relative_to(root).as_posix()
    for doc in yaml_documents(path.read_text(encoding="utf-8")):
        services = mget(doc, "services")
        if not isinstance(services, yaml.MappingNode):
            continue
        for key, service in services.value:
            image = mget(service, "image")
            if not isinstance(image, yaml.ScalarNode):
                continue
            if mget(service, "build") is not None:
                report.count("compose images built locally")
                continue  # the service tags the image it builds itself; that Dockerfile is checked on its own
            check_image(report, rel, line_of(image), image.value, f"compose service '{key.value}'")


def image_nodes(node: yaml.Node) -> Iterator[yaml.ScalarNode]:
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            if isinstance(key, yaml.ScalarNode) and key.value == "image" and isinstance(value, yaml.ScalarNode):
                yield value
            else:
                yield from image_nodes(value)
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from image_nodes(item)


def check_manifests(report: Report, root: Path, path: Path) -> None:
    """Kubernetes objects (apiVersion + kind) and kustomize image overrides."""
    rel = path.relative_to(root).as_posix()
    for doc in yaml_documents(path.read_text(encoding="utf-8")):
        kind = mget(doc, "kind")
        if mget(doc, "apiVersion") is None or not isinstance(kind, yaml.ScalarNode):
            continue
        if kind.value == "Kustomization":
            images = mget(doc, "images")
            for entry in images.value if isinstance(images, yaml.SequenceNode) else []:
                report.count("container images")
                if mget(entry, "digest") is None:
                    name = mget(entry, "name")
                    report.add("error", rel, line_of(entry), f"kustomize image override '{getattr(name, 'value', '?')}' has no `digest:`")
            continue
        for image in image_nodes(doc):
            check_image(report, rel, line_of(image), image.value, f"{kind.value} container")


# ---------------------------------------------------------------------------------------------------------- Actions
def check_uses(report: Report, path: str, node: yaml.Node) -> None:
    if not isinstance(node, yaml.ScalarNode):
        return
    ref = node.value.strip()
    report.count("action references")
    if ref.startswith("./"):
        return  # an action or reusable workflow of this repository: reviewed with the change itself
    if ref.startswith("docker://"):
        check_image(report, path, line_of(node), ref.removeprefix("docker://"), "docker:// action")
        return
    action, _, version = ref.partition("@")
    if not ACTION_SHA.fullmatch(version):
        report.add(
            "error", path, line_of(node),
            f"'{ref}' is not pinned to a commit: a tag or branch can be moved to new code. Use the full 40-character SHA "
            f"and keep the tag as a comment (uses: {action}@<sha> # vX.Y.Z)",
        )


def check_container(report: Report, path: str, node: yaml.Node | None, what: str) -> None:
    image = node if isinstance(node, yaml.ScalarNode) else mget(node, "image")
    if isinstance(image, yaml.ScalarNode):
        check_image(report, path, line_of(image), image.value, what)


def check_image_env(report: Report, path: str, env: yaml.Node | None, where: str) -> None:
    """`env:` values named *_IMAGE are images a `run:` step or an action input pulls (docker run, buildx
    --driver-opt image=..., setup-buildx-action's driver-opts)."""
    for key, value in env.value if isinstance(env, yaml.MappingNode) else []:
        if isinstance(key, yaml.ScalarNode) and key.value.endswith("_IMAGE") and isinstance(value, yaml.ScalarNode):
            check_image(report, path, line_of(value), value.value, f"{where} env {key.value}")


def check_workflow(report: Report, root: Path, path: Path) -> None:
    rel = path.relative_to(root).as_posix()
    for doc in yaml_documents(path.read_text(encoding="utf-8")):
        check_image_env(report, rel, mget(doc, "env"), "workflow")
        jobs = mget(doc, "jobs")
        for key, job in jobs.value if isinstance(jobs, yaml.MappingNode) else []:
            if (uses := mget(job, "uses")) is not None:
                check_uses(report, rel, uses)  # a reusable workflow
            check_container(report, rel, mget(job, "container"), f"job '{key.value}' container")
            check_image_env(report, rel, mget(job, "env"), f"job '{key.value}'")
            services = mget(job, "services")
            for name, service in services.value if isinstance(services, yaml.MappingNode) else []:
                check_container(report, rel, service, f"job '{key.value}' service '{name.value}'")
            steps = mget(job, "steps")
            for step in steps.value if isinstance(steps, yaml.SequenceNode) else []:
                if (uses := mget(step, "uses")) is not None:
                    check_uses(report, rel, uses)
                check_image_env(report, rel, mget(step, "env"), f"job '{key.value}' step")
        runs = mget(doc, "runs")  # a composite or container action (.github/actions/*/action.yml)
        steps = mget(runs, "steps")
        for step in steps.value if isinstance(steps, yaml.SequenceNode) else []:
            if (uses := mget(step, "uses")) is not None:
                check_uses(report, rel, uses)
        image = mget(runs, "image")
        if isinstance(image, yaml.ScalarNode) and image.value.startswith("docker://"):
            check_image(report, rel, line_of(image), image.value.removeprefix("docker://"), "container action")


# ------------------------------------------------------------------------------------------------------------- main
def scan(root: Path) -> Report:
    report = Report()
    for path in repository_files(root):
        rel = path.relative_to(root).as_posix()
        name = path.name
        try:
            if name == "pyproject.toml":
                check_pyproject(report, root, path)
            elif name == "package.json":
                check_package_json(report, root, path)
            elif is_dockerfile(name):
                check_dockerfile(report, root, path)
            elif name.endswith((".yml", ".yaml")):
                if rel.startswith(".github/workflows/") or (rel.startswith(".github/actions/") and name in ("action.yml", "action.yaml")):
                    check_workflow(report, root, path)
                elif COMPOSE_FILE.fullmatch(name):
                    check_compose(report, root, path)
                elif not rel.startswith(".github/"):
                    check_manifests(report, root, path)
        except yaml.YAMLError as exc:
            report.add("warning", rel, 1, f"skipped, not plain YAML (a template?): {str(exc).splitlines()[0]}")
        except (OSError, ValueError) as exc:  # JSON / TOML syntax errors are ValueErrors
            report.add("error", rel, 1, f"could not be read: {exc}")
    return report


def _escape(value: str, prop: bool = False) -> str:
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return value.replace(":", "%3A").replace(",", "%2C") if prop else value


def emit(report: Report, strict: bool) -> int:
    github = os.environ.get("GITHUB_ACTIONS") == "true"
    order = {"error": 0, "warning": 1, "notice": 2}
    findings = sorted(report.findings, key=lambda f: (order[f.level], f.path, f.line))
    for f in findings:
        if github:
            print(f"::{f.level} file={_escape(f.path, True)},line={f.line},title=Dependency pin check::{_escape(f.message)}")
        else:
            print(f"{f.path}:{f.line}: {f.level}: {f.message}")
    checked = ", ".join(f"{n} {what}" for what, n in report.checked.items()) or "nothing"
    errors, warnings, notices = (len(report.of(level)) for level in ("error", "warning", "notice"))
    failed = errors > 0 or (strict and warnings > 0)
    print(f"\nChecked {checked}.")
    print(f"{errors} error(s), {warnings} warning(s), {notices} notice(s): {'FAILED' if failed else 'OK'}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        cell = lambda text: text.replace("|", r"\|").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
        rows = "\n".join(f"| {f.level} | `{f.path}:{f.line}` | {cell(f.message)} |" for f in findings)
        with open(summary, "a", encoding="utf-8") as out:
            out.write(f"### Dependency pin check: {'❌ failed' if failed else '✅ passed'}\n\nChecked {checked}.\n\n")
            if rows:
                out.write(f"| Level | Location | Finding |\n|---|---|---|\n{rows}\n")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail when a dependency, image or action is not pinned exactly.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2], help="repository root (default: this checkout)")
    parser.add_argument("--strict", action="store_true", help="fail on warnings as well")
    args = parser.parse_args(argv)
    return emit(scan(args.root.resolve()), args.strict)


if __name__ == "__main__":
    sys.exit(main())
