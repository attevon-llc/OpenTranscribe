"""The ``--surface search`` relevance arms (#1076 SQ-R): one flag per knob, recorded in the result.

Each flag sets the matching env-only setting (``core/settings_search.py``) for THIS run, in the
benchmark process, which imports the same search service the app runs. Nothing is sent to a
server and nothing is written to the environment: the settings object is changed and the run
records the full set of values, so a ``metrics.json`` names its arm even when no flag was given
(the all-defaults control is then distinguishable from an arm).

Arm 4 (fusion re-check at file level) needs no knob: ``--fusion`` and friends select the fusion
strategy per request, and ``--surface search`` now passes it to ``HybridSearchService.search``.
"""

from __future__ import annotations

import argparse
from typing import Any

#: flag attribute on the parsed args -> the setting it sets.
ARM_SETTINGS: dict[str, str] = {
    'boost_title': 'SEARCH_BOOST_TITLE',
    'boost_speaker': 'SEARCH_BOOST_SPEAKER',
    'summary_rrf_weight': 'SEARCH_SUMMARY_RRF_WEIGHT',
    'recency': 'SEARCH_RECENCY_ENABLED',
    'recency_scale_days': 'SEARCH_RECENCY_SCALE_DAYS',
    'recency_decay': 'SEARCH_RECENCY_DECAY',
    'file_score_beta': 'SEARCH_FILE_SCORE_BETA',
    # #1076 SQ-P speed and limit arms (query-side; the index-level ones need the app's bootstrap).
    'max_overfetch': 'SEARCH_MAX_OVERFETCH',
    'pagination_depth': 'SEARCH_HYBRID_PAGINATION_DEPTH',
    'request_cache': 'SEARCH_REQUEST_CACHE',
    'bm25_exact_only': 'SEARCH_HYBRID_BM25_EXACT_ONLY',
    'search_profile': 'SEARCH_PROFILE',
}


def add_relevance_arguments(parser: argparse.ArgumentParser) -> None:
    """The arm flags. Every default is ``None``: "leave the deployment's setting alone"."""
    group = parser.add_argument_group(
        'relevance arms (#1076 SQ-R, --surface search only)',
        "Set one knob for THIS run. Pass nothing to measure the deployment's settings (the "
        'defaults are the production ranking). The values in force are recorded under '
        "metrics.json's index.relevance_arm.",
    )
    group.add_argument(
        '--boost-title', type=float, default=None, metavar='W', help='title field boost (default 2)'
    )
    group.add_argument(
        '--boost-speaker',
        type=float,
        default=None,
        metavar='W',
        help='speaker field boost (default 3)',
    )
    group.add_argument(
        '--summary-rrf-weight',
        type=float,
        default=None,
        metavar='W',
        help="weight of the summary plane's file rank as a third RRF list, in RRF units "
        '(0 = off; 1 adds 1/(k+rank), the weight of a whole RRF list)',
    )
    group.add_argument(
        '--recency',
        action=argparse.BooleanOptionalAction,
        default=None,
        help='Gaussian decay on upload_time in the BM25 leg',
    )
    group.add_argument(
        '--recency-scale-days',
        type=int,
        default=None,
        metavar='DAYS',
        help='age at which the decay reaches --recency-decay (default 180)',
    )
    group.add_argument(
        '--recency-decay',
        type=float,
        default=None,
        metavar='D',
        help='multiplier at --recency-scale-days, between 0 and 1 (default 0.5)',
    )
    group.add_argument(
        '--file-score-beta',
        type=float,
        default=None,
        metavar='B',
        help='file score = best chunk + B * ln(1 + matching chunks), in RRF units (0 = off)',
    )
    _add_speed_arguments(parser)


def _add_speed_arguments(parser: argparse.ArgumentParser) -> None:
    """The speed and limit arms (#1076 SQ-P): same rules as the relevance arms above."""
    group = parser.add_argument_group(
        'speed and limit arms (#1076 SQ-P, --surface search only)',
        'Query-side knobs of services/search/notes/speed-and-limits.md. The index-level ones '
        '(SEARCH_EAGER_GLOBAL_ORDINALS, SEARCH_HYBRID_DISTINCT_GROUPS) are applied by the '
        "app's bootstrap: set them in .env and restart the backend instead.",
    )
    group.add_argument(
        '--max-overfetch',
        type=int,
        default=None,
        metavar='N',
        help='most files one result list pages through (default 1000; 100..10000)',
    )
    group.add_argument(
        '--pagination-depth',
        type=int,
        default=None,
        metavar='N',
        help="the fused hybrid window's per-subquery depth (0 = the page-1 over-fetch)",
    )
    group.add_argument(
        '--request-cache',
        action=argparse.BooleanOptionalAction,
        default=None,
        help='send request_cache on the size-0 facet and count requests (default on)',
    )
    group.add_argument(
        '--bm25-exact-only',
        action=argparse.BooleanOptionalAction,
        default=None,
        help='query the hybrid BM25 leg on content.exact only, as the keyword body does',
    )
    group.add_argument(
        '--search-profile',
        action=argparse.BooleanOptionalAction,
        default=None,
        help='log the profiled shard time beside the wall time of each collapsed search',
    )


def requested_arms(args: argparse.Namespace) -> dict[str, Any]:
    """The knobs the command line set, as ``{setting name: value}``."""
    return {
        setting: getattr(args, flag)
        for flag, setting in ARM_SETTINGS.items()
        if getattr(args, flag) is not None
    }


def refuse_off_surface(args: argparse.Namespace) -> None:
    """The arms are read by the Search page only; refuse them on the chat benchmark.

    A knob that is accepted and then not read is a null result that looks like a finding.
    """
    if args.surface != 'search' and requested_arms(args):
        raise SystemExit(
            'The relevance-arm flags apply to --surface search only; '
            f'got {sorted(requested_arms(args))} with --surface {args.surface}.'
        )


def apply_relevance_arms(args: argparse.Namespace, settings: Any) -> dict[str, Any]:
    """Set the requested knobs on ``settings`` and return every arm value now in force.

    The values are validated by the settings class itself (the same bounds the environment
    gets), so a flag cannot hold a value the deployment would refuse.
    """
    overrides = requested_arms(args)
    if overrides:
        from pydantic import ValidationError

        try:
            type(settings)(**overrides)
        except ValidationError as error:
            raise SystemExit(f'Unusable relevance-arm flag: {error}') from error
        for name, value in overrides.items():
            setattr(settings, name, value)
    return {name: getattr(settings, name) for name in ARM_SETTINGS.values()}
