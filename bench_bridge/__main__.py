# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""`python -m bench_bridge ...` runs the command line."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
