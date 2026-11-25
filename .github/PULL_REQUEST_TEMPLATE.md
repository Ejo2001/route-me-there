<!--
Thanks for contributing to Route Me There! Please read CONTRIBUTING.md first.
Keep the pull request focused on one change, and tick only what is true: an unticked box with an explanation is fine.
-->

## Summary

<!-- What does this change, and why? Link the issue it resolves. -->

Closes #

## Type of change

- [ ] 🐛 Bug fix (non-breaking)
- [ ] ✨ New feature (additive, non-breaking)
- [ ] 🧹 Refactor / chore (no behaviour change)
- [ ] 📚 Documentation
- [ ] 🔧 CI, build or deployment
- [ ] 📦 Dependency change

## How was this tested?

<!-- Tests you added or changed, and anything you checked by hand (servers, clients, browsers, screen sizes). -->

## Screenshots

<!-- For UI changes: before / after, dark and light mode, and a wide canvas if the topology layout changed. Delete this section otherwise. -->

## Checklist

### ✅ Tests

- [ ] Backend tests pass: `cd backend && uv run pytest`
- [ ] Frontend tests pass: `cd frontend && npm test`
- [ ] Type-check and production build pass: `cd frontend && npm run build`
- [ ] New or changed behaviour is covered by tests (`backend/tests/`, `frontend/src/test/`)

### 📦 Dependencies

- [ ] No external dependencies were added, **or** every new one is explained below (why it is needed, its licence, no telemetry, works offline)
- [ ] Dependencies are pinned exactly: `==` in `pyproject.toml` with `uv.lock` updated; exact versions in `package.json` with `package-lock.json` updated; Docker images as `name:tag@sha256:…`; actions by commit SHA
- [ ] The pin check passes: `uv run --project backend --locked --only-group dev python .github/scripts/check_pins.py`
- [ ] For dependency changes: `npm audit` and `pip-audit` report no known vulnerabilities

### 🧭 Core tenets

- [ ] **No breaking changes:** existing API endpoints, fields and headers, database columns, environment variables, ports and UI features keep working (schema changes are additive via `schema_sync` + Alembic)
- [ ] **Offline-first:** works without internet access; no new outbound connections beyond servers an administrator configures
- [ ] **No external CDNs:** no remote fonts, scripts, styles or icons
- [ ] **No telemetry:** no analytics, tracking or crash reporting, and no dependency that does it
- [ ] Nothing new is reachable on the inference port except `/v1`, `/api/<slug>/v1` and `/healthz`
- [ ] Prompt and response content is never logged outside the *Log chat prompts & responses* switch

### 📚 Documentation

- [ ] Docs match the change (`README.md`, `docs/`, `.env.example` / `deploy/.env.example`, `deploy/` manifests, `AGENT.md`), or no docs were affected

### 📜 Licence

- [ ] I agree that my contribution is licensed under the **AGPL-3.0**, and I have the right to submit it (see [CONTRIBUTING.md](../CONTRIBUTING.md#-licensing-of-contributions))

## Notes for reviewers

<!-- Anything that needs special attention: trade-offs, follow-ups, new dependencies and their justification. -->
