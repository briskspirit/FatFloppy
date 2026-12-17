#!/usr/bin/env python3
"""
Main entry point for the FatFloppy application.
"""

import os
import sys

if sys.platform == "darwin":
    os.environ["RESOURCE_NAME"] = "FatFloppy"

from logging import Logger

from fatfloppy.core.utils.logging_config import get_logger, setup_logger

logger: Logger = get_logger()


def main() -> None:
    """Initializes and starts the FatFloppy application."""
    if len(sys.argv) == 3 and sys.argv[1] == "--check-bundle":
        from pathlib import Path

        from fatfloppy.bundle_check import run_check

        sys.exit(run_check(Path(sys.argv[2])))

    setup_logger()
    logger.info("Starting FatFloppy application")
    try:
        from fatfloppy.gui import run_gui

        logger.info("Starting GUI mode")
        run_gui()
    except ImportError as e:
        logger.critical(f"Failed to import and run the GUI module: {e}")
        # Exit non-zero so callers/CI see the failure instead of a silent exit 0.
        sys.exit(1)
    except Exception as e:
        logger.critical(
            f"An unexpected error occurred during application startup: {e}",
            exc_info=True,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
