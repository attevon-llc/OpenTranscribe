"""``--surface search``: score and time the Search page, not the chat retrieval (#1076 S1).

The chat benchmark drives ``retrieve_chunks``; the Search page drives
``HybridSearchService.search``, which collapses chunks into files and fuses over a
different window, so one number does not characterise the other. This scores the
service the UI calls, at file level, per mode the UI offers (``hybrid`` and
``keyword``; the endpoint rejects any other, and the service treats every non-keyword
mode as hybrid, so a ``semantic`` row would be a duplicate of ``hybrid``).

Outputs, next to the chat benchmark's:

* ``metrics.json`` / ``metrics.md``: deterministic quality. Every row carries its
  licence tier; ``metrics.md`` lists Tier A rows only, the publishable table.
* ``latency.json`` (only with ``--latency N``): p50/p95 per mode for page 1, page 5 and
  a browse (empty query). Wall-clock numbers cannot be byte-identical, so they live in
  their own file, like ``runinfo.json``.
* ``--gate-against <baseline dir>``: the ratchet in :mod:`rag_bench.search_gate`.
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from rag_bench.config import DEFAULT_BASELINE_ROOT, logger
from rag_bench.fusion import build_fusion
from rag_bench.query_classes import operator_violations
from rag_bench.relevance_arms import apply_relevance_arms
from rag_bench.scoring import latency_summary
from rag_bench.search_gate import latency_violations, quality_violations
from rag_bench.slo import slo_violations

SURFACE_MODES = ('keyword', 'hybrid')
FILES_PER_QUERY = 50
LATENCY_PAGE_SIZE = 20
DEEP_PAGE = 5
VERY_DEEP_PAGE = 20
SUGGEST_PREFIX_CHARS = 3
GATE_EXIT = 4


def render_tier_a_table(rows: list[dict[str, Any]], names: list[str]) -> str:
    """The publishable table: Tier A rows only, one block per mode."""
    header = ['mode', 'corpus', 'class', 'n', 'unans.'] + names
    lines = ['| ' + ' | '.join(header) + ' |', '|' + '|'.join(['---'] * len(header)) + '|']
    for row in rows:
        if row['license_tier'] != 'A':
            continue
        cells = [row['mode'], row['corpus'], row['query_class'], str(row['queries'])]
        cells.append(str(row['unanswered']))
        cells += [f'{row["metrics"].get(name, 0.0):.4f}' for name in names]
        lines.append('| ' + ' | '.join(cells) + ' |')
    return '\n'.join(lines) + '\n'


def _timed(search: Any, query: str, page: int, mode: str) -> float:
    started = time.perf_counter()
    search(query, page=page, page_size=LATENCY_PAGE_SIZE, search_mode=mode)
    return (time.perf_counter() - started) * 1000.0


def measure_latency(
    search: Any,
    queries: list[str],
    samples: int,
    workers: int,
    *,
    syntax_queries: list[str] | None = None,
    extra_shapes: dict[str, Callable[[int], Any]] | None = None,
) -> dict[str, Any]:
    """p50/p95 per mode for page 1, page 5, page 20 and a browse, ``samples`` calls each.

    ``syntax_queries`` adds a per-mode ``syntax`` shape (operator queries). ``extra_shapes``
    are mode-less shapes (facets, suggest, in-file, ...): each maps a sample index to one
    timed call and lands under ``shapes`` in the result.
    """
    modes: dict[str, Any] = {}
    cycled = [queries[i % len(queries)] for i in range(samples)]
    for mode in SURFACE_MODES:
        shapes = {
            'page1': [(q, 1) for q in cycled],
            f'page{DEEP_PAGE}': [(q, DEEP_PAGE) for q in cycled],
            'deep': [(q, VERY_DEEP_PAGE) for q in cycled],
            'browse': [('', 1)] * samples,
        }
        if syntax_queries:
            shapes['syntax'] = [
                (syntax_queries[i % len(syntax_queries)], 1) for i in range(samples)
            ]
        modes[mode] = {}
        for shape, calls in shapes.items():
            with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                durations = list(pool.map(lambda c, m=mode: _timed(search, c[0], c[1], m), calls))
            modes[mode][shape] = latency_summary(durations, workers)
    result: dict[str, Any] = {'concurrency': workers, 'samples_per_shape': samples, 'modes': modes}
    if extra_shapes:
        result['shapes'] = {
            name: latency_summary(_time_calls(call, samples, workers), workers)
            for name, call in sorted(extra_shapes.items())
        }
    return result


def _time_calls(call: Callable[[int], Any], samples: int, workers: int) -> list[float]:
    def timed(index: int) -> float:
        started = time.perf_counter()
        call(index)
        return (time.perf_counter() - started) * 1000.0

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(timed, range(samples)))


def _extra_shapes(
    service: Any, user_id: int, organization_id: int | None, queries: list, qrels: dict
) -> dict[str, Callable[[int], Any]]:
    """The mode-less latency shapes, each timed through the service function its endpoint calls.

    The SLO file lists only shapes that can be timed through a real service function.
    """
    from app.services.search.did_you_mean import get_did_you_mean
    from app.services.search.suggestions import get_suggestions

    def facets(_index: int) -> Any:
        return service.get_facets('', user_id=user_id, organization_id=organization_id)

    def suggest(index: int) -> Any:
        return get_suggestions(
            queries[index % len(queries)].text[:SUGGEST_PREFIX_CHARS],
            user_id,
            organization_id=organization_id,
        )

    def didyoumean(index: int) -> Any:
        return get_did_you_mean(
            queries[index % len(queries)].text, user_id, organization_id=organization_id
        )

    def infile(index: int) -> Any:
        query = queries[index % len(queries)]
        file_uuid = sorted(qrels[query.query_id])[0]
        return service.search(
            query.text,
            user_id,
            page_size=LATENCY_PAGE_SIZE,
            file_uuid=file_uuid,
            organization_id=organization_id,
        )

    return {'facets': facets, 'suggest': suggest, 'didyoumean': didyoumean, 'infile': infile}


def parse_tenant(value: str) -> int | None:
    """``org:<id>`` -> that organization id; ``personal`` -> None (the personal scope)."""
    if value == 'personal':
        return None
    prefix, _, org_id = value.partition(':')
    if prefix == 'org' and org_id.isdigit():
        return int(org_id)
    raise ValueError(f"--tenant must be 'personal' or 'org:<id>', got {value!r}")


def tenant_record(value: str) -> dict[str, Any]:
    """The tenant a run was driven as, for ``metrics.json``'s ``index`` block.

    A number that does not name its tenant is not comparable. The embedding space key and
    fingerprint join this record when per-tenant spaces exist (#978 phase 2).
    """
    return {'tenant': value, 'organization_id': parse_tenant(value)}


def make_search(
    service: Any, user_id: int, organization_id: int | None, fusion: Any
) -> Callable[..., Any]:
    """The one call the surface scores and times: ``HybridSearchService.search`` for this run.

    ``fusion`` is the run's ``--fusion`` arm (None = the deployment's default). It is passed on
    every call: a flag that was parsed and not forwarded would score the default pipeline under
    the arm's name.
    """

    def search(query: str, *, page: int, page_size: int, search_mode: str) -> Any:
        return service.search(
            query,
            user_id,
            page=page,
            page_size=page_size,
            search_mode=search_mode,
            fusion=fusion,
            organization_id=organization_id,
        )

    return search


def arm_record(knobs: dict[str, Any], fusion: Any) -> dict[str, Any]:
    """Every relevance knob in force and the fusion pipeline's slug, for ``metrics.json``.

    Recorded for the control too, so a baseline and an arm differ by a visible value.
    """
    from app.services.search.fusion import FusionConfig

    return {**knobs, 'fusion': (fusion or FusionConfig.default()).slug()}


def run_search_surface(  # a CLI stage, read top to bottom
    args: argparse.Namespace,
    loaded: Any,
    user_id: int,
    client: Any,
    settings: Any,
    index_state: dict[str, Any],
    target: Any,
) -> int:
    """Score the search surface against the gold file relevance judgements and return an exit code."""
    from tests.eval.harness import index_reader
    from tests.eval.harness import metrics as metrics_mod
    from tests.eval.harness import report as report_mod
    from tests.eval.harness.file_qrels import FILE_MEASURES, file_run, gold_file_qrels

    from app.services.search.hybrid_search_service import HybridSearchService

    knobs = apply_relevance_arms(args, settings)
    fusion = build_fusion(args)
    service = HybridSearchService()
    organization_id = parse_tenant(args.tenant)
    search = make_search(service, user_id, organization_id, fusion)

    queries = []
    qrels: dict[str, dict[str, int]] = {}
    for _key, corpus, _turns, corpus_queries in loaded:
        corpus_queries.sort(key=lambda query: query.query_id)
        if args.limit_queries:
            corpus_queries = corpus_queries[: args.limit_queries]
        indexed = index_reader.fetch_chunks(
            client, settings.OPENSEARCH_CHUNKS_INDEX, corpus.file_uuids
        )
        for query in corpus_queries:
            if query.scored_on != 'retrieval':
                continue
            judged = gold_file_qrels((span.file_uuid for span in query.spans), indexed.keys())
            if judged:
                qrels[query.query_id] = judged
                queries.append(query)
    if not queries:
        raise SystemExit('No scoreable queries — nothing to measure.')

    def ranked_files(query: Any, mode: str) -> tuple[str, list]:
        response = search(query.text, page=1, page_size=FILES_PER_QUERY, search_mode=mode)
        returned_files[mode][query.query_id] = {hit.file_uuid for hit in response.results}
        return query.query_id, file_run(hit.file_uuid for hit in response.results)

    returned_files: dict[str, dict[str, set[str]]] = {mode: {} for mode in SURFACE_MODES}
    modes: dict[str, Any] = {}
    flat_rows: list[dict[str, Any]] = []
    for mode in SURFACE_MODES:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            run = dict(pool.map(lambda q, m=mode: ranked_files(q, m), queries))
        result = metrics_mod.evaluate(qrels, run, measures=FILE_MEASURES)
        rows = report_mod.build_rows(queries, result)
        modes[mode] = {
            'rows': rows,
            'per_query': report_mod.build_retrieval_per_query(queries, result),
        }
        flat_rows += [{**row, 'mode': mode} for row in rows]
        logger.info('search/%s: %s', mode, {k: round(v, 4) for k, v in result.aggregate.items()})

    results = {
        'surface': 'search',
        'control_name': args.control_name,
        'unit': 'file',
        'measures': dict(FILE_MEASURES),
        'files_per_query': FILES_PER_QUERY,
        'index': {
            **index_state,
            **tenant_record(args.tenant),
            'relevance_arm': arm_record(knobs, fusion),
        },
        'queries_scored': len(queries),
        'modes': modes,
    }
    out_dir = Path(args.out) if args.out else DEFAULT_BASELINE_ROOT / args.control_name
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'metrics.json').write_text(report_mod.dumps(results), encoding='utf-8')
    table = render_tier_a_table(flat_rows, list(FILE_MEASURES))
    (out_dir / 'metrics.md').write_text(table, encoding='utf-8')
    print(table)

    latency: dict[str, Any] | None = None
    if args.latency:
        latency = measure_latency(
            search,
            [q.text for q in queries],
            args.latency,
            args.workers,
            syntax_queries=[q.text for q in queries if q.query_class == 'operator'],
            extra_shapes=_extra_shapes(service, user_id, organization_id, queries, qrels),
        )
        (out_dir / 'latency.json').write_text(
            json.dumps({'target': target, **latency}, indent=2, sort_keys=True) + '\n',
            encoding='utf-8',
        )

    problems: list[str] = []
    problems += _operator_problems(queries, qrels, returned_files)
    if args.slo:
        if latency is None:
            raise SystemExit('--slo needs --latency N: a budget cannot be checked unmeasured.')
        problems += slo_violations(json.loads(Path(args.slo).read_text()), latency)
    if args.gate_against:
        problems += _gate_problems(args, results, latency)
    for problem in problems:
        logger.error('GATE: %s', problem)
    return GATE_EXIT if problems else 0


def _operator_problems(
    queries: list, qrels: dict[str, dict[str, int]], returned: dict[str, dict[str, set[str]]]
) -> list[str]:
    """Operator queries must return exactly their gold files, in every mode."""
    gold = {q.query_id: set(qrels[q.query_id]) for q in queries if q.query_class == 'operator'}
    return [
        f'{mode}: {problem}'
        for mode in SURFACE_MODES
        for problem in operator_violations(gold, returned[mode])
    ]


def _gate_problems(
    args: argparse.Namespace, results: dict[str, Any], latency: dict[str, Any] | None
) -> list[str]:
    base_dir = Path(args.gate_against)
    problems = quality_violations(json.loads((base_dir / 'metrics.json').read_text()), results)
    base_latency = base_dir / 'latency.json'
    if latency is not None and base_latency.is_file():
        problems += latency_violations(json.loads(base_latency.read_text()), latency)
    elif latency is None:
        logger.warning('Latency gate skipped: pass --latency N to measure it.')
    return problems
