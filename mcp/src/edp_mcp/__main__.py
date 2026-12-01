"""Serve the block tools over stdio: ``python -m edp_mcp --data-dir var/mcp`` (ADR-0012, OD-69).

stdio only: the server opens no network listener (local POC, OD-21). The MCP client starts this
process and talks over its stdin and stdout; logs go to stderr.

Blocks built through the entry point find the local Data Fabric through ``EDP_DATA_DIR``, as with the
orchestrator CLI and console (ADR-0008). ``--data-dir`` sets it; otherwise it must already be set.
"""

import argparse
import os
import sys
from pathlib import Path

import anyio
from mcp.server.stdio import stdio_server

from edp_mcp.server import build_server


async def _serve() -> None:
    server = build_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m edp_mcp", description=__doc__.splitlines()[0])
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="local data folder the blocks share (sets EDP_DATA_DIR); required unless EDP_DATA_DIR is set",
    )
    args = parser.parse_args(argv)
    if args.data_dir is not None:
        args.data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["EDP_DATA_DIR"] = str(args.data_dir.resolve())
    if not os.environ.get("EDP_DATA_DIR"):
        print("edp_mcp: give --data-dir or set EDP_DATA_DIR (the local Data Fabric folder)", file=sys.stderr)
        return 2
    anyio.run(_serve)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
