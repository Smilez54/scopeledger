"""Runtime configuration.

Values come from environment variables, optionally pre-loaded from a ``.env``
file (``backend/.env``). Real environment variables always win over the file.
In production (``SCOPELEDGER_ENV=production``) the app refuses to start with
the built-in development secret.
"""
import hashlib
import hmac
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

DEV_SECRET = "dev-only-secret-do-not-use-in-production-0123456789abcdef"


def load_dotenv(path: Path) -> None:
    """Minimal .env loader (KEY=VALUE, '#' comments). Never overrides real env."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Settings:
    env: str
    host: str
    port: int
    secret_key: str
    ledger_key: str
    db_path: Path
    upload_dir: Path
    frontend_dir: Path
    token_ttl_seconds: int
    cors_origins: tuple
    cookie_secure: bool
    seed_demo: bool
    smtp_host: Optional[str]
    smtp_port: int
    smtp_user: Optional[str]
    smtp_password: Optional[str]
    smtp_from: str
    public_url: str
    max_upload_bytes: int
    jobs_enabled: bool
    trust_proxy: bool

    @property
    def is_production(self) -> bool:
        return self.env == "production"


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def get_settings() -> Settings:
    backend_dir = Path(__file__).resolve().parents[2]
    root_dir = backend_dir.parent
    load_dotenv(backend_dir / ".env")

    env = os.getenv("SCOPELEDGER_ENV", "development").strip().lower()
    secret = os.getenv("SCOPELEDGER_SECRET_KEY", "")
    if env == "production":
        if not secret or secret == DEV_SECRET or secret.startswith("replace-with") or len(secret) < 32:
            raise RuntimeError(
                "SCOPELEDGER_SECRET_KEY must be set to a random value of 32+ characters in production. "
                "Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\""
            )
    elif not secret:
        secret = DEV_SECRET

    ledger_key = os.getenv("SCOPELEDGER_LEDGER_KEY") or hmac.new(
        secret.encode(), b"scopeledger-ledger-mac-v1", hashlib.sha256
    ).hexdigest()

    db_path = Path(os.getenv("SCOPELEDGER_DB_PATH") or (backend_dir / "data" / "scopeledger.db")).resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    upload_dir = Path(os.getenv("SCOPELEDGER_UPLOAD_DIR") or (db_path.parent / "uploads")).resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)

    port = int(os.getenv("SCOPELEDGER_PORT", "8080"))
    host = os.getenv("SCOPELEDGER_HOST", "127.0.0.1")
    raw_origins = os.getenv("SCOPELEDGER_CORS_ORIGINS", "")
    origins = tuple(o.strip().rstrip("/") for o in raw_origins.split(",") if o.strip())

    return Settings(
        env=env,
        host=host,
        port=port,
        secret_key=secret,
        ledger_key=ledger_key,
        db_path=db_path,
        upload_dir=upload_dir,
        frontend_dir=root_dir / "frontend",
        token_ttl_seconds=int(os.getenv("SCOPELEDGER_TOKEN_TTL_SECONDS", "28800")),
        cors_origins=origins,
        cookie_secure=_bool("SCOPELEDGER_COOKIE_SECURE", env == "production"),
        seed_demo=_bool("SCOPELEDGER_SEED_DEMO", env != "production"),
        smtp_host=os.getenv("SCOPELEDGER_SMTP_HOST") or None,
        smtp_port=int(os.getenv("SCOPELEDGER_SMTP_PORT", "587")),
        smtp_user=os.getenv("SCOPELEDGER_SMTP_USER") or None,
        smtp_password=os.getenv("SCOPELEDGER_SMTP_PASSWORD") or None,
        smtp_from=os.getenv("SCOPELEDGER_SMTP_FROM", "ScopeLedger <no-reply@scopeledger.local>"),
        public_url=os.getenv("SCOPELEDGER_PUBLIC_URL", f"http://{host}:{port}").rstrip("/"),
        max_upload_bytes=int(os.getenv("SCOPELEDGER_MAX_UPLOAD_BYTES", str(2 * 1024 * 1024))),
        jobs_enabled=_bool("SCOPELEDGER_JOBS_ENABLED", True),
        trust_proxy=_bool("SCOPELEDGER_TRUST_PROXY", False),
    )
