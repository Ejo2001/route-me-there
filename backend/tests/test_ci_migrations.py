"""The database upgrade path runs in CI on every engine RMT documents besides SQLite (ci-tests.yml): one job per
engine, its service container pinned by digest, the same steps, only the database URL differs."""
from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci-tests.yml"
ENGINES = {"migrations-postgres": "postgresql+asyncpg://", "migrations-mysql": "mysql+aiomysql://", "migrations-mariadb": "mysql+aiomysql://"}


def test_every_documented_engine_runs_the_upgrade_tests():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    steps = {}
    for name, scheme in ENGINES.items():
        job = jobs[name]
        (service,) = job["services"].values()
        assert "@sha256:" in service["image"], name
        test_step = job["steps"][-1]
        assert test_step["env"]["RMT_TEST_DATABASE_URL"].startswith(scheme), name
        assert test_step["run"].endswith("tests/test_upgrade_no_regression.py"), name
        assert "tests/test_rule_write_isolation.py" in test_step["run"], name  # two replicas writing rules
        steps[name] = [{k: v for k, v in step.items() if k != "env"} for step in job["steps"]]
    # literally the same steps in every job (only the database differs)
    assert len({repr(s) for s in steps.values()}) == 1
