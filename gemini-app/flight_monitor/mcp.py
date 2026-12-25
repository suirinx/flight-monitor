"""Console entry point for `flight-monitor-mcp` stdio MCP server."""
from __future__ import annotations

from flight_monitor import ensure_scripts_on_path


def main() -> int:
    ensure_scripts_on_path()
    import mcp_server

    return int(mcp_server.serve_stdio())


if __name__ == "__main__":
    raise SystemExit(main())
