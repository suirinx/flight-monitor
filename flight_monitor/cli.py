"""Console entry point for `flight-monitor` CLI."""
from __future__ import annotations

from flight_monitor import ensure_scripts_on_path


def main(argv: list[str] | None = None) -> int:
    ensure_scripts_on_path()
    import flight_cli

    return int(flight_cli.main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
