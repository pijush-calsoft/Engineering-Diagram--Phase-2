"""MCP server wrappers for the blocks (plan §2.2, §3; ADR-0012): one tool per block, stdio only."""

from edp_mcp.server import LIST_BLOCKS, build_server

__all__ = ["LIST_BLOCKS", "build_server"]
