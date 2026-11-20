"""Manage the two project-owned PostgreSQL 15 processes and verify WAL replay."""

import asyncio
import json
import subprocess
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

from blog_service.certificates import generate_certificates
from blog_service.local import _binary
from blog_service.sis3.settings import LabSettings


def node_path(lab, name):
    if name not in {"primary", "standby"}:
        raise ValueError(name)
    path = lab.local / name
    if path.resolve() != path or not lab.local.is_relative_to(lab.root):
        raise RuntimeError("Unexpected PostgreSQL directory")
    return path


def _verify_owner(lab, *, initialize=False):
    marker = lab.local / "ownership.json"
    expected = {name: str(node_path(lab, name)) for name in ("primary", "standby")}
    if initialize and not marker.exists() and not any(Path(p).exists() for p in expected.values()):
        marker.write_text(json.dumps(expected), encoding="utf-8")
    if not marker.is_file() or json.loads(marker.read_text(encoding="utf-8")) != expected:
        raise RuntimeError("Unexpected SIS3 cluster ownership. Check the data directories.")


def _program(name, *args, check=True, timeout=120):
    # pg_ctl children inherit handles on Windows. A temporary file avoids waiting on a pipe.
    with tempfile.TemporaryFile() as log:
        result = subprocess.run(
            [_binary(name), *map(str, args)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        log.seek(0)
        output = log.read().decode("utf-8", errors="replace").strip()
    if check and result.returncode:
        raise RuntimeError(f"{name} failed ({result.returncode}): {output}")
    return result.returncode, output


def _start_node(lab, name):
    path = node_path(lab, name)
    if not (path / "PG_VERSION").is_file():
        raise RuntimeError("Run blogctl sis3 setup first")
    if (path / "PG_VERSION").read_text().strip() != "15":
        raise RuntimeError("SIS3 requires PostgreSQL 15")
    if name == "standby" and not (path / "standby.signal").is_file():
        raise RuntimeError("The standby is no longer configured for recovery")
    if _program("pg_ctl", "-D", path, "status", check=False)[0]:
        _program("pg_ctl", "-D", path, "-l", lab.local / f"{name}.log", "-w", "start")


@asynccontextmanager
async def connection(lab, *, standby=False, database=None):
    """Check the node identity before allowing laboratory DDL or measurements."""
    role = "standby" if standby else "primary"
    dsn = lab.standby_dsn if standby else lab.primary_dsn
    database = database or lab.database
    conn = await asyncpg.connect(
        dsn=dsn, database=database, timeout=8, server_settings={"application_name": "sis3_control"}
    )
    try:
        state = await conn.fetchrow(
            "SELECT current_setting('data_directory') AS dir, pg_is_in_recovery() AS replica,"
            " current_setting('server_version_num')::int / 10000 AS major"
        )
        if (
            Path(state["dir"]).resolve() != node_path(lab, role)
            or state["replica"] != standby
            or state["major"] != 15
        ):
            raise RuntimeError(f"The endpoint is not the project-owned PostgreSQL 15 {role}")
        yield conn
    finally:
        await conn.close()


async def _initialize_database(lab):
    async with connection(lab, database="postgres") as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS sis3_replay_barrier "
            "(singleton boolean PRIMARY KEY CHECK(singleton), generation bigint NOT NULL); "
            "INSERT INTO sis3_replay_barrier VALUES(true,0) ON CONFLICT DO NOTHING"
        )
        if not await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname='sis3_repl'"):
            # quote_literal is evaluated by PostgreSQL. Never log this statement or password.
            password = await conn.fetchval(
                "SELECT quote_literal($1::text)", lab.replication_password
            )
            await conn.execute("CREATE ROLE sis3_repl WITH REPLICATION LOGIN PASSWORD " + password)
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname=$1", lab.database):
            await conn.execute("CREATE DATABASE sis3_blog")
        if not await conn.fetchval(
            "SELECT 1 FROM pg_replication_slots WHERE slot_name='sis3_standby'"
        ):
            await conn.execute("SELECT pg_create_physical_replication_slot('sis3_standby')")

    await migrate(lab, lab.database)


async def migrate(lab, database):
    engine = create_async_engine(lab.primary_url.rsplit("/", 1)[0] + "/" + database)
    try:

        def upgrade(conn):
            config = Config()
            config.set_main_option("script_location", str(lab.root / "migrations"))
            config.attributes["connection"] = conn
            command.upgrade(config, "0001")

        async with engine.begin() as conn:
            await conn.run_sync(upgrade)
    finally:
        await engine.dispose()


def setup():
    lab = LabSettings.load(initialize=True)
    _verify_owner(lab, initialize=True)
    if " 15." not in _program("postgres", "--version")[1]:
        raise RuntimeError("Point POSTGRES_BIN at the PostgreSQL 15 bin directory")
    generate_certificates(lab.root, directory=lab.local / "tls")
    primary = node_path(lab, "primary")
    if not (primary / "PG_VERSION").is_file():
        password_file = lab.local / "initdb.pw"
        try:
            password_file.write_text(lab.password + "\n", encoding="utf-8")
            _program(
                "initdb",
                "-D",
                primary,
                "-U",
                "sis3",
                "--encoding=UTF8",
                "--locale=C",
                "--auth=scram-sha-256",
                f"--pwfile={password_file}",
            )
        finally:
            password_file.unlink(missing_ok=True)
        with (primary / "postgresql.conf").open("a", encoding="utf-8") as out:
            out.write(
                f"\nlisten_addresses='127.0.0.1'\nport={lab.primary_port}\n"
                "wal_level=replica\nhot_standby=on\nmax_wal_senders=4\nmax_replication_slots=2\n"
                "max_slot_wal_keep_size='2GB'\ntimezone='UTC'\n"
            )
    _start_node(lab, "primary")
    asyncio.run(_initialize_database(lab))
    standby = node_path(lab, "standby")
    if not (standby / "PG_VERSION").is_file():
        passfile = lab.local / "replication.pgpass"
        passfile.write_text(
            f"127.0.0.1:{lab.primary_port}:*:sis3_repl:{lab.replication_password}\n",
            encoding="utf-8",
        )
        passfile.chmod(0o600)
        pgpass = passfile.as_posix().replace("'", "\\'")
        conninfo = (
            f"host=127.0.0.1 port={lab.primary_port} user=sis3_repl "
            f"application_name=sis3_standby passfile='{pgpass}'"
        )
        _program(
            "pg_basebackup",
            "-D",
            standby,
            "-d",
            conninfo,
            "-R",
            "-X",
            "stream",
            "-S",
            "sis3_standby",
            "--checkpoint=fast",
            "--no-password",
            timeout=600,
        )
        with (standby / "postgresql.auto.conf").open("a", encoding="utf-8") as out:
            out.write(f"\nport={lab.standby_port}\n")
    _start_node(lab, "standby")
    asyncio.run(wait_replay(lab))


def start():
    lab = LabSettings.load()
    _verify_owner(lab)
    for node in ("primary", "standby"):
        _start_node(lab, node)
    asyncio.run(wait_replay(lab))


def stop():
    lab = LabSettings.load()
    _verify_owner(lab)
    for node in ("standby", "primary"):
        path = node_path(lab, node)
        if (path / "PG_VERSION").is_file() and not _program(
            "pg_ctl", "-D", path, "status", check=False
        )[0]:
            _program("pg_ctl", "-D", path, "-m", "fast", "-w", "stop")


async def status(lab):
    async with connection(lab, database="postgres") as writer:
        state = await writer.fetchrow(
            "SELECT state, sync_state, pg_current_wal_flush_lsn()::text AS flush_lsn,"
            " pg_wal_lsn_diff(pg_current_wal_flush_lsn(), replay_lsn)::bigint AS reported_lag_bytes "
            "FROM pg_stat_replication WHERE application_name='sis3_standby'"
        )
    async with connection(lab, standby=True, database="postgres") as reader:
        standby = await reader.fetchrow(
            "SELECT pg_is_in_recovery() AS in_recovery, pg_last_wal_replay_lsn()::text AS replay_lsn,"
            " current_setting('transaction_read_only') AS read_only"
        )
    return {
        "primary_port": lab.primary_port,
        "standby_port": lab.standby_port,
        "replication": dict(state) if state else {},
        "standby": dict(standby),
    }


async def wait_replay(lab, timeout=300):
    pending = time.monotonic() + timeout
    async with (
        connection(lab, database="postgres") as writer,
        connection(lab, standby=True, database="postgres") as reader,
    ):
        # A position in a partially flushed WAL page may have no replayable record yet.
        # Commit a distinct row on the control database, after all workload commits.
        async with writer.transaction():
            generation = await writer.fetchval(
                "UPDATE sis3_replay_barrier SET generation=generation+1 RETURNING generation"
            )
            lsn = await writer.fetchval("SELECT pg_current_wal_insert_lsn()::text")
        while time.monotonic() < pending:
            streaming = await writer.fetchval(
                "SELECT EXISTS(SELECT 1 FROM pg_stat_replication WHERE "
                "application_name='sis3_standby' AND state='streaming')"
            )
            replayed = await reader.fetchval(
                "SELECT pg_last_wal_replay_lsn() >= $1::text::pg_lsn", lsn
            )
            if (
                streaming
                and replayed
                and await reader.fetchval(
                    "SELECT generation >= $1 FROM sis3_replay_barrier", generation
                )
            ):
                return lsn
            await asyncio.sleep(0.1)
    raise TimeoutError(f"Standby did not reach primary WAL position {lsn}")
