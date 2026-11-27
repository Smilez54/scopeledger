import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    env: str
    host: str
    port: int
    secret_key: str
    db_path: Path
    token_ttl_seconds: int
    cors_origins: tuple[str, ...]
    frontend_dir: Path


def get_settings() -> Settings:
    base_dir = Path(__file__).resolve().parents[3]
    default_db = base_dir / "backend" / "data" / "scopeledger.db"
    env_db = os.getenv("SCOPELEDGER_DB_PATH")
    db_path = Path(env_db).resolve() if env_db else default_db
    db_path.parent.mkdir(parents=True, exist_ok=True)

    raw_origins = os.getenv(
        "SCOPELEDGER_CORS_ORIGINS",
        "http://127.0.0.1:8080,http://localhost:8080",
    )
    origins = tuple(o.strip() for o in raw_origins.split(",") if o.strip())

    return Settings(
        env=os.getenv("SCOPELEDGER_ENV", "development"),
        host=os.getenv("SCOPELEDGER_HOST", "127.0.0.1"),
        port=int(os.getenv("SCOPELEDGER_PORT", "8080")),
        secret_key=os.getenv(
            "SCOPELEDGER_SECRET_KEY",
            "dev-scopeledger-hmac-secret-change-in-production-9f8e7d6c5b4a",
        ),
        db_path=db_path,
        token_ttl_seconds=int(os.getenv("SCOPELEDGER_TOKEN_TTL_SECONDS", "86400")),
        cors_origins=origins,
        frontend_dir=base_dir / "frontend",
    )