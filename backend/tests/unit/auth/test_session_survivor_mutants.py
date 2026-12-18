"""OIDC state-store behaviour that no test asserted (issue #446, mutation survivors).

Written from the 73 surviving mutants of ``app/auth/session.py`` (measured
2026-08-14, 76% coverage of the module by ``MODULE_TESTS[session]`` -- exactly the
module's coverage FLOOR, per the handoff: "no headroom, so any test you add should
raise it"). This is the fourth and last module of the issue #446 handoff; `lockout`,
`dependencies` and `security` are already triaged and committed on this branch.

The stale baseline note ("77 -> 73 after the Redis re-probe tests... Census: 31 log
strings + 2 log-only branches; 40 other") was a partial pass and, per the handoff's
own instruction, was NOT trusted here -- the 73 survivors were re-read from a fresh
run rather than assumed. The actual split is **27 real, 13 equivalent, 33 noise**,
not the stale census's "40 other" (some of that residue turned out to be equivalent,
not merely untested).

This module owns the OIDC login state store (``OIDCStateStore``, PKCE verifiers +
CSRF ``state``) and the shared Redis-or-in-memory backend both it and (indirectly,
via the imported reprobe constant) ``lockout`` sit on. Every real gap below sits on
an **unauthenticated** endpoint (the OIDC login/callback routes), so a caller-visible
bug here is either a state-exhaustion/DoS vector, a TTL/replay-window weakening, or a
crash that takes the login route down while Redis is degraded -- classification is
biased toward ``real`` for the same reason the other three modules' notes give.

Full triage of the 73:

* **27 real.** Five families:

  - **``_get_store``'s cold-boot and reprobe-crash edges (4).** ``_store_initialized``
    inverted (``not X`` -> ``X``) makes the whole "first ever call" branch
    permanently unreachable -- it can only run once already-True, which it never is
    -- so every call instead falls through the reprobe-gated ``elif``. That elif
    gates its OWN probe attempt on ``now - _last_redis_probe >= REDIS_REPROBE_SECONDS``,
    and ``_last_redis_probe`` starts at the SAME ``0.0`` sentinel value
    ``time.monotonic()`` is compared against -- so with the clock patched to also
    read ``0.0`` (simulating a process that has been up for less than the reprobe
    interval, e.g. right after a container start), the mutant never attempts a
    connection AT ALL on the very first call, silently handing out the in-memory
    fallback with zero probes. A second mutant (``_last_redis_probe = now`` ->
    ``= None`` inside the reprobe branch) crashes the *next* call outright: the
    following call's ``now - _last_redis_probe`` becomes ``now - None``, an
    unconditional ``TypeError`` raised on the unauthenticated login path -- the same
    failure class ``TestGetStoreReprobe`` in ``test_auth_state_degradation.py``
    already pins for ``lockout``, ported here for ``session``. A third
    (``_in_memory_store = InMemoryStore()`` -> ``= None`` at the module's SECOND,
    bottom-of-function safety-net site -- not the first site, which is the
    already-proven-equivalent one below) can return a bare ``None`` from
    ``_get_store()`` instead of a usable store when Redis goes down AFTER having
    been healthy (``_store_initialized`` already ``True``, so the first branch is
    skipped and only the bottom check is reachable). A fourth
    (``_redis_client is None`` -> ``is not None`` on the healthy-first-call path)
    fires the misleading "falling back to in-memory" warning even while Redis is
    healthy; kept as ``real`` rather than folded into equivalence (see the
    docstring on ``TestGetStoreDoesNotWarnWhenRedisIsHealthy`` for why the line is
    biased toward a test rather than a proof, even though the RETURN value and the
    ``record_degradation`` metric are provably unaffected).
  - **``record_degradation``'s label values reaching the metric (4; now tests/unit/core/test_auth_degradation.py).**
    Nothing called the REAL function and inspected what reached
    ``security_state_degraded_total.labels(...)`` -- every existing caller mocks
    ``record_degradation`` itself (``test_auth_state_degradation.py``'s
    ``degraded.call_args.args == (...)`` assertions), so the function's OWN
    ``control=``/``fallback=`` kwargs wiring had no test. A corrupted or dropped
    label silently mis-labels (or, for the real Prometheus client, likely raises
    inside the function's own swallow-everything ``except``, silently discarding
    the whole metric) every degradation event this module and ``lockout`` both
    depend on for "is our shared auth state actually shared" visibility.
  - **``InMemoryStore``'s expiry boundary and prefix isolation (6).** The exact
    expiry-instant boundary (``>`` not ``>=`` in ``get``, ``<=`` not ``<`` in
    ``keys``) mirrors the boundary convention every other module in this handoff
    pins; ``keys``'s ``and``->``or`` on ``k.startswith(prefix) and (not expired)``
    would let a value from a COMPLETELY DIFFERENT key namespace leak into a
    prefix-scoped scan (this store's only consumer is Redis-keyspace-scoped OIDC
    state, but the class itself is general and ``token_service.py`` uses it too);
    the SAME line's other mutant (``not expire_at or ...`` -> ``expire_at or
    ...``) both leaks an already-expired key back into ``keys()`` (short-circuits
    true on any nonzero ``expire_at``, valid or not) and crashes with ``TypeError``
    on a key stored with no TTL at all (``None or now <= None``); and
    ``rstrip("*")`` -> ``rstrip("XX*XX")`` over-strips a prefix ending in the
    literal character ``X`` -- the exact bug class ``lockout``'s own
    ``InMemoryLockoutStore.keys`` test already documents, ported here. ``set``'s
    ``expire_at = datetime...`` -> ``= None`` (when ``ex`` IS given) silently drops
    the TTL of an explicitly time-limited value, making it immortal.
  - **``OIDCStateStore.__init__``'s falsy-but-not-``None`` sentinel (1).**
    ``self._store: Any = None`` -> ``= ""`` breaks the lazy-load contract: the
    ``store`` property checks ``self._store is None`` (identity, not truthiness),
    so a fresh ``OIDCStateStore()`` -- the real module-level singleton
    ``oidc_state_store`` included -- would permanently return the empty string
    instead of ever calling ``_get_store()``, breaking every operation.
  - **The Redis SCAN calls' ``match=`` pattern actually reaching Redis (5), and
    ``_scan_keys`` collecting the real key (1).** ``_count_states`` and
    ``_scan_keys`` both exist, per their own docstrings, specifically to avoid
    ``KEYS`` and scan ONLY the ``oidc:state:*`` namespace on a Redis instance that
    is *also* the lockout store and the Celery broker. Dropping or nulling
    ``match=`` scans the WHOLE keyspace instead: ``_count_states`` would count
    foreign keys toward the exhaustion cap (false-positive "state limit exceeded"
    refusals off OTHER subsystems' key volume), and ``_scan_keys`` -- which
    ``_cleanup_oldest_states`` feeds straight into ``self.store.delete(key)`` --
    would delete lockout counters or Celery task-result keys under load, a
    cross-subsystem data-loss bug wearing an OIDC-cleanup costume. A ``count=None``
    on the SAME calls is a separate, EQUIVALENT mutant -- see below.
    ``_scan_keys``'s ``collected.append(key ...)`` -> ``append(None)`` corrupts
    every collected key to ``None``, so cleanup deletes nothing (an attacker who
    fills the state store would find the exhaustion-cap cleanup a permanent no-op).
  - **``store_state``'s documented defaults, its cleanup call, its own cap
    boundary, and the TTL it hands to the backing store (7).** The docstring
    promises "default: 10 minutes" -- nothing pinned that number, so
    ``expires_seconds: int = 600`` -> ``= 601`` survived; the cleanup-batch-size
    call ``self._cleanup_oldest_states(100)`` had its literal argument dropped to
    ``None`` (crashes ``_scan_keys``'s ``len(collected) >= limit`` with a
    ``TypeError`` the instant Redis's exhaustion-cleanup path is reached under
    real load -- i.e. exactly when an attacker is filling the store) or bumped to
    ``101`` (an unasserted constant, same shape as ``lockout``'s
    ``_record_ttl_seconds`` pin); the POST-cleanup recap boundary
    (``current_count >= self._max_states`` -> ``> self._max_states``) is an
    off-by-one cap bypass -- at EXACTLY the cap after cleanup did nothing, the
    mutant accepts one more state instead of refusing; and, worse, the SAME
    refusal branch's ``return False`` -> ``return True`` reports success while
    silently NOT calling ``self.store.set(...)`` at all, handing the OIDC login
    flow a state it can never redeem. Finally ``self.store.set(key, value,
    ex=expires_seconds)`` -> ``ex=None`` (or the kwarg dropped outright) makes the
    stored state immortal at the ``OIDCStateStore`` call site too -- the
    higher-level counterpart to ``InMemoryStore.set``'s own TTL-drop mutant above.

* **13 equivalent**, every one verified by reading the exact code path (three by
  direct interpreter experiment) rather than guessed at:

  - **``_get_store``'s first-site ``_in_memory_store = InMemoryStore()`` -> ``None``**
    (``mutmut_11``, inside the ``if not _store_initialized:`` branch). Already
    proven and documented in ``test_auth_state_degradation.py::
    test_the_first_fallback_call_returns_a_real_store``: the function's own SECOND,
    bottom-of-function ``if _in_memory_store is None: _in_memory_store =
    InMemoryStore()`` unconditionally re-creates it before the function returns, so
    no observable difference survives to the caller. (Contrast with the SECOND
    site's own mutant above, which IS real -- there is no third check left to save
    it.)
  - **Three ``datetime.now(UTC)`` -> ``datetime.now(None)`` mutants**
    (``InMemoryStore.get``, ``.keys``, ``.set``). Verified by direct interpreter
    experiment (not the docs): a naive ``datetime.now(None)`` represents the
    process's LOCAL wall-clock instant, and ``.timestamp()`` on a naive datetime
    assumes local time and converts to the correct POSIX epoch second regardless --
    the exact same epoch value ``datetime.now(UTC).timestamp()`` produces, up to
    microsecond call-time jitter (measured: ``1.6e-05`` seconds apart, not a
    systematic timezone offset). Every read site in this module compares two
    ``.timestamp()`` outputs against each other, never the ``datetime`` object's
    tzinfo directly, so the aware/naive distinction never surfaces.
  - **``InMemoryStore.delete``'s ``return 1`` -> ``return 2``.** Every caller in
    the codebase (``_cleanup_oldest_states``'s ``if self.store.delete(key):``,
    ``get_state``'s unconditional call with the return value discarded,
    ``delete_state``'s ``bool(deleted)``) reads the return value ONLY as a
    truthiness check, never the exact count -- confirmed by grepping every call
    site of ``.delete(`` against this class in ``app/`` (three sites, all
    boolean-coerced or discarded). This also matches the class's own documented
    contract ("mirrors Redis API") for a single-key delete, where real Redis
    itself only ever returns 0 or 1.
  - **``InMemoryStore.set``'s ``expire_at = None`` -> ``= ""`` (the ``ex``-not-given
    initial value, NOT the ``ex``-given computed value -- that one is real, see
    above).** Grepped every read of ``expire_at`` in this module: both
    ``get`` (``if expire_at and ...``) and ``keys`` (``not expire_at or ...``) use
    plain truthiness, never ``is None``, and ``""`` is exactly as falsy as ``None``
    in both. No third read site exists.
  - **Four Redis ``count=500`` mutants** (``_count_states`` and ``_scan_keys``,
    one ``count=None`` and one dropped-kwarg-defaults-to-None each, plus two
    ``count=500`` -> ``count=501`` constant tweaks). Verified against the
    installed ``redis-py``: ``Redis.scan_iter``'s own signature default for
    ``count`` is already ``None`` (confirmed via ``inspect.signature``), so
    passing ``count=None`` explicitly, or omitting the kwarg, produces the
    IDENTICAL call redis-py would make either way. ``COUNT`` is SCAN's per-round-trip
    batch-size hint only -- it changes how many round trips the cursor takes to
    walk the keyspace, never the final aggregated result set -- so 500 vs 501 is
    an unobservable tuning constant with the same property (this is the
    ``match=`` mutants' direct opposite: ``match`` changes WHICH keys come back,
    ``count`` only changes how many round trips it costs to get them).
  - **``_cleanup_oldest_states``'s default parameter, ``count: int = 100`` ->
    ``= 101``.** Grepped every call site in ``app/`` and ``tests/``: the sole
    production caller (``store_state``) always passes ``100`` explicitly, and
    every existing test (``test_auth_state_degradation.py``) passes an explicit
    ``count=`` too -- the default is dead code, unreachable by any current caller.

* **33 noise** -- a log string (``logger.debug``/``.warning``/``.info``/``.error``)
  no caller observes, or a condition/argument that feeds *only* a log call: the
  ``_get_store`` fallback/recovery messages (11: casing/``XX``-wrap variants plus
  two ``None``-body swaps), ``record_degradation``'s own except-block debug
  message and its ``exc_info`` kwarg (7 -- the swallow-everything CONTRACT itself
  is exercised via ``test_a_broken_metrics_backend_cannot_break_the_login_flow``;
  only the log's own text/kwargs are untested, and asserting them would break on
  every reword), ``_cleanup_oldest_states``'s ``if removed > 0:`` log-only guard
  and its message (3), ``delete_state``/``get_state``'s debug/warning text and
  the ``state[:8]`` vs ``state[:9]`` truncation length inside a LOG line only (6),
  and ``store_state``'s exhaustion-error message text plus its two purely-cosmetic
  debug-log lines (6).

No production bug required a characterization-test-then-fix loop here in the
"pin wrong behaviour, then flip it" sense -- every real gap above is EXISTING,
CORRECT behaviour with no assertion, matching ``dependencies`` and ``security``'s
own findings. The two most operationally significant gaps (the SCAN ``match=``
cross-subsystem leak, and ``store_state``'s ``return True`` on a state that was
never stored) are real risks worth having caught, but the code as WRITTEN already
does the right thing; the tests below are what was missing.
"""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
import redis

from app.auth import session as session_module
from app.auth.session import OIDC_STATE_PREFIX
from app.auth.session import InMemoryStore
from app.auth.session import OIDCStateStore
from app.core.config import settings

#: Issue #810 order-dependence hygiene. This file previously restored the cached-state
#: globals it dirties only via `teardown_method` on one class (`TestGetStoreColdBoot`), which
#: (a) overwrote with hardcoded defaults rather than the entry snapshot, clobbering whatever a
#: legitimate earlier test had left, and (b) never ran at all for a test that raised during
#: setup, or for any of the module-level tests outside that one class. See
#: `tests/fixtures/auth_state_isolation.py` for the honesty note on what this does and does not
#: prove about #810's actual flake.
pytestmark = pytest.mark.usefixtures("auth_state_globals_restored")

STATE = "d4c1a9e2-mutant-state"
STATE_DATA = {"code_verifier": "mutant-verifier-value", "next": "/gallery"}


class _CountingProbe:
    """A real stand-in for ``get_redis_client`` that counts how often it fired.

    Same shape as ``test_auth_state_degradation.py``'s own ``_CountingProbe`` --
    the probe count IS the behaviour under test (a connection setup plus a PING on
    an unauthenticated path), so it is counted on a real object rather than mock
    bookkeeping.
    """

    def __init__(self, result):
        self._result = result
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self._result


def _reset_store_module_state():
    session_module._redis_client = None
    session_module._in_memory_store = None
    session_module._store_initialized = False
    session_module._last_redis_probe = 0.0


# ── _get_store: cold-boot probing, reprobe-crash, and the second safety net ──────


@pytest.mark.unit
class TestGetStoreColdBoot:
    def test_the_very_first_call_probes_redis_even_within_the_reprobe_window(self):
        """``if not _store_initialized`` must run unconditionally on the FIRST
        call -- it is not, and must not become, gated by the reprobe interval.

        ``_last_redis_probe`` starts at the same ``0.0`` sentinel
        ``time.monotonic()`` is compared against, so patching the clock to also
        read a small value (simulating a process barely past boot) makes
        ``now - _last_redis_probe >= REDIS_REPROBE_SECONDS`` false. A mutant that
        skips straight to the reprobe-gated ``elif`` branch (inverting the
        ``_store_initialized`` guard makes the true first-call branch permanently
        unreachable -- it can only run once already True) would then never even
        attempt a connection on a fresh process, silently handing out the
        in-memory fallback having never asked Redis at all.
        """
        _reset_store_module_state()
        probe = _CountingProbe(result=None)

        with (
            patch.object(session_module.time, "monotonic", return_value=1.0),
            patch.object(session_module, "get_redis_client", probe),
        ):
            store = session_module._get_store()

        assert probe.calls == 1, (
            "the first-ever call must always attempt Redis, regardless of how "
            "little monotonic time has elapsed since the sentinel"
        )
        assert isinstance(store, session_module.InMemoryStore)

    def test_a_failed_reprobe_leaves_the_clock_usable_for_the_next_call(self):
        """``_last_redis_probe = now`` (inside the reprobe-gated ``elif``, NOT
        the initial-branch's own separate stamp) must store a real float, not
        ``None``. A ``None`` here does not crash the call that sets it -- it
        crashes the NEXT one, whose ``now - _last_redis_probe`` becomes
        ``now - None``, an unconditional ``TypeError`` on the unauthenticated
        OIDC login path. Ported from ``lockout``'s own ``TestGetStoreReprobe``
        in ``test_auth_state_degradation.py``.

        Three calls are needed to actually reach the mutated line: the FIRST
        call takes the ``if not _store_initialized`` branch, which stamps the
        clock through its OWN, different, unmutated assignment. Only a SECOND
        call that is forced past the reprobe interval reaches the ``elif``'s
        nested ``if`` and executes the mutated line; a THIRD call is what then
        reads the corrupted value back and would raise.
        """
        _reset_store_module_state()

        with patch.object(session_module, "get_redis_client", return_value=None):
            first = session_module._get_store()  # call 1: initial branch

        assert isinstance(first, session_module.InMemoryStore)

        # Force call 2 down the reprobe-gated `elif` branch (not the initial
        # branch, already exercised above) by rewinding the clock past the
        # interval -- this is the call that executes the mutated line.
        session_module._last_redis_probe -= 10_000
        with patch.object(session_module, "get_redis_client", return_value=None):
            second = session_module._get_store()  # call 2

        assert isinstance(second, session_module.InMemoryStore)
        assert isinstance(session_module._last_redis_probe, float), (
            "a None clock here crashes the THIRD call's `now - _last_redis_probe`"
        )

        third = session_module._get_store()  # call 3: must not raise TypeError

        assert isinstance(third, session_module.InMemoryStore)

    def test_a_later_outage_after_being_healthy_still_returns_a_real_store(self):
        """The SECOND, bottom-of-function safety net
        (``if _in_memory_store is None: _in_memory_store = InMemoryStore()``) is
        reachable on its own: with ``_store_initialized`` already ``True`` (Redis
        was healthy before), the FIRST branch's own construction site is skipped
        entirely, so only this second site can ever populate the fallback.
        Returning bare ``None`` here crashes every caller of ``store``/``get``/
        ``set`` on the object, not just this function.
        """
        _reset_store_module_state()
        session_module._store_initialized = True
        session_module._redis_client = None
        session_module._in_memory_store = None
        session_module._last_redis_probe = 0.0

        with patch.object(session_module, "get_redis_client", return_value=None):
            store = session_module._get_store()

        assert store is not None
        assert isinstance(store, session_module.InMemoryStore)

    def test_does_not_warn_or_fall_back_when_redis_is_healthy_on_first_connect(self):
        """``if _redis_client is None:`` inverted would log the "falling back to
        in-memory" warning, and construct a wasted ``InMemoryStore()``, even while
        Redis IS reachable -- a false operational signal an operator would read as
        "OIDC logins are per-replica" when they are not. The RETURN value is
        provably unaffected either way (this function still returns the real
        Redis client), so this test targets the misleading signal directly rather
        than relying on a return-value assertion that cannot distinguish the two.
        """
        _reset_store_module_state()
        healthy = object()

        with (
            patch.object(session_module, "get_redis_client", return_value=healthy),
            patch.object(session_module.logger, "warning") as warning,
        ):
            store = session_module._get_store()

        assert store is healthy
        warning.assert_not_called()


# ── InMemoryStore: expiry boundary, prefix isolation, TTL propagation ────────────


@pytest.mark.unit
class TestInMemoryStoreExpiryBoundary:
    """``>`` not ``>=`` in ``get``, ``<=`` not ``<`` in ``keys`` -- at the EXACT
    expiry instant a value is still valid, matching the boundary convention this
    handoff's other three modules already pin (an entry present since before the
    deadline is still current AT the deadline, not one tick early).
    """

    def _frozen(self, instant: datetime) -> type[datetime]:
        class _Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return instant

        return _Frozen

    def test_get_does_not_expire_a_key_at_the_exact_instant(self, monkeypatch):
        store = InMemoryStore()
        instant = datetime.now(UTC)
        store._data["k"] = ("v", instant.timestamp())

        monkeypatch.setattr(session_module, "datetime", self._frozen(instant))

        assert store.get("k") == "v"

    def test_get_expires_a_key_one_tick_after_its_instant(self, monkeypatch):
        """The control: without it, a mutant treating every value as unconditionally
        valid would pass the test above too."""
        store = InMemoryStore()
        instant = datetime.now(UTC)
        store._data["k"] = ("v", instant.timestamp())

        monkeypatch.setattr(
            session_module, "datetime", self._frozen(instant + timedelta(seconds=1))
        )

        assert store.get("k") is None

    def test_keys_includes_a_key_at_the_exact_expiry_instant(self, monkeypatch):
        store = InMemoryStore()
        instant = datetime.now(UTC)
        key = f"{OIDC_STATE_PREFIX}boundary"
        store._data[key] = ("v", instant.timestamp())

        monkeypatch.setattr(session_module, "datetime", self._frozen(instant))

        assert store.keys(f"{OIDC_STATE_PREFIX}*") == [key]

    def test_keys_excludes_a_key_one_tick_after_its_expiry_instant(self, monkeypatch):
        store = InMemoryStore()
        instant = datetime.now(UTC)
        key = f"{OIDC_STATE_PREFIX}boundary"
        store._data[key] = ("v", instant.timestamp())

        monkeypatch.setattr(
            session_module, "datetime", self._frozen(instant + timedelta(seconds=1))
        )

        assert store.keys(f"{OIDC_STATE_PREFIX}*") == []


@pytest.mark.unit
class TestInMemoryStoreKeysScoping:
    """``k.startswith(prefix) and (not expired)`` -- both halves are load-bearing,
    and the two halves fail differently when weakened."""

    def test_keys_only_returns_entries_matching_the_prefix(self):
        """``and`` -> ``or``: a value from an unrelated namespace (no TTL, so its
        own half of the ``or`` is trivially true) would leak into a prefix-scoped
        scan regardless of the prefix check."""
        store = InMemoryStore()
        store.set(f"{OIDC_STATE_PREFIX}mine", "v")
        store.set("unrelated:key", "v")

        assert store.keys(f"{OIDC_STATE_PREFIX}*") == [f"{OIDC_STATE_PREFIX}mine"]

    def test_keys_excludes_an_already_expired_key(self):
        """``not expire_at or ...`` -> ``expire_at or ...``: an expired (but
        still-present) entry's ``expire_at`` is a truthy float, so the mutant's
        short-circuit would include it without ever checking it has passed."""
        store = InMemoryStore()
        past = (datetime.now(UTC) - timedelta(seconds=10)).timestamp()
        store._data[f"{OIDC_STATE_PREFIX}old"] = ("v", past)

        assert store.keys(f"{OIDC_STATE_PREFIX}*") == []

    def test_keys_includes_a_key_with_no_ttl_at_all_without_crashing(self):
        """The other half of the same mutant: with ``expire_at`` falsy (``None``,
        no TTL), the mutant's ``expire_at or (now <= expire_at)`` evaluates the
        second operand -- ``now <= None`` -- an unconditional ``TypeError`` on
        every ``keys()`` call touching a no-TTL entry."""
        store = InMemoryStore()
        store.set(f"{OIDC_STATE_PREFIX}permanent", "v")  # no ex= -> no TTL

        assert store.keys(f"{OIDC_STATE_PREFIX}*") == [f"{OIDC_STATE_PREFIX}permanent"]

    def test_keys_still_includes_a_fresh_still_valid_entry(self):
        """Positive control for the two tests above."""
        store = InMemoryStore()
        store.set(f"{OIDC_STATE_PREFIX}fresh", "v", ex=600)

        assert store.keys(f"{OIDC_STATE_PREFIX}*") == [f"{OIDC_STATE_PREFIX}fresh"]

    def test_keys_strips_only_the_trailing_wildcard_not_arbitrary_characters(self):
        """``rstrip("*")`` -> ``rstrip("XX*XX")``: the exact bug class already
        pinned for ``lockout_store.InMemoryLockoutStore.keys`` -- a mutant widening the
        strip set to include the literal character ``X`` over-strips a prefix
        that happens to end in one."""
        store = InMemoryStore()
        store.set("prefixX", "keep")
        store.set("prefix999", "must-not-match")  # starts with "prefix", not "prefixX"

        assert store.keys("prefixX*") == ["prefixX"]


@pytest.mark.unit
class TestInMemoryStoreSetTtl:
    def test_set_computes_a_real_future_expiry_when_ex_is_given(self):
        """``expire_at = datetime.now(UTC).timestamp() + ex`` -> ``= None``: an
        explicitly time-limited value would become immortal."""
        store = InMemoryStore()

        store.set("k", "v", ex=100)

        _, expire_at = store._data["k"]
        assert expire_at is not None
        assert expire_at > datetime.now(UTC).timestamp()


# ── OIDCStateStore.__init__: the lazy-load sentinel must be None, not falsy ──────


@pytest.mark.unit
class TestOidcStateStoreInitSentinel:
    def test_the_store_property_lazy_loads_from_a_fresh_instance(self, monkeypatch):
        """``self._store: Any = None`` -> ``= ""``: the ``store`` property checks
        ``self._store is None`` by IDENTITY, so a falsy-but-not-``None`` sentinel
        would never trigger ``_get_store()`` -- a fresh ``OIDCStateStore()``
        (including the real module-level singleton) would permanently return the
        empty string instead of ever getting a real backend."""
        sentinel = object()
        monkeypatch.setattr(session_module, "_get_store", lambda: sentinel)

        instance = OIDCStateStore()

        assert instance.store is sentinel


# ── _count_states / _scan_keys: the SCAN match= pattern actually reaching Redis ──


class _PatternSensitiveScanStore:
    """A Redis stand-in whose ``scan_iter`` only honours the CALLER'S pattern.

    Proves the code passes its own ``match=`` argument through to SCAN, rather
    than (accidentally) scanning the WHOLE keyspace -- which, on the real Redis
    instance this module shares with ``lockout`` and the Celery broker, would mean
    counting or collecting keys that belong to an entirely different subsystem.
    """

    def __init__(self, matching: list[str], foreign: list[str]) -> None:
        self._matching = list(matching)
        self._foreign = list(foreign)
        self.calls: list[tuple[object, object]] = []

    def scan_iter(self, match=None, count=None):
        self.calls.append((match, count))
        if match == f"{OIDC_STATE_PREFIX}*":
            yield from self._matching
        else:
            # No filter (None) or the wrong one: everything, foreign keys included.
            yield from (self._matching + self._foreign)

    def delete(self, key):
        return 1

    def keys(self, pattern):  # only the scan_iter path is exercised
        raise AssertionError("this stand-in has scan_iter; KEYS must never be used")


@pytest.mark.unit
class TestCountStatesScopedToItsOwnPrefix:
    def test_count_states_ignores_keys_outside_the_oidc_namespace(self):
        """``match=pattern`` dropped or nulled: the count would include Celery
        broker keys and lockout counters living on the SAME Redis instance,
        producing a false-positive "state limit exceeded" refusal driven by
        unrelated subsystems' key volume."""
        store = OIDCStateStore(max_states=1000)
        fake = _PatternSensitiveScanStore(
            matching=[f"{OIDC_STATE_PREFIX}a", f"{OIDC_STATE_PREFIX}b"],
            foreign=["lockout:someone@example.com", "celery-task-meta-1", "lockout:another"],
        )
        store._store = fake

        assert store._count_states() == 2


@pytest.mark.unit
class TestScanKeysScopedToItsOwnPattern:
    def test_scan_keys_ignores_keys_outside_its_pattern(self):
        """The same ``match=`` gap in ``_scan_keys`` is more dangerous: its result
        feeds straight into ``self.store.delete(key)`` inside
        ``_cleanup_oldest_states``, so scanning the whole keyspace here means the
        exhaustion-cap cleanup can delete a LOCKOUT COUNTER or a CELERY RESULT KEY
        instead of an OIDC state -- cross-subsystem data loss under an
        OIDC-cleanup label."""
        store = OIDCStateStore(max_states=1000)
        fake = _PatternSensitiveScanStore(
            matching=[f"{OIDC_STATE_PREFIX}a"],
            foreign=["lockout:danger", "celery-task-meta-1"],
        )
        store._store = fake

        collected = store._scan_keys(f"{OIDC_STATE_PREFIX}*", limit=10)

        assert collected == [f"{OIDC_STATE_PREFIX}a"]

    def test_scan_keys_collects_the_real_key_not_a_null_placeholder(self):
        """``collected.append(key ...)`` -> ``append(None)``: every collected
        "key" becomes ``None``, so ``_cleanup_oldest_states``'s
        ``self.store.delete(key)`` deletes nothing -- the exhaustion-cap cleanup
        silently becomes a permanent no-op under an active attack."""

        class _Store:
            def scan_iter(self, match=None, count=None):
                yield f"{OIDC_STATE_PREFIX}a"
                yield f"{OIDC_STATE_PREFIX}b"

        store = OIDCStateStore(max_states=1000)
        store._store = _Store()

        collected = store._scan_keys(f"{OIDC_STATE_PREFIX}*", limit=10)

        assert collected == [f"{OIDC_STATE_PREFIX}a", f"{OIDC_STATE_PREFIX}b"]
        assert None not in collected


# ── store_state: documented defaults, the cleanup call, the cap boundary, TTL ────


@pytest.mark.unit
class TestStoreStateDefaults:
    def test_the_documented_ten_minute_default_is_exactly_600_seconds(self):
        """The docstring promises "default: 10 minutes" -- nothing pinned the
        number, so ``600`` -> ``601`` survived."""
        store = OIDCStateStore()
        store._store = InMemoryStore()

        store.store_state(STATE, STATE_DATA)  # no expires_seconds -> the default

        _, expire_at = store.store._data[f"{OIDC_STATE_PREFIX}{STATE}"]
        expected = datetime.now(UTC).timestamp() + 600
        # A tight tolerance is deliberate: 600 vs. 601 is a 1-second difference,
        # and a loose window (e.g. seconds of slack for "test wall-clock jitter")
        # would absorb it and never actually distinguish the two.
        assert abs(expire_at - expected) < 0.5


@pytest.mark.unit
class TestStoreStateCleanupInvocation:
    def test_cleanup_is_invoked_with_the_documented_batch_size(self, monkeypatch):
        """``self._cleanup_oldest_states(100)`` -> ``(None)`` crashes
        ``_scan_keys``'s ``len(collected) >= limit`` with a ``TypeError`` the
        instant Redis's exhaustion-cleanup path runs -- i.e. exactly when an
        attacker is filling the store. ``-> (101)`` is a silently-changed,
        unasserted constant. One spy kills both."""
        store = OIDCStateStore(max_states=1)
        store._store = InMemoryStore()
        store.store_state("seed-state", {"code_verifier": "seed"})  # now at the cap

        calls: list[object] = []

        def _spy(count=100):
            calls.append(count)
            return 0

        monkeypatch.setattr(store, "_cleanup_oldest_states", _spy)

        store.store_state("trigger-state", {"code_verifier": "trigger"})

        assert calls == [100]


@pytest.mark.unit
class TestStoreStateCapBoundaryAfterCleanup:
    """``current_count >= self._max_states`` -> ``> self._max_states``, the
    POST-cleanup recheck. To hit the exact boundary the count after cleanup must
    still equal the cap (cleanup found nothing to remove), which is forced here by
    stubbing ``_count_states``/``_cleanup_oldest_states`` directly rather than
    trying to land a real in-memory store exactly on the boundary by chance.
    """

    def test_a_state_at_exactly_the_cap_after_cleanup_is_refused(self, monkeypatch):
        store = OIDCStateStore(max_states=5)
        store._store = InMemoryStore()
        monkeypatch.setattr(store, "_count_states", lambda: 5)
        monkeypatch.setattr(store, "_cleanup_oldest_states", lambda count=100: 0)

        result = store.store_state(STATE, STATE_DATA)

        assert result is False, (
            "at exactly the cap even after cleanup, the state must be refused -- "
            "an inverted `>` would accept it (cap bypass), and a `return True` "
            "typo in the SAME branch would report success while never calling "
            "store.set(), handing the login flow an unredeemable state"
        )
        assert store.store.get(f"{OIDC_STATE_PREFIX}{STATE}") is None, (
            "a refused state must never actually be written"
        )

    def test_a_state_below_the_cap_is_still_accepted(self, monkeypatch):
        """Positive control: the boundary logic must not refuse everything."""
        store = OIDCStateStore(max_states=5)
        store._store = InMemoryStore()
        monkeypatch.setattr(store, "_count_states", lambda: 4)

        assert store.store_state(STATE, STATE_DATA) is True
        assert store.store.get(f"{OIDC_STATE_PREFIX}{STATE}") is not None


@pytest.mark.unit
class TestStoreStatePropagatesItsOwnTtl:
    def test_an_explicit_expiry_reaches_the_backing_store(self):
        """``self.store.set(key, value, ex=expires_seconds)`` -> ``ex=None`` (or
        the kwarg dropped): the caller-requested expiry never reaches the backend,
        so the state is immortal regardless of what the caller asked for."""
        store = OIDCStateStore()
        store._store = InMemoryStore()

        store.store_state(STATE, STATE_DATA, expires_seconds=5)

        _, expire_at = store.store._data[f"{OIDC_STATE_PREFIX}{STATE}"]
        assert expire_at is not None
        expected = datetime.now(UTC).timestamp() + 5
        assert abs(expire_at - expected) < 2

    def test_scan_keys_decodes_bytes_keys_to_str(self):
        """``isinstance(key, str)`` -> ``... or True``: a client built without
        ``decode_responses`` yields ``bytes``, which must be decoded before
        ``_cleanup_oldest_states`` hands them to ``store.delete`` (a bytes key
        would never match the str-keyed entries it is meant to evict)."""

        class _Store:
            def scan_iter(self, match=None, count=None):
                yield f"{OIDC_STATE_PREFIX}a".encode()
                yield f"{OIDC_STATE_PREFIX}b"

        store = OIDCStateStore(max_states=1000)
        store._store = _Store()

        collected = store._scan_keys(f"{OIDC_STATE_PREFIX}*", limit=10)

        assert collected == [f"{OIDC_STATE_PREFIX}a", f"{OIDC_STATE_PREFIX}b"]
        assert all(isinstance(k, str) for k in collected)


# ── get_redis_client: what it asks redis-py for, and how it reports failure ──────
#
# Written from the 2026-11-13 all-module mutation run (issue #1373, lane MUTKC).


@pytest.mark.unit
class TestGetRedisClientConnectionParameters:
    def test_the_client_is_built_from_the_configured_url_with_str_decoding_and_5s_timeouts(self):
        """``decode_responses`` and both timeouts are load-bearing: this client serves an
        unauthenticated route, so an unset timeout lets a dead Redis hold a request open
        forever, and bytes responses break every ``json.loads``/``startswith`` downstream."""
        client = MagicMock()
        with patch.object(session_module.redis.Redis, "from_url", return_value=client) as build:
            result = session_module.get_redis_client()

        assert result is client
        build.assert_called_once_with(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=5,
            socket_timeout=5,
        )
        client.ping.assert_called_once_with()


@pytest.mark.unit
class TestGetRedisClientFailureReport:
    def test_an_unreachable_redis_returns_none_and_logs_the_cause_with_its_traceback(self, caplog):
        boom = redis.ConnectionError("boom-cause-7731")
        with (
            caplog.at_level(logging.DEBUG, logger="app.auth.session"),
            patch.object(session_module.redis.Redis, "from_url", side_effect=boom),
        ):
            result = session_module.get_redis_client()

        assert result is None
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "boom-cause-7731" in warnings[0].getMessage()
        assert warnings[0].exc_info, "the traceback is the only trace of WHY Redis was skipped"


# ── InMemoryStore.delete: its return value mirrors Redis DEL ─────────────────────


@pytest.mark.unit
class TestInMemoryStoreDeleteReturnValue:
    def test_delete_reports_one_for_a_removed_key_and_zero_for_a_missing_one(self):
        store = InMemoryStore()
        store.set("k", "v")

        assert store.delete("k") == 1
        assert store.delete("k") == 0
        assert store.get("k") is None


# ── _cleanup_oldest_states: default batch, and when it warns ─────────────────────


@pytest.mark.unit
class TestCleanupOldestStates:
    def _populated(self, n: int) -> OIDCStateStore:
        store = OIDCStateStore(max_states=1000)
        store._store = InMemoryStore()
        for i in range(n):
            store._store.set(f"{OIDC_STATE_PREFIX}s{i}", "{}")
        return store

    def test_the_default_batch_removes_exactly_one_hundred(self):
        store = self._populated(150)

        assert store._cleanup_oldest_states() == 100
        assert len(store._store.keys(f"{OIDC_STATE_PREFIX}*")) == 50

    def test_it_stays_silent_when_nothing_was_removed(self, caplog):
        store = self._populated(0)

        with caplog.at_level(logging.DEBUG, logger="app.auth.session"):
            assert store._cleanup_oldest_states() == 0

        assert [r for r in caplog.records if r.levelno == logging.WARNING] == []

    def test_it_warns_with_the_count_when_a_single_state_was_removed(self, caplog):
        store = self._populated(1)

        with caplog.at_level(logging.DEBUG, logger="app.auth.session"):
            assert store._cleanup_oldest_states() == 1

        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "Cleaned up 1 " in warnings[0]


# ── SCAN arguments: the batch hint is part of the contract ───────────────────────


@pytest.mark.unit
class TestScanIsAskedForTheDocumentedBatchSize:
    """``count=500`` bounds the work per Redis round trip on an unauthenticated route;
    dropping it (server default 10) turns one guard into dozens of round trips and a
    larger one makes each stall the shared Redis (also the Celery broker) longer."""

    PATTERN = f"{OIDC_STATE_PREFIX}*"

    def test_count_states_scans_its_prefix_in_batches_of_500(self):
        scan = _PatternSensitiveScanStore(matching=[f"{OIDC_STATE_PREFIX}a"], foreign=[])
        store = OIDCStateStore(max_states=10)
        store._store = scan

        store._count_states()

        assert scan.calls == [(self.PATTERN, 500)]

    def test_scan_keys_scans_its_pattern_in_batches_of_500(self):
        scan = _PatternSensitiveScanStore(matching=[f"{OIDC_STATE_PREFIX}a"], foreign=[])
        store = OIDCStateStore(max_states=10)
        store._store = scan

        store._scan_keys(self.PATTERN, limit=5)

        assert scan.calls == [(self.PATTERN, 500)]


# ── logs never carry more than 8 characters of a state value ────────────────────


@pytest.mark.unit
class TestStateValueIsTruncatedInLogs:
    """The ``state`` value is the CSRF secret of an in-flight login. Logs keep the first
    eight characters so a line can be correlated, and no more; each record must also
    still say WHICH state it is about."""

    def _records(self, caplog) -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == "app.auth.session"]

    def _assert_only_the_prefix_is_logged(self, messages: list[str]) -> None:
        assert messages, "expected a log record"
        for message in messages:
            assert STATE[:8] in message
            assert STATE[:9] not in message
            assert STATE not in message

    def test_storing_a_state_logs_only_its_prefix(self, caplog):
        store = OIDCStateStore()
        store._store = InMemoryStore()

        with caplog.at_level(logging.DEBUG, logger="app.auth.session"):
            assert store.store_state(STATE, STATE_DATA) is True

        self._assert_only_the_prefix_is_logged(self._records(caplog))

    def test_redeeming_a_state_logs_only_its_prefix(self, caplog):
        store = OIDCStateStore()
        store._store = InMemoryStore()
        store.store_state(STATE, STATE_DATA)

        with caplog.at_level(logging.DEBUG, logger="app.auth.session"):
            assert store.get_state(STATE) == STATE_DATA

        self._assert_only_the_prefix_is_logged(self._records(caplog))

    def test_a_missing_state_warns_with_only_its_prefix(self, caplog):
        store = OIDCStateStore()
        store._store = InMemoryStore()

        with caplog.at_level(logging.DEBUG, logger="app.auth.session"):
            assert store.get_state(STATE) is None

        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        self._assert_only_the_prefix_is_logged(warnings)


# ── degraded-store log lines: the operator's only sign of an outage ──────────────
#
# Level, logger name and stable key phrases only (never the full string), so a rewording
# that keeps the meaning does not break these.


def _records(caplog, level: int) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == level]


@pytest.mark.unit
class TestDegradedStoreLogLines:
    def test_falling_back_to_memory_warns_that_states_are_not_shared(self, caplog):
        _reset_store_module_state()
        with (
            caplog.at_level(logging.DEBUG, logger="app.auth.session"),
            patch.object(session_module, "get_redis_client", return_value=None),
        ):
            session_module._get_store()

        warnings = [r for r in _records(caplog, logging.WARNING) if r.name == "app.auth.session"]
        assert len(warnings) == 1
        message = warnings[0].getMessage()
        assert message.startswith("Using in-memory OIDC state storage")
        assert "Login states will not be shared" in message
        assert message.endswith("restart.")

    def test_recovering_redis_is_announced_at_info(self, caplog):
        _reset_store_module_state()
        session_module._store_initialized = True
        session_module._redis_client = None
        session_module._in_memory_store = InMemoryStore()
        with (
            caplog.at_level(logging.DEBUG, logger="app.auth.session"),
            patch.object(session_module, "get_redis_client", return_value=MagicMock()),
        ):
            session_module._get_store(clock=lambda: 10**9)

        infos = [r for r in _records(caplog, logging.INFO) if r.name == "app.auth.session"]
        assert len(infos) == 1
        message = infos[0].getMessage()
        assert message.startswith("Redis recovered")
        assert "shared OIDC state storage" in message

    def test_refusing_a_state_at_the_cap_logs_an_error_naming_the_exhaustion(self, caplog):
        store = OIDCStateStore(max_states=1)
        store._store = _PatternSensitiveScanStore(matching=[f"{OIDC_STATE_PREFIX}a"], foreign=[])

        with caplog.at_level(logging.DEBUG, logger="app.auth.session"):
            assert store.store_state(STATE, STATE_DATA) is False

        errors = [r for r in _records(caplog, logging.ERROR) if r.name == "app.auth.session"]
        assert len(errors) == 1
        message = errors[0].getMessage()
        assert message.startswith("OIDC state limit exceeded")
        assert "Possible state exhaustion attack" in message
        assert message.endswith("attack.")
