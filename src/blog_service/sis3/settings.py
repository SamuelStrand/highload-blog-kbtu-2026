"""Fixed endpoints and private credentials for the SIS-3 laboratory."""

import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from blog_service.core.config import Settings, project_root


@dataclass(frozen=True)
class LabSettings:
    root: Path
    password: str = field(repr=False)
    replication_password: str = field(repr=False)
    jwt_secret: str = field(repr=False)
    primary_port: ClassVar[int] = 55433
    standby_port: ClassVar[int] = 55434
    database: ClassVar[str] = "sis3_blog"

    @property
    def local(self) -> Path:
        return self.root / ".local" / "sis3"

    @classmethod
    def load(cls, *, initialize: bool = False) -> "LabSettings":
        root = project_root().resolve()
        local = root / ".local" / "sis3"
        if local.resolve() != local:
            raise RuntimeError("SIS3 laboratory directory must be inside this checkout")
        path = local / "credentials.json"
        if path.resolve() != path:
            raise RuntimeError("Unexpected SIS3 credentials location")
        if initialize and not path.exists():
            if any((local / node).exists() for node in ("primary", "standby")):
                raise RuntimeError("Existing SIS3 cluster is missing its credentials")
            local.mkdir(parents=True, exist_ok=True)
            credentials = {
                key: secrets.token_urlsafe(32)
                for key in ("password", "replication_password", "jwt_secret")
            }
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
                json.dump(credentials, out)
        if not path.is_file():
            raise RuntimeError("Run SIS3 setup to initialize the laboratory")
        return cls(root, **json.loads(path.read_text(encoding="utf-8")))

    def _dsn(self, port: int) -> str:
        return f"postgresql://sis3:{self.password}@127.0.0.1:{port}/{self.database}"

    @property
    def primary_dsn(self) -> str:
        return self._dsn(self.primary_port)

    @property
    def standby_dsn(self) -> str:
        return self._dsn(self.standby_port)

    @property
    def primary_url(self) -> str:
        return self.primary_dsn.replace("postgresql://", "postgresql+asyncpg://", 1)

    @property
    def standby_url(self) -> str:
        return self.standby_dsn.replace("postgresql://", "postgresql+asyncpg://", 1)

    def app_settings(self) -> Settings:
        return Settings(
            database_url=self.primary_url,
            jwt_secret=self.jwt_secret,
            root=self.root,
            pg_port=self.primary_port,
            pg_user="sis3",
            pg_password=self.password,
            ca_file=self.local / "tls" / "ca.pem",
            cert_file=self.local / "tls" / "server.pem",
            key_file=self.local / "tls" / "server-key.pem",
        )
