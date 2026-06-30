#!/usr/bin/env python3
"""
Entry point.

Usage:
    python run.py [config.yaml]

See README.md for full setup instructions (service accounts, domain-wide
delegation, user mapping CSV).
"""
import sys

from migrator.migrate import main

if __name__ == "__main__":
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"
    main(config_path)
