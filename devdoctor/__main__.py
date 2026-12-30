"""Allow running the CLI with ``python -m devdoctor``."""

from devdoctor.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
