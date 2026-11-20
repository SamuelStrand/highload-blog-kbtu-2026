"""Windows PowerShell and terminal entry point for SIS-3."""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from blog_service.sis3 import cluster
from blog_service.sis3.benchmark import run
from blog_service.sis3.dataset import exclusive, prepare_dataset
from blog_service.sis3.evidence import capture_plans, verify_live
from blog_service.sis3.runtime import trial_server
from blog_service.sis3.settings import LabSettings


async def _prepare_new(lab):
    async with exclusive(lab):
        async with cluster.connection(lab) as conn:
            ready = await conn.fetchval("SELECT to_regclass('sis3_fixture') IS NOT NULL")
        if not ready:
            await prepare_dataset(lab, "hash8", smoke=True)


async def execute(lab, args):
    if args.command == "status":
        return await cluster.status(lab)
    if args.command == "token":
        from blog_service.users.auth import issue_token

        async with cluster.connection(lab) as conn:
            writer = await conn.fetchval("SELECT manifest->>'writer' FROM sis3_fixture")
        return issue_token(writer, lab.app_settings())
    if args.command == "serve":
        async with exclusive(lab), trial_server(lab, "split_replica", args.port) as (url, _):
            print(f"SIS3 API listening on {url}/docs", flush=True)
            await asyncio.Event().wait()
    if args.command == "verify":
        async with exclusive(lab):
            fixture = await prepare_dataset(lab, "hash8", args.profile == "smoke")
            return await verify_live(lab, fixture)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
    output = args.output or (lab.root / "reports" / "sis3" / "runs" / f"{args.profile}-{timestamp}")
    if args.command == "explain":
        output.mkdir(parents=True, exist_ok=False)
        async with exclusive(lab):
            await capture_plans(lab, output / "plans", args.profile == "smoke")
    else:
        if args.resume and not args.output:
            raise ValueError("--resume requires an explicit existing --output directory")
        await run(lab, output, args.profile, args.resume)
    return {"output": str(output.resolve())}


def main(argv):
    parser = argparse.ArgumentParser(prog="blogctl sis3", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd in ("setup", "start", "stop", "status", "token"):
        commands.add_parser(cmd)
    audit_parser = commands.add_parser(
        "audit", help="Check saved results directly from the raw CSV files"
    )
    audit_parser.add_argument("directory", type=Path)
    server = commands.add_parser("serve", help="Serve the routed API with the current lab data")
    server.add_argument("--port", type=int, default=8445)
    for cmd in ("benchmark", "explain", "verify"):
        sub = commands.add_parser(cmd)
        sub.add_argument("--profile", choices=("smoke", "full"), default="smoke")
        if cmd != "verify":
            sub.add_argument("--output", type=Path)
        if cmd == "benchmark":
            sub.add_argument(
                "--resume",
                action="store_true",
                help="Continue a partial run from its complete trials",
            )
    args = parser.parse_args(argv)
    if args.command == "audit":
        from blog_service.sis3.audit import audit

        print(json.dumps(audit(args.directory), indent=2))
    elif args.command == "setup":
        cluster.setup()
        asyncio.run(_prepare_new(LabSettings.load()))
        print("SIS3 PostgreSQL and the blog fixture are ready.")
    elif args.command in ("start", "stop"):
        {"start": cluster.start, "stop": cluster.stop}[args.command]()
        print(f"SIS3 {args.command} completed.")
    else:
        try:
            result = asyncio.run(execute(LabSettings.load(), args))
        except KeyboardInterrupt:
            parser.exit(130, "Interrupted.\n")
        print(result if isinstance(result, str) else json.dumps(result, indent=2, default=str))
