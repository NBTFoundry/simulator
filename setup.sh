#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Sets the simulator up, or updates it: ./setup.sh --help
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null ||
	{ echo "setup: Python 3.9 or later is needed" >&2; exit 1; }
exec "$(dirname -- "$0")/bin/nbt-sim" setup "$@"
