"""Console entry point for `flight-monitor` CLI."""
from __future__ import annotations

import sys

from flight_monitor import ensure_scripts_on_path


def _configure_utf8_stdio() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is None or not hasattr(stream, "reconfigure"):
            continue
        try:
            enc = (getattr(stream, "encoding", "") or "").lower().replace("_", "-")
            if enc != "utf-8":
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    ensure_scripts_on_path()
    import flight_cli

    return int(flight_cli.main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
