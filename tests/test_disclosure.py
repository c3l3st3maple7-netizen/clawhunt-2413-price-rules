"""Disclosure guard for a public delivery: no personal data, credentials or production hosts.

The repository is public because the delivery channel is a public repo link. This test keeps
it that way safely: it fails if anyone later commits an email address, a phone number, a
token, a private key, a real DSN password or a production server URL.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".git", ".venv", ".venv-clean", ".pgdata", ".pytest_cache", ".ruff_cache", ".mypy_cache",
    "__pycache__", "htmlcov",
}
TEXT_SUFFIXES = {".py", ".md", ".json", ".yml", ".yaml", ".ini", ".sh", ".txt", ".mako", ".toml"}
SELF = Path(__file__).resolve()

ALLOWED_LOCAL_PASSWORDS = {"poc_local_pw"}


def iter_files() -> list[Path]:
    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if path.is_dir() or any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix not in TEXT_SUFFIXES or path.resolve() == SELF:
            continue
        files.append(path)
    return sorted(files)


def scan(pattern: str) -> list[tuple[str, str]]:
    regex = re.compile(pattern)
    hits: list[tuple[str, str]] = []
    for path in iter_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for match in regex.finditer(text):
            hits.append((str(path.relative_to(ROOT)), match.group(0)))
    return hits


def test_no_email_addresses() -> None:
    hits = scan(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
    assert hits == [], hits


def test_no_phone_numbers() -> None:
    hits = scan(r"\+?\d{2,3}[- ]\d{3,4}[- ]\d{4}")
    assert hits == [], hits


def test_no_credentials_or_private_keys() -> None:
    hits = scan(
        r"ghp_[A-Za-z0-9]{20,}"
        r"|gho_[A-Za-z0-9]{20,}"
        r"|xox[bap]-[A-Za-z0-9\-]{10,}"
        r"|AKIA[0-9A-Z]{16}"
        r"|sk-[A-Za-z0-9]{20,}"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    )
    assert hits == [], hits


def test_only_the_local_throwaway_database_password_appears_in_dsns() -> None:
    pattern = re.compile(r"://[^:/@\s]+:([^@\s/]+)@")
    leaks: list[tuple[str, str]] = []
    for path in iter_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for match in pattern.finditer(text):
            password = match.group(1)
            if password.startswith("<") or password in {"pass", "password"}:
                continue  # documentation placeholder
            if password not in ALLOWED_LOCAL_PASSWORDS:
                leaks.append((str(path.relative_to(ROOT)), password))
    assert leaks == [], leaks


def test_no_environment_or_secret_files_are_committed() -> None:
    forbidden = {".env", ".env.local", ".env.production", "id_rsa", "id_ed25519"}
    present = [str(p.relative_to(ROOT)) for p in ROOT.rglob("*") if p.name in forbidden]
    assert present == [], present


def test_openapi_does_not_leak_a_production_server() -> None:
    spec = json.loads((ROOT / "docs" / "openapi.json").read_text(encoding="utf-8"))
    servers = spec.get("servers") or []
    assert servers == [], servers


def test_security_policy_is_documented_and_linked() -> None:
    policy = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "IAM_SHARED_SECRET" in policy
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "SECURITY.md" in readme
