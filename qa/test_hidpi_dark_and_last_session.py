#!/usr/bin/env python3
"""Compatibility forwarder to `qa/test_hidpi_2x_slim_tab.py` for the v2 slim 120x16 tab.

The legacy 320x76 red-LED regression script remains preserved in git history at commit
`d707b2b` alongside its immutable historical proof artifacts under `qa/results/`.
"""

from __future__ import annotations

import sys

from test_hidpi_2x_slim_tab import main


if __name__ == "__main__":
    sys.exit(main())
