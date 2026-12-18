"""Apply one mutmut diff (read from stdin, `mutmut show <id>` format) to live source.

Extracted from `run-mutation-tests.sh`'s `_verify_survivor_locked` so it can be exercised
directly by a regression test (`scripts/test/selftests/test-verify-apply-mutant.sh`) without booting
mutmut or the auth test suite. Behaviour is unchanged from the inline version this replaced;
see that test file's header for the bug this fixes (issue #459).

Env vars (both required):
    MUT_TARGET -- absolute path of the file to mutate in place.
    MUT_FUNC   -- the mutant's function name, mutmut's own encoding: a bare name for a
                  top-level function (`_get_store`), or `ǁ`-joined (U+01C1) for a class
                  method (`ǁInMemoryStoreǁdelete` -> class InMemoryStore, method delete).

Stdout (exactly one line, matched by the caller):
    APPLIED             -- the file was patched.
    NODIFF              -- `mutmut show` produced no usable diff (nothing to apply).
    AMBIGUOUS <n>        -- the context block matched `n` times (0 or >1), not applied.
"""

import ast
import os
import pathlib
import sys

_FuncNode = ast.FunctionDef | ast.AsyncFunctionDef


def _parse_diff(show: list[str]) -> tuple[list[str], list[str]]:
    """Split a `mutmut show` diff into its old and new line lists."""
    old: list[str] = []
    new: list[str] = []
    for line in show:
        if line.startswith(('---', '+++', '@@', '#')):
            continue
        if line.startswith('-'):
            old.append(line[1:])
        elif line.startswith('+'):
            new.append(line[1:])
        else:
            old.append(line[1:] if line.startswith(' ') else line)
            new.append(line[1:] if line.startswith(' ') else line)
    return old, new


def _find_function(tree: ast.AST, parts: list[str]) -> _FuncNode | None:
    """The method (two parts) or top-level-named function (one part) mutmut named, if any."""
    if len(parts) == 2:
        class_name, method_name = parts
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == class_name:
                for child in node.body:
                    if isinstance(child, _FuncNode) and child.name == method_name:
                        return child
                return None
    elif len(parts) == 1:
        (fname,) = parts
        for node in ast.walk(tree):
            if isinstance(node, _FuncNode) and node.name == fname:
                return node
    return None


def _narrow(source: str, want: str) -> tuple[int, int, str]:
    """Return ``(lo, hi, indent)``: the source span of the mutated function and its def indent.

    Narrowing to the mutated function/method means a context block shared by two
    near-duplicate functions is no longer ambiguous. `want` is `ǁ`-joined for a class method
    and bare for a top-level function -- mutmut's own naming scheme.
    """
    lo, hi = 0, len(source)
    if not want:
        return lo, hi, ''
    lines = source.splitlines(keepends=True)
    offsets: list[int] = []
    run = 0
    for line in lines:
        offsets.append(run)
        run += len(line)
    offsets.append(run)
    target_node = _find_function(ast.parse(source), [p for p in want.split('ǁ') if p])
    if target_node is None:
        return lo, hi, ''
    lo = offsets[target_node.lineno - 1]
    # end_lineno is None only for a node built without location info (e.g. via
    # ast.parse's own fallback for a syntax error); a node reached via ast.walk
    # over ast.parse's normal output always has one.
    end_lineno = target_node.end_lineno if target_node.end_lineno is not None else len(lines)
    hi = offsets[min(end_lineno, len(lines))]
    # mutmut prints the diff dedented to the OWN frame of the function/method
    # body -- a class method is reported as if `def name(...)` started at column
    # 0, stripping exactly the indentation of the class. Re-indent the diff text
    # by the real column offset of the def (0 for a top-level function, so this
    # is a no-op there) before matching it against the actual, un-dedented file.
    return lo, hi, ' ' * target_node.col_offset


def main() -> None:
    """Apply one mutation to its source file for the verification run."""
    old, new = _parse_diff(sys.stdin.read().splitlines())

    if not old or old == new:
        print('NODIFF')
        return

    old_block, new_block = '\n'.join(old), '\n'.join(new)
    target = pathlib.Path(os.environ['MUT_TARGET'])
    source = target.read_text()

    lo, hi, indent = _narrow(source, os.environ.get('MUT_FUNC', ''))

    if indent:
        old_block = '\n'.join(indent + line if line else line for line in old_block.split('\n'))
        new_block = '\n'.join(indent + line if line else line for line in new_block.split('\n'))

    region = source[lo:hi]
    count = region.count(old_block)
    if count != 1:
        # Fall back to the whole file (same indentation, still deterministic when the
        # AST located the node above): mutmut names nested/decorated helpers in ways
        # ast may not match, and a whole-file unique match is still unambiguous.
        count = source.count(old_block)
        if count != 1:
            print(f'AMBIGUOUS {count}')
            return
        target.write_text(source.replace(old_block, new_block))
        print('APPLIED')
        return

    target.write_text(source[:lo] + region.replace(old_block, new_block) + source[hi:])
    print('APPLIED')


if __name__ == '__main__':
    main()
