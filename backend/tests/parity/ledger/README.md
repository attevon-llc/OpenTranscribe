# Parity ledger

A deleted or renamed test needs a row here, in the commit that removes it.
`scripts/guards/check_parity_ledger.py` compares the test ids of every changed test file at a
base commit with the head and fails for an id that is gone and has no row.

- One file per work item: `be-7.tsv`, `tst-3.tsv`. Items running side by side never share a file.
- One row per line: `<old id><TAB><replacement id or reason>`; `#` lines are comments.
- Ids: Python `path::Class.test_name`, Rust `path::fn_name`, TypeScript `path::title`.
- At commit the guard reads the staged change; the phase exit runs it with
  `--base <the phase's base commit> --head HEAD`.
