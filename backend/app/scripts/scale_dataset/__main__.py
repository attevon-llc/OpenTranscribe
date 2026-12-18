"""Entry point: ``python -m app.scripts.scale_dataset <subcommand>`` (see ``cli_args.py`` for them).

Every subcommand except ``plan`` refuses a target whose host and ports are not the ones
``scripts/bench/scale-data.sh`` (or the throwaway-db provisioner) proved isolated; there is no override flag.
"""

import sys

from app.scripts.scale_dataset.cli import main

if __name__ == "__main__":
    sys.exit(main())
