"""Launch the Everypixel MCP server relative to this checkout."""

from __future__ import annotations

from pathlib import Path

from everypixel_mcp.mcp_server import run_server

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    run_server(project_root=ROOT)


if __name__ == "__main__":
    main()
