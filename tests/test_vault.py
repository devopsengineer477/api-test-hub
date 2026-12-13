import os
import json
from pathlib import Path

import pytest

from ath.auth.vault import SecretResolver
from ath.auth.base import AuthConfigError


def test_resolve_env_var(monkeypatch):
    monkeypatch.setenv("MY_SECRET", "s3cr3t")
    r = SecretResolver()
    assert r.resolve("${MY_SECRET}") == "s3cr3t"
    assert r.resolve("env:MY_SECRET") == "s3cr3t"


def test_resolve_env_default(monkeypatch):
    monkeypatch.delenv("MISSING", raising=False)
    r = SecretResolver()
    assert r.resolve("${MISSING:-fallback}") == "fallback"


def test_missing_env_raises(monkeypatch):
    monkeypatch.delenv("NOPE", raising=False)
    r = SecretResolver()
    with pytest.raises(AuthConfigError):
        r.resolve("env:NOPE")


def test_literal_prefix():
    r = SecretResolver()
    assert r.resolve("literal:hello") == "hello"


def test_plain_literal_passthrough():
    r = SecretResolver()
    assert r.resolve("https://example.com") == "https://example.com"


def test_file_reference(tmp_path: Path):
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("file-secret\n", encoding="utf-8")
    r = SecretResolver()
    assert r.resolve(f"file:{secret_file}") == "file-secret"


def test_local_vault_reference(tmp_path: Path):
    vault = {
        "services": {
            "orders": {"client_id": "cid", "client_secret": "csecret"}
        }
    }
    vault_path = tmp_path / "vault.json"
    vault_path.write_text(json.dumps(vault), encoding="utf-8")
    r = SecretResolver(local_vault_path=str(vault_path))
    assert r.resolve("vault://services/orders#client_secret") == "csecret"
    assert r.resolve("vault://services/orders#client_id") == "cid"


def test_dotenv_loading(tmp_path: Path, monkeypatch):
    # Ensure target var is not already in env
    monkeypatch.delenv("FROM_DOTENV", raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text("FROM_DOTENV=dotenv-value\n# comment\n", encoding="utf-8")
    r = SecretResolver(dotenv_path=str(dotenv))
    assert r.resolve("${FROM_DOTENV}") == "dotenv-value"
