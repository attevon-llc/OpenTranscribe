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

Manifest mode captures one requirement group of docs-site/static/img/screenshots/shots.toml;
one group per call (capture-group.sh runs the group's setup script around this):

    ... capture.py --manifest docs-site/static/img/screenshots/shots.toml \\
        --seed-bundle <bundle id> --commit $(git rev-parse --short HEAD) [--only id,id] [--requires none,llm]

Every written shot is stamped in provenance.tsv (commit, seed bundle id, UTC). A non-PNG asset
such as the hero GIF is stamped with: capture.py --stamp ../opentranscribe-workflow.gif
--shot-id hero-workflow --seed-bundle <id>.

The PNG is written to docs-site/static/img/screenshots/<category>/<name>.png (or --out-dir),
quantized and shrunk to stay under --max-kb (default 200).
"""

from __future__ import annotations

import argparse
import copy
import datetime
import io
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import manifest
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
    parser.add_argument(
        'category', nargs='?', help='subfolder, e.g. gallery, chat, settings (single shot)'
    )
    parser.add_argument('name', nargs='?', help='file stem, NN-kebab-case (no .png)')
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
    parser.add_argument('--manifest', type=Path, help='capture the set listed in this shots.toml')
    parser.add_argument('--only', default='', help='manifest mode: comma-separated shot ids')
    parser.add_argument('--requires', default='', help='manifest mode: comma-separated groups')
    parser.add_argument('--seed-bundle', default=os.environ.get('DOCS_SEED_BUNDLE_ID', ''))
    parser.add_argument(
        '--commit',
        default=os.environ.get('DOCS_CAPTURE_COMMIT', ''),
        help='git rev-parse --short HEAD',
    )
    parser.add_argument('--stack', default=os.environ.get('DOCS_STACK', ''), help='stack label')
    parser.add_argument('--stamp', metavar='PATH', help='only stamp provenance for this file')
    parser.add_argument('--shot-id', default='-', help='with --stamp: the shot id')
    parser.add_argument('--pages', default='-', help='with --stamp: pages that show it')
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
        group = getattr(args, 'shot_requires', 'none')
        chromium_args, storage_state = manifest.launch_options(
            group, os.environ.get('DOCS_FRESH_NAME', 'docs'), REPO_ROOT
        )
        browser = pw.chromium.launch(headless=not args.headed, args=chromium_args)
        try:
            context = browser.new_context(
                storage_state=storage_state,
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


def split_csv(value: str) -> set[str]:
    return {v.strip() for v in value.split(',') if v.strip()}


def stamp_row(args: argparse.Namespace, rel: str, shot_id: str, pages: str, vt: str) -> None:
    """Record commit, seed bundle id and UTC for one image in provenance.tsv."""
    commit = args.commit
    now = datetime.datetime.now(datetime.UTC)
    manifest.stamp(
        args.out_dir / 'provenance.tsv',
        {
            'path': rel,
            'shot_id': shot_id,
            'pages': pages,
            'source_commit': commit,
            'stack': args.stack or '-',
            'date': now.strftime('%Y-%m-%d'),
            'viewport_theme': vt,
            'commit': commit,
            'seed_bundle': args.seed_bundle,
            'utc': now.strftime('%Y-%m-%dT%H:%M:%SZ'),
        },
    )


def run_manifest(args: argparse.Namespace) -> int:
    try:
        shots = manifest.load_manifest(args.manifest)
        groups = manifest.select(shots, split_csv(args.only), split_csv(args.requires))
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 2
    if not args.dry_run and not (args.seed_bundle and args.commit):
        print('manifest mode needs --seed-bundle and --commit (or the env vars)', file=sys.stderr)
        return 2
    os.environ.setdefault('APP_URL', 'http://localhost:5173')
    for group, members in groups.items():
        # A GIF is assembled from captured scenes by capture-gif.sh; a screenshot of its route is not it.
        members = [shot for shot in members if not shot.file.endswith('.gif')]
        print(f'== group {group}: {len(members)} shot(s)')
        if args.dry_run:
            for shot in members:
                shot_args = shot_namespace(args, shot)
                print(f'shot:     {shot.id} -> {args.out_dir / shot.file}')
                print(f'          path {shot_args.path} theme {shot.theme} crop {shot.crop}')
            continue
        for shot in members:
            shot_args = shot_namespace(args, shot)
            steps = [parse_step(a) for a in shot.actions]
            capture(shot_args, steps, args.out_dir / shot.file)
            stamp_row(
                args, shot.file, shot.id, ';'.join(shot.pages), f'{shot.viewport} {shot.theme}'
            )
    return 0


def shot_namespace(args: argparse.Namespace, shot: manifest.Shot) -> argparse.Namespace:
    shot_args = copy.copy(args)
    shot_args.path = shot.route
    shot_args.shot_requires = shot.requires
    shot_args.theme = shot.theme
    shot_args.crop = shot.crop
    shot_args.viewport = parse_viewport(shot.viewport)
    return shot_args


def main() -> int:
    args = build_parser().parse_intermixed_args()
    if args.stamp:
        if not (args.seed_bundle and args.commit):
            print('--stamp needs --seed-bundle and --commit', file=sys.stderr)
            return 2
        stamp_row(args, args.stamp, args.shot_id, args.pages, 'gif')
        return 0
    if args.manifest:
        return run_manifest(args)
    if not args.category or not args.name:
        print('give <category> <name>, or --manifest', file=sys.stderr)
        return 2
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
    if args.seed_bundle and args.commit:
        stamp_row(
            args,
            f'{args.category}/{args.name}.png',
            args.name,
            '-',
            f'{args.viewport[0]}x{args.viewport[1]} {args.theme}',
        )
    return 0


if __name__ == '__main__':
    sys.exit(main())
