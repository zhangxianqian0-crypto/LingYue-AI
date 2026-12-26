#!/bin/bash
cd "$(dirname "$0")" || exit 1
exec .local-tools/bin/python scripts/local_mac.py stop
