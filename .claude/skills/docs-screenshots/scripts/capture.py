#!/usr/bin/env python3
"""Capture one docs-site screenshot from a running OpenTranscribe stack.

Run with the repo's pinned interpreter (playwright 1.65.2 lives there):

    backend/venv/bin/python .claude/skills/docs-screenshots/scripts/capture.py \\
        <category> <name> [--path /gallery] [--crop SELECTOR] [--theme light|dark] \\
        [--viewport 1280x800] [step ...]

Environment: APP_URL (default http://localhost:5173), E2E_ADMIN_EMAIL, E2E_ADMIN_PASSWORD
(defaults admin@example.com / password, dev stacks only).

Steps run in order after login and navigation, before the shot:
    goto:/path        click:SELECTOR       fill:SELECTOR:TEXT
    press:KEY         hover:SELECTOR       wait:MS
    wait-for:SELECTOR (visible)            upload:SELECTOR:FILE (set a file input)
    eval:JS (run a JavaScript expression in the page, e.g. lift a modal's max-height)

The PNG is written to docs-site/static/img/screenshots/<category>/<name>.png (or --out-dir),
quantized and shrunk to stay under --max-kb (default 200).
"""

from __future__ import annotations

import argparse
import io
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image

if TYPE_CHECKING:
    from playwright.sync_api import FloatRect, Page

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_OUT = REPO_ROOT / 'docs-site' / 'static' / 'img' / 'screenshots'
VIEWPORT_RE = re.compile(r'^(\d{3,5})x(\d{3,5})$')
STEP_KINDS = {'goto', 'click', 'fill', 'press', 'hover', 'wait', 'wait-for', 'upload', 'eval'}


def parse_viewport(value: str) -> tuple[int, int]:
    match = VIEWPORT_RE.match(value)
    if not match:
        raise argparse.ArgumentTypeError('expected WIDTHxHEIGHT, e.g. 1280x800')
    return int(match.group(1)), int(match.group(2))


def parse_step(step: str) -> tuple[str, list[str]]:
    kind, _, rest = step.partition(':')
    if kind not in STEP_KINDS or not rest:
        raise ValueError(f'bad step {step!r}: kinds are {", ".join(sorted(STEP_KINDS))}')
    if kind in {'fill', 'upload'}:
        selector, sep, text = rest.rpartition(':')
        if not sep or not selector:
            raise ValueError(f'{kind} needs {kind}:SELECTOR:VALUE, got {step!r}')
        return kind, [selector, text]
    return kind, [rest]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('category', help='subfolder, e.g. gallery, chat, settings')
    parser.add_argument('name', help='file stem, NN-kebab-case (no .png)')
    parser.add_argument('steps', nargs='*', help='steps, see module docstring')
    parser.add_argument('--path', default='/', help='route to open after login (default /)')
    parser.add_argument('--viewport', type=parse_viewport, default=(1280, 800))
    parser.add_argument('--crop', metavar='SELECTOR', help='screenshot this element only')
    parser.add_argument('--padding', type=int, default=24, help='px around --crop (default 24)')
    parser.add_argument('--theme', choices=('dark', 'light'), default='dark')
    parser.add_argument('--max-kb', type=int, default=200)
    parser.add_argument(
        '--out-dir', type=Path, default=DEFAULT_OUT, help='root dir; category is appended'
    )
    parser.add_argument('--no-login', action='store_true', help='skip login (auth screens)')
    parser.add_argument('--headed', action='store_true', help='show the browser (needs DISPLAY)')
    parser.add_argument('--dry-run', action='store_true', help='print the plan, launch nothing')
    return parser


def shrink_png(raw: bytes, max_bytes: int) -> bytes:
    """Quantize to a palette, stepping the colour count down until under max_bytes."""
    image = Image.open(io.BytesIO(raw)).convert('RGB')
    best = raw
    for colors in (256, 128, 64, 32):
        buf = io.BytesIO()
        image.quantize(
            colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
        ).save(buf, 'PNG', optimize=True)
        best = buf.getvalue()
        if len(best) <= max_bytes:
            return best
    return best


def padded_clip(box: FloatRect, pad: int) -> FloatRect:
    """Expand an element box by pad, clamped to the page's left/top edge."""
    x = max(box['x'] - pad, 0)
    y = max(box['y'] - pad, 0)
    return {
        'x': x,
        'y': y,
        'width': box['width'] + pad * 2 - (x - (box['x'] - pad)),
        'height': box['height'] + pad * 2 - (y - (box['y'] - pad)),
    }


def run_steps(page: Page, steps: list[tuple[str, list[str]]]) -> None:
    for kind, args in steps:
        if kind == 'goto':
            page.goto(os.environ['APP_URL'].rstrip('/') + args[0])
        elif kind == 'click':
            page.locator(args[0]).first.click()
        elif kind == 'fill':
            page.locator(args[0]).first.fill(args[1])
        elif kind == 'eval':
            page.evaluate(args[0])
        elif kind == 'upload':
            page.locator(args[0]).first.set_input_files(args[1])
        elif kind == 'press':
            page.keyboard.press(args[0])
        elif kind == 'hover':
            page.locator(args[0]).first.hover()
        elif kind == 'wait':
            page.wait_for_timeout(int(args[0]))
        elif kind == 'wait-for':
            page.locator(args[0]).first.wait_for(state='visible')


def capture(args: argparse.Namespace, steps: list[tuple[str, list[str]]], target: Path) -> None:
    from playwright.sync_api import sync_playwright  # heavy; keep --help/--dry-run light

    app_url = os.environ['APP_URL'].rstrip('/')
    width, height = args.viewport
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headed)
        try:
            context = browser.new_context(
                viewport={'width': width, 'height': height},
                device_scale_factor=1,
                color_scheme=args.theme,
            )
            # The app reads localStorage "theme" before first paint (frontend/src/stores/app/theme.js).
            context.add_init_script(f"localStorage.setItem('theme', '{args.theme}')")
            page = context.new_page()
            page.set_default_timeout(30_000)
            if not args.no_login:
                page.goto(app_url + '/login')
                page.locator('#email').fill(os.environ.get('E2E_ADMIN_EMAIL', 'admin@example.com'))
                page.locator('#password').fill(os.environ.get('E2E_ADMIN_PASSWORD', 'password'))
                page.locator('button[type=submit]').click()
                page.wait_for_url(lambda url: '/login' not in url)
            page.goto(app_url + args.path)
            page.wait_for_load_state('networkidle')
            run_steps(page, steps)
            page.wait_for_timeout(500)  # let transitions finish
            if args.crop:
                locator = page.locator(args.crop).first
                locator.wait_for(state='visible')
                locator.scroll_into_view_if_needed()
                box = locator.bounding_box()
                if box is None:
                    raise RuntimeError(f'--crop {args.crop!r} has no bounding box')
                # Locator.screenshot() has no padding option; clip the page instead.
                raw = page.screenshot(clip=padded_clip(box, args.padding), full_page=True)
            else:
                raw = page.screenshot()
        finally:
            browser.close()
    data = shrink_png(raw, args.max_kb * 1024)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    print(f'-> {target} ({len(data) // 1024} KB)')


def main() -> int:
    args = build_parser().parse_intermixed_args()
    try:
        steps = [parse_step(s) for s in args.steps]
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    os.environ.setdefault('APP_URL', 'http://localhost:5173')
    target = args.out_dir / args.category / f'{args.name}.png'
    if args.dry_run:
        print(f'target:   {target}')
        print(f'app:      {os.environ["APP_URL"]}  path {args.path}  login={not args.no_login}')
        print(f'viewport: {args.viewport[0]}x{args.viewport[1]}  theme {args.theme}')
        print(f'crop:     {args.crop or "full window"} (padding {args.padding})')
        for kind, a in steps:
            print(f'step:     {kind} {a}')
        return 0
    capture(args, steps, target)
    return 0


if __name__ == '__main__':
    sys.exit(main())
