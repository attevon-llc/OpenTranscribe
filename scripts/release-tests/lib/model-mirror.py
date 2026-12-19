#!/usr/bin/env python3
"""A read-only, loopback Hugging Face mirror of this host's engine model cache, for Scenario D.

Owner rule (2026-12-19): a pre-publish rehearsal never downloads from the internet what this host
already has. Scenario D still runs the SHIPPED downloader (`scripts/ops/download-models.sh`, so
`ot-engine models pull | convert | export-whisper | verify`) from an empty cache; only the place
the bytes come from changes. `models pull` takes its Hub base URL from `HF_ENDPOINT` and fetches
`<endpoint>/<repository>/resolve/<revision>/<name>` (engine/crates/ot-engine-server/src/models/
pull.rs; the URL layout is the Hub's documented `resolve` route), then checks every file against
the manifest's pinned size and sha256 exactly as it does against the Hub. This server answers that
route from `<source>/<set dir>/<set revision>/<name>` and nothing else.

A `source = "url"` set (vad, spacy, punkt-tab) is fetched from the file's own URL, which no
setting redirects, so `place-url-sets` copies those files into the empty cache first; `models
pull` then finds them at their pinned size and hash and skips them (its own check, not ours).
Every served and placed file is listed in the run's evidence.

Usage:
    model-mirror.py serve --manifest M --source DIR --port-file F --log F
    model-mirror.py place-url-sets --manifest M --source DIR --dest DIR [--optional-sets S]
Exit: 0 ok; 3 the local source lacks (or has a wrong-size copy of) a file the install provisions.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote


def load(manifest: Path) -> dict:
    """The parsed engine model manifest."""
    return tomllib.loads(manifest.read_text(encoding='utf-8'))


def provisioned(sets: dict, optional_sets: str = '') -> dict:
    """The sets a default install provisions, plus those OT_ENGINE_OPTIONAL_SETS names."""
    named = {n.strip() for n in optional_sets.split(',') if n.strip()}
    everything = named == {'all'}
    return {
        name: s
        for name, s in sets.items()
        if everything or name in named or not (s.get('optional') or 'acceptance' in s)
    }


def hub_routes(sets: dict, source: Path) -> dict[str, tuple[Path, int]]:
    """`<repository>/resolve/<revision>/<name>` -> (local file, pinned size), per Hub-sourced file."""
    routes: dict[str, tuple[Path, int]] = {}
    for model_set in sets.values():
        if model_set.get('source', 'hub') != 'hub':
            continue
        local_dir = source / model_set['dir'] / model_set['revision']
        for f in model_set['files']:
            repo = f.get('repository', model_set['repository'])
            rev = f.get('revision', model_set['revision'])
            routes[f'{repo}/resolve/{rev}/{f["name"]}'] = (local_dir / f['name'], f['size'])
    return routes


def make_handler(routes: dict[str, Path], log_path: Path) -> type[BaseHTTPRequestHandler]:
    """A GET-only handler that serves exactly the manifest's routes."""
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            key = unquote(self.path.split('?', 1)[0]).lstrip('/')
            path = routes.get(key)
            served = path is not None and path.is_file()
            with lock, log_path.open('a', encoding='utf-8') as log:
                log.write(f'{200 if served else 404}\t{key}\n')
            if path is None or not served:
                self.send_error(404, 'not in the local model source')
                return
            self.send_response(200)
            self.send_header('Content-Length', str(path.stat().st_size))
            self.send_header('Content-Type', 'application/octet-stream')
            self.end_headers()
            with path.open('rb') as body:
                shutil.copyfileobj(body, self.wfile, 1 << 20)

        def log_message(self, *_: object) -> None:
            return

    return Handler


def cmd_serve(args: argparse.Namespace) -> int:
    """Serve the Hub routes of the local cache until stopped; 3 when it lacks a provisioned file."""
    sets = load(Path(args.manifest))['sets']
    wanted = hub_routes(provisioned(sets, args.optional_sets), Path(args.source))
    # Refused before serving: a file the local source lacks would otherwise surface as a download
    # failure of the release, when it is a gap in this host's cache (not measured).
    missing = [k for k, (p, size) in wanted.items() if not p.is_file() or p.stat().st_size != size]
    if missing:
        print(f'the local model source {args.source} lacks: {", ".join(missing)}', file=sys.stderr)
        return 3
    routes = {key: path for key, (path, _) in hub_routes(sets, Path(args.source)).items()}
    server = ThreadingHTTPServer((args.host, 0), make_handler(routes, Path(args.log)))
    Path(args.port_file).write_text(f'{server.server_address[1]}\n', encoding='utf-8')
    server.serve_forever()
    return 0


def cmd_place(args: argparse.Namespace) -> int:
    """Copy the URL-sourced sets' files into the empty cache; 3 when the local source lacks one."""
    manifest = load(Path(args.manifest))
    source, dest, missing = Path(args.source), Path(args.dest), []
    for name, model_set in sorted(provisioned(manifest['sets'], args.optional_sets).items()):
        if model_set.get('source', 'hub') != 'url':
            continue
        rel = Path(model_set['dir']) / model_set['revision']
        for f in model_set['files']:
            src = source / rel / f['name']
            if not src.is_file():
                missing.append(f'{name}/{f["name"]}')
                continue
            target = dest / rel / f['name']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
            print(f'{name}\t{f["name"]}\tpre-placed from {src}')
    if missing:
        print(f'the local model source {source} lacks: {", ".join(missing)}', file=sys.stderr)
        return 3
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run one subcommand; the exit codes are in the module docstring."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    sub = parser.add_subparsers(dest='command', required=True)
    serve = sub.add_parser('serve')
    serve.add_argument('--manifest', required=True)
    serve.add_argument('--source', required=True)
    serve.add_argument('--port-file', required=True)
    serve.add_argument('--log', required=True)
    serve.add_argument('--host', default='127.0.0.1')
    serve.add_argument('--optional-sets', default='')
    place = sub.add_parser('place-url-sets')
    place.add_argument('--manifest', required=True)
    place.add_argument('--source', required=True)
    place.add_argument('--dest', required=True)
    place.add_argument('--optional-sets', default='')
    args = parser.parse_args(argv)
    return cmd_serve(args) if args.command == 'serve' else cmd_place(args)


if __name__ == '__main__':
    sys.exit(main())
