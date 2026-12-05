"""Allow running the CLI via `python -m scraper_toolkit`."""
import sys
from scraper_toolkit.cli import main

if __name__ == "__main__":
    sys.exit(main())
