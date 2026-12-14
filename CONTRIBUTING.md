# 🤝 Contributing to Route Me There

Thank you for helping! Route Me There (RMT) is a privacy-first, offline-first LLM gateway for homelabs and isolated
networks, and contributions of every size are welcome: bug reports, documentation fixes, tests, translations of
upstream protocols, UI polish and new features.

This guide explains the licence your contribution falls under, the four tenets every change must respect, and how
a pull request moves from idea to merge.

## Contents

- [📜 Licensing of contributions](#-licensing-of-contributions)
- [🧭 Core tenets](#-core-tenets)
- [📏 Further project rules](#-further-project-rules)
- [🐛 Reporting bugs and 💡 proposing features](#-reporting-bugs-and--proposing-features)
- [🔒 Reporting security vulnerabilities](#-reporting-security-vulnerabilities)
- [🛠️ Setting up your environment](#️-setting-up-your-environment)
- [🔀 The pull request process](#-the-pull-request-process)
- [📦 Changing dependencies](#-changing-dependencies)
- [✅ What reviewers look for](#-what-reviewers-look-for)
- [💬 Community expectations](#-community-expectations)

---

## 📜 Licensing of contributions

Route Me There is licensed under the **GNU Affero General Public License v3.0** ([`LICENSE`](LICENSE)).

**All contributions fall under the AGPL-3.0.** By opening a pull request, sending a patch or contributing in any
other way, you agree that your contribution is licensed under the same AGPL-3.0 terms as the rest of the project,
and you confirm that you have the right to license it that way: you wrote it yourself, or it comes from a source
whose licence allows it and you say so in the pull request.

What that means in practice:

- **Third-party code** may only be added when its licence is compatible with the AGPL-3.0 (for example MIT, BSD,
  Apache-2.0, LGPL, GPL-3.0). Keep its copyright notices and licence files, the way `backend/app/vendor/swagger-ui/`
  ships Swagger UI's Apache-2.0 `LICENSE` and `NOTICE`. Name the source and licence in your pull request.
- **No code under incompatible or unclear terms**: GPL-2.0-only, proprietary, "source-available", or snippets
  without a licence.
- **The network clause applies to everyone.** Anyone who runs a modified RMT as a service for others must offer
  those users the modified source (AGPL-3.0 §13). Please keep that in mind when you build on RMT, too.

---

## 🧭 Core tenets

Every change, frontend and backend, must keep these four promises. They are why people run RMT, and a pull request
that breaks one of them will not be merged, however useful it is otherwise.

### 1. 🧱 No breaking changes

RMT is at **V1**. Existing installations must keep working after an upgrade, without manual steps.

| Do not | Do instead |
|---|---|
| remove or rename an API endpoint, field, header or status code (`/v1/*`, `/api/*`, `X-RMT-*`) | add new endpoints or optional fields |
| drop or rename a database column or table | add columns through `schema_sync.apply_NNNN` **and** an Alembic revision; leave retired columns in place and store them empty (like `model_routes.balanced_models`) |
| remove an established UI feature | improve it, or add an alternative next to it |
| change an environment variable's name, meaning or default, or a default port | add a new variable with a backwards-compatible default |
| change deployment contracts (ports `8443` / `8000` / `8080`, the `/data` volume, `/healthz`, `/readyz`) | keep them; add new options alongside |

If you believe a breaking change is unavoidable, **open an issue first** and wait for a maintainer's decision before
writing the code.

### 2. 📴 Offline-first execution

RMT must remain **fully functional without internet access**: on an air-gapped VLAN, during an outage, forever.

- No downloads at runtime: no models, fonts, schemas, update checks or remote configuration.
- Outbound connections go **only** where an administrator pointed RMT: configured backend servers, their Wake-on-LAN
  targets and webhook relays, `DATABASE_URL` and `REDIS_URL`. A feature that needs the internet (like a cloud
  backend) must be something an administrator explicitly configures, and everything else must keep working without
  it.
- New features must be testable offline: the test suites never touch the network (fake upstreams live in
  `backend/tests/fakes.py`).

### 3. 🚫 No external CDNs

Everything the browser loads ships with RMT.

- No `<link>`, `<script>`, `@import` or `url()` pointing at another host; no Google Fonts; no icon or script CDNs.
- Frontend dependencies come from npm and are bundled by Vite; icons are `lucide-react` components; fonts are
  local font stacks with system fallbacks.
- Server-rendered pages follow the same rule: `/api/docs` serves a **vendored** Swagger UI from
  `backend/app/vendor/swagger-ui/` instead of FastAPI's CDN-based page.
- `frontend/src/test/offline-assets.test.ts` and `backend/tests/test_offline_assets.py` enforce this.

### 4. 🙈 No telemetry

RMT never reports anything about itself, its operators or its users to anyone.

- No analytics, tracking pixels, usage statistics, crash reporting, "anonymous" metrics or phone-home of any kind.
- No dependencies that do it, even switched off by default: no Sentry, PostHog, Segment, or OpenTelemetry SDK /
  exporter. (FastAPI pulls in `opentelemetry-api`, which does nothing without an SDK; never add the SDK.)
- Local observability is fine because it stays on the operator's network: the Prometheus `/metrics` endpoint, the
  status summary and the hardware meters on the topology are only read by the operator's own tools and screens.

---

## 📏 Further project rules

These follow from the tenets and are checked in review and CI. [`AGENT.md`](AGENT.md) §4–§6 has the full detail.

- **Dual-port contract.** Anything that is not inference must stay unreachable on the inference port (`8000`). Only
  `/v1/*`, `/api/<slug>/v1/*` and `/healthz` may be served there.
- **Privacy.** Never log prompt or response content outside the *Log chat prompts & responses* switch
  (`log_chat_content`).
- **Exact pins.** Python dependencies are pinned with `==` in `backend/pyproject.toml` and locked in `uv.lock`; npm
  dependencies use exact versions and `package-lock.json`; Docker images are pinned by `@sha256:` digest; GitHub
  Actions by full commit SHA. See [Changing dependencies](#-changing-dependencies).
- **Security by default.** Bound SQL parameters only; no `dangerouslySetInnerHTML`; user-supplied paths are resolved
  and must stay inside their root; unexpected errors are logged and answered generically, never with `str(exc)`.
- **Energy.** Health checks must never wake a sleeping server; Wake-on-LAN servers are probed with a bare TCP
  connect only.
- **Tests are first-class.** Every backend behaviour gets a test in `backend/tests/`; frontend logic that can be pure
  lives in `frontend/src/lib/` and is unit-tested.
- **Tokens** are always reported as prompt, completion and total.

---

## 🐛 Reporting bugs and 💡 proposing features

Use the issue forms; they ask for what we need to help quickly:

- **[Bug report](https://github.com/Ejo2001/route-me-there/issues/new?template=bug_report.yml):** how you run RMT (Docker, Compose, Kubernetes, bare
  metal), host OS, GPU / hardware and inference servers, browser, logs. Remove API keys, passwords and prompt text
  from anything you paste.
- **[Feature request](https://github.com/Ejo2001/route-me-there/issues/new?template=feature_request.yml):** the homelab problem first, then your idea,
  and how it keeps the [core tenets](#-core-tenets).

Search existing issues first; a 👍 on an existing issue helps more than a duplicate.

## 🔒 Reporting security vulnerabilities

**Do not open a public issue.** Report vulnerabilities privately through
[GitHub's private vulnerability reporting](https://github.com/Ejo2001/route-me-there/security/advisories/new) for this
repository. Include the version or commit, the configuration involved and a minimal reproduction, so the problem can
be fixed before it is disclosed.

---

## 🛠️ Setting up your environment

[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) walks through everything. The short version:

```bash
git clone https://github.com/<you>/route-me-there.git && cd route-me-there
(cd backend && uv sync && cp ../.env.example .env)     # Python 3.12 + locked dependencies, local data dir
(cd frontend && npm ci)                               # locked frontend dependencies
```

---

## 🔀 The pull request process

```mermaid
flowchart LR
    A["Issue<br/>discuss first"] --> B["Branch<br/>from main"]
    B --> C["Change<br/>+ tests + docs"]
    C --> D["Local checks<br/>pytest, vitest, build, pins"]
    D --> E["Pull request<br/>template filled in"]
    E --> F["CI green<br/>4 workflows"]
    F --> G["Review"]
    G --> H["Merge by a maintainer"]
```

1. **Start with an issue** for features, behaviour changes and anything touching the API, the database schema or
   established UI flows, so the approach is agreed before you invest time. Typos, small fixes and docs can go
   straight to a pull request.
2. **Fork and branch from `main`.** Name the branch after the kind of change, for example `feat/queue-metrics`,
   `fix/kiosk-reconnect`, `docs/wol-guide`, `deps/vite-6-4-7`, `ci/arm64-build`.
3. **Make one focused change.** Separate refactors from behaviour changes; small pull requests are reviewed sooner.
4. **Add or update tests.** Backend behaviour: `backend/tests/` with the fixtures in `conftest.py`. Frontend: pure
   logic in `lib/` with unit tests in `frontend/src/test/`.
5. **Update the documentation** that your change touches: `README.md`, `docs/`, `.env.example` /
   `deploy/.env.example` for new settings, `deploy/` manifests for new ports or variables (their tests in
   `backend/tests/test_deploy_manifests.py` keep them consistent), and `AGENT.md` for architectural changes.
6. **Run the checks locally** (the same ones CI runs):

   ```bash
   (cd backend  && uv run pytest)
   (cd frontend && npm test && npm run build)
   uv run --project backend --locked --only-group dev python .github/scripts/check_pins.py
   ```

7. **Write clear commits.** An imperative summary line (≤ 72 characters) and a body that explains *why*. A
   [Conventional Commits](https://www.conventionalcommits.org/) prefix (`feat(routing): …`, `fix(kiosk): …`) is
   welcome but not required.
8. **Open the pull request against `main`** and fill in the template: what and why, how you tested it, the
   checklist, and `Closes #123` for the issue it resolves. UI changes need screenshots, in dark **and** light mode,
   and on a wide canvas if the topology layout changes.
9. **Get CI green.** Every pull request runs four workflows:

   | Workflow | Checks |
   |---|---|
   | **CI Tests** | `uv run pytest`; `npm test`; `npm run build` (type-check + bundle); one version in every manifest (`scripts/bump_version.py --check`) |
   | **Docker Build** | `deploy/Dockerfile` builds; the image runs as non-root, boots, and keeps the dual-port contract |
   | **Security Scan** | CodeQL; dependency review; `npm audit`; `pip-audit` |
   | **Dependency Pin Check** | exact pins, lockfiles in sync, image digests, SHA-pinned actions |

   A fifth workflow, **Release**, never runs on pull requests: it publishes to Docker Hub when a maintainer pushes a
   version tag ([RELEASING.md](RELEASING.md)). If your change is user-visible, add a line under `## [Unreleased]` in
   [CHANGELOG.md](CHANGELOG.md).

10. **Review.** A maintainer reviews against the [checklist below](#-what-reviewers-look-for). Address feedback with
    new commits so the changes stay easy to follow, and reply to each comment.
11. **Merge.** A maintainer merges once the review is approved and CI is green.

---

## 📦 Changing dependencies

New dependencies are a supply-chain and privacy decision, so they need a reason. In the pull request, explain:

- **why** the dependency is needed and why the standard library or an existing dependency is not enough;
- its **licence** (AGPL-3.0-compatible, see [Licensing](#-licensing-of-contributions));
- that it has **no telemetry**, analytics, crash reporting or network access of its own;
- that it works **offline**.

Then pin it exactly:

| Ecosystem | How |
|---|---|
| Python | `uv add "name==1.2.3"` (or `uv add --group dev …`), which updates `pyproject.toml` and `uv.lock`; commit both |
| npm | `npm install --save-exact name@1.2.3`; commit `package.json` and `package-lock.json` |
| Docker | `name:tag@sha256:<digest>` (`docker buildx imagetools inspect name:tag`, first `Digest:`) |
| GitHub Actions | `uses: owner/repo@<40-character commit SHA> # vX.Y.Z` |

`*`, `^`, `~`, `>=` ranges, dist-tags such as `latest`, Git or URL dependencies and image tags without a digest fail
the **Dependency Pin Check**. Run `npm audit` and the `pip-audit` command from
[DEVELOPMENT.md §7.2](docs/DEVELOPMENT.md#72-adding-or-upgrading-a-dependency) before you push: V1 shipped with zero
known vulnerabilities.

---

## ✅ What reviewers look for

- [ ] The change keeps all four [core tenets](#-core-tenets).
- [ ] It is backwards compatible: existing databases, API clients, environment variables and UI flows keep working.
- [ ] Nothing new is reachable on the inference port except inference.
- [ ] Tests cover the new behaviour, and the suites pass.
- [ ] Dependencies, if any, are justified, licence-compatible, telemetry-free and pinned exactly.
- [ ] Inputs are validated; SQL uses bound parameters; no user data in `href` / `src`; errors are generic.
- [ ] Prompt and response content is never logged outside `log_chat_content`.
- [ ] Documentation and `.env.example` match the change.
- [ ] UI changes work in dark and light mode, on a laptop and on a wide screen.

---

## 💬 Community expectations

Be kind, assume good intent and keep discussions about the work. Homelab setups differ wildly; questions about yours
are welcome in issues, and "it works on my rack but not yours" is a bug worth reporting. Maintainers may moderate or
lock discussions that become hostile.

Thank you for making Route Me There better! 🛰️
