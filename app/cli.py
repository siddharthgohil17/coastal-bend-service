"""Explicit seed command: python -m app.cli ingest [--tenant ID]"""

import argparse
import asyncio
import json

from app.core.tenants import bootstrap_tenants, demo_tenant_id
from app.db.session import dispose_engine
from app.services.ingest import bundled_files, ingest_files


async def _ingest(tenant_id: str) -> None:
    await bootstrap_tenants()
    result = await ingest_files(tenant_id, *bundled_files())
    print(json.dumps(result, indent=2))
    await dispose_engine()


def main() -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    ing = sub.add_parser("ingest", help="ingest the bundled export files (replay-safe)")
    ing.add_argument("--tenant", default=None, help="tenant id (default: demo tenant)")
    args = parser.parse_args()
    if args.command == "ingest":
        asyncio.run(_ingest(args.tenant or demo_tenant_id()))


if __name__ == "__main__":
    main()
