"""Allow running Cryspike with ``python -m cryspike``."""

from __future__ import annotations

from cryspike.cli import main

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
