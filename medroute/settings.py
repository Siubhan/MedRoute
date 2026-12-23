from dataclasses import dataclass, field
import os
from sqlalchemy.engine import make_url

@dataclass(frozen=True)
class Settings:
    mis: str
    database_url: str = field(repr=False)
    peer_url: str | None = None
    enable_worker: bool = False

    def __post_init__(self):
        if self.mis not in {"A", "B"}:
            raise ValueError("MEDROUTE_MIS must be A or B")
        url = make_url(self.database_url)
        if url.drivername != "postgresql+psycopg" or not url.database:
            raise ValueError("MEDROUTE_DATABASE_URL must use PostgreSQL with psycopg")
        if self.peer_url and not self.peer_url.startswith(("http://", "https://")):
            raise ValueError("Invalid peer URL")

    @classmethod
    def from_env(cls):
        return cls(
            mis=os.environ["MEDROUTE_MIS"],
            database_url=os.environ["MEDROUTE_DATABASE_URL"],
            peer_url=os.environ.get("MEDROUTE_PEER_URL"),
            enable_worker=os.environ.get("MEDROUTE_ENABLE_WORKER","true").lower() in {"true","1","yes"},
        )
