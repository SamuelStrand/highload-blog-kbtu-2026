"""HTTP/2 application profiles and physical database connection measurements."""

from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace

from sqlalchemy import event, text

from blog_service.core.database import create_engine
from blog_service.demo import temporary_tls_server
from blog_service.main import create_app


@dataclass
class PoolStats:
    role: str
    port: int
    opened: int = 0
    checkouts: int = 0
    busy: int = 0
    peak_busy: int = 0
    sql_statements: int = 0

    def instrument(self, engine):
        target = engine.sync_engine

        @event.listens_for(target, "connect")
        def on_connect(*_):
            self.opened += 1

        @event.listens_for(target, "checkout")
        def on_checkout(*_):
            self.checkouts += 1
            self.busy += 1
            self.peak_busy = max(self.peak_busy, self.busy)

        @event.listens_for(target, "checkin")
        def on_checkin(*_):
            self.busy -= 1

        @event.listens_for(target, "before_cursor_execute")
        def on_sql(*_):
            self.sql_statements += 1

    def reset(self):
        if self.busy:
            raise RuntimeError("A request retained a database connection after warm-up")
        self.opened = self.checkouts = self.peak_busy = self.sql_statements = 0


class Metrics(dict):
    def reset(self):
        for pool in self.values():
            pool.reset()

    def snapshot(self):
        return {name: asdict(pool) for name, pool in self.items()}


@asynccontextmanager
async def trial_server(lab, mode, port=None):
    if mode not in {"pooled", "null", "split_primary", "split_replica"}:
        raise ValueError(mode)
    split = mode.startswith("split_")
    settings = lab.app_settings()
    engine = create_engine(
        replace(settings, db_pool_size=4 if split else 20), pooled=mode != "null"
    )
    metrics = Metrics()
    engines = {"primary": (engine, False)}
    reader = None
    if split:
        replica = mode == "split_replica"
        reader = create_engine(
            replace(
                settings,
                db_pool_size=16,
                database_url=lab.standby_url if replica else lab.primary_url,
            )
        )
        engines["lists"] = reader, replica
    try:
        for name, (pool, replica) in engines.items():
            async with pool.connect() as conn:
                db_port, recovery, db = (
                    await conn.execute(
                        text("SELECT inet_server_port(), pg_is_in_recovery(), current_database()")
                    )
                ).one()
            if (
                recovery != replica
                or db_port != (lab.standby_port if replica else lab.primary_port)
                or db != lab.database
            ):
                raise RuntimeError("Unexpected physical node for application pool")
            metrics[name] = PoolStats("standby" if recovery else "primary", db_port)
            metrics[name].instrument(pool)
        app = create_app(settings, engine=engine, list_engine=reader)
        async with temporary_tls_server(app, settings, port=port) as base:
            yield base, metrics
    finally:
        # Also close partially initialized pools if probing fails before ASGI startup.
        for pool, _ in engines.values():
            await pool.dispose()
