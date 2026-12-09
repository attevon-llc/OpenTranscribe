"""Entry point: ``python -m app.scripts.scale_dataset <subcommand>`` (see ``cli_args.py`` for them).

Every subcommand except ``plan`` refuses a target that is not declared isolated (``--fresh NAME`` or
``--throwaway-db``) or that resolves to the shared dev stack; there is no override flag.
"""

import sys

from app.scripts.scale_dataset.cli import main

if __name__ == "__main__":
    sys.exit(main())
