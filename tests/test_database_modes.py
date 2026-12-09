import os
from pathlib import Path
import shutil
import subprocess
import sys

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from backend.core.config import Settings
from backend.core.database import selected_database_url
from backend.core.migrations import _migration_0029_provider_accounts

ROOT = Path(__file__).resolve().parents[1]


def run_python(cwd, code, **selection):
    env = {**os.environ, "JWT_SECRET_KEY": "test-signing-key", "PROVIDERS": "[]"}
    env.pop("APP_ENV", None)
    env.pop("DATABASE_URL", None)
    env.update(selection)
    return subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, env=env,
        text=True, capture_output=True, check=False, timeout=30,
    )


def test_development_startup_migrates_local_sqlite_and_uses_it_for_reads_and_writes(tmp_path):
    shutil.copytree(ROOT / "backend", tmp_path / "backend", ignore=shutil.ignore_patterns("__pycache__"))
    result = run_python(tmp_path, """
from pathlib import Path
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from backend.core.database import engine, write_engine
from backend.main import app

assert engine is not write_engine
assert Path(engine.url.database) == Path.cwd() / "app.db"
assert engine.url == write_engine.url
with TestClient(app) as client:
    assert client.get("/ready").status_code == 200
    created = client.post("/auth/register", json={"email": "developer@example.com", "password": "long-local-password"})
    assert created.status_code == 201, created.text
    signed_in = client.post("/auth/login", json={"email": "developer@example.com", "password": "long-local-password"})
    assert signed_in.status_code == 200, signed_in.text
with engine.connect() as db:
    versions = db.scalars(text("SELECT version FROM schema_migrations")).all()
    assert "0029_provider_accounts" in versions
    assert "provider_accounts" in inspect(db).get_table_names()
""", APP_ENV="development", DATABASE_URL="postgresql://unused:unused@127.0.0.1:1/unused")
    assert result.returncode == 0, result.stderr


def test_sqlite_account_migration_preserves_legacy_rows(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as db:
        db.exec_driver_sql("CREATE TABLE providers (id VARCHAR(36) PRIMARY KEY)")
        db.exec_driver_sql("""
            CREATE TABLE credit_usage (
                id VARCHAR(36) PRIMARY KEY, provider_id VARCHAR(36), created_at DATETIME
            )
        """)
        db.exec_driver_sql("INSERT INTO providers VALUES ('provider')")
        db.exec_driver_sql("INSERT INTO credit_usage VALUES ('credit', 'provider', CURRENT_TIMESTAMP)")
        _migration_0029_provider_accounts(db)
        _migration_0029_provider_accounts(db)
    with engine.connect() as db:
        assert db.scalar(text("SELECT kind FROM providers WHERE id = 'provider'")) == "api_key"
        assert db.execute(text("SELECT id, provider_account_id, account_outcome FROM credit_usage")).one() == (
            "credit", None, None,
        )
        assert any(
            index["name"] == "ix_credit_usage_provider_account_created"
            for index in inspect(db).get_indexes("credit_usage")
        )
    engine.dispose()


def test_production_normalizes_hosted_postgres():
    source = "postgres://gateway:private@db.example.test:5432/gateway?sslmode=require"
    config = Settings(APP_ENV="production", DATABASE_URL=source)
    url = make_url(selected_database_url(config))
    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database, url.query["sslmode"]) == (
        "db.example.test", 5432, "gateway", "require",
    )


def test_database_configuration_errors_hide_connection_strings(tmp_path):
    shutil.copytree(ROOT / "backend", tmp_path / "backend", ignore=shutil.ignore_patterns("__pycache__"))
    cases = (
        ({}, "APP_ENV"),
        ({"APP_ENV": "staging"}, "APP_ENV"),
        ({"APP_ENV": "production"}, "DATABASE_URL is required"),
        ({"APP_ENV": "production", "DATABASE_URL": "sqlite:///private-url-marker"}, "valid PostgreSQL URL"),
    )
    for config, message in cases:
        result = run_python(tmp_path, "import backend.main", **config)
        assert result.returncode != 0 and message in result.stderr
        assert "private-url-marker" not in result.stderr
