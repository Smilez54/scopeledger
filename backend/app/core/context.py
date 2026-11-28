from dataclasses import dataclass, field

from app.core.config import Settings
from app.core.security import RateLimiter
from app.db.database import Database


@dataclass
class AppContext:
    settings: Settings
    db: Database
    limiter: RateLimiter
    jobs_state: dict = field(default_factory=dict)
