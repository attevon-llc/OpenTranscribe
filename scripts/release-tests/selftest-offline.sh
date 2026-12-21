#!/bin/bash
# Self-test for scripts/release-tests/test-offline-install.sh (Scenario O), with a fake docker: no
# daemon, no network, no image. The deciding run is the release round's; this proves the scenario's
# checks can FAIL and that its cleanup stays inside the ot-reltest-o namespace.
#
# Cases: 1 a planted pull (or a dead event stream) fails the scenario - 2 a missing load event, an image id that differs from the package (or is
# missing) fails it - 2b an archive with no tag, or a compose image no archive names, fails it - 3 cleanup touches only ot-reltest-o resources (the fake records every call) -
# 4 the harness guard still refuses a leftover namespace container - 5 the overlay covers every service.
# OI_SCRIPT points the test at another copy of the scenario (used to watch a case go red against a
# copy with its check mutated off).
#
# Usage: ./scripts/release-tests/selftest-offline.sh
# Exit:  0 all cases behaved - 1 a case failed

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
SCRATCH="$(mktemp -d "$REPO_ROOT/.claude/tmp/selftest-offline.XXXXXX" 2>/dev/null || { mkdir -p "$REPO_ROOT/.claude/tmp" && mktemp -d "$REPO_ROOT/.claude/tmp/selftest-offline.XXXXXX"; })"
cleanup_scratch() {
    # The scratch tree is this self-test's own mktemp directory, never a rehearsal's.
    rm -rf "$SCRATCH" || true
    return 0
}
trap cleanup_scratch EXIT

export OT_TEST_RUNS_DIR="$SCRATCH/runs"
export TEST_ROOT="$OT_TEST_RUNS_DIR/ot-reltest-o-selftest"
export GR_OWNERS_DIR="$SCRATCH/owners" GR_OWNED_STAMP="$SCRATCH/owned-stamp" GR_REPO_ROOT="$REPO_ROOT"
export OT_RELEASE_TEST_YES=1
mkdir -p "$TEST_ROOT/install" "$SCRATCH/bin" "$SCRATCH/pkg/docker-images"

# ── The fake docker: logs every call; answers ps/inspect/events/image inspect from files ────────────
export FAKE_LOG="$SCRATCH/docker.log" FAKE_CONTAINERS="$SCRATCH/containers" FAKE_IMAGE_ID="" FAKE_CONTAINERD="" FAKE_RUN_FAIL=""
: >"$FAKE_LOG"
cat >"$SCRATCH/bin/docker" <<'FAKE'
#!/bin/bash
echo "$*" >>"$FAKE_LOG"
case "$1" in
    ps)
        filter="" names=0
        for a in "$@"; do
            case "$a" in label=*) filter="${a#label=}" ;; '{{.Names}}') names=1 ;; esac
        done
        while IFS='|' read -r id name project; do
            [[ -n "$id" ]] || continue
            if [[ -n "$filter" && "$filter" != "com.docker.compose.project=$project" &&
                ! ("$filter" == "com.opentranscribe.release-test=offline-install" && "$project" == ot-reltest-o) ]]; then
                continue
            fi
            if ((names)); then echo "$name"; else echo "$id"; fi
        done <"$FAKE_CONTAINERS"
        ;;
    inspect) grep "^$2|" "$FAKE_CONTAINERS" | cut -d'|' -f3 ;;
    image) [[ "$2" == inspect ]] && printf '%s\n' "$FAKE_IMAGE_ID" ;;
    info) [[ -z "$FAKE_CONTAINERD" ]] || echo '[[driver-type io.containerd.snapshotter.v1]]' ;;
    run) [[ -z "$FAKE_RUN_FAIL" ]] || exit 1 ;;
    stop | rm)
        for id in "${@:2}"; do
            [[ "$id" == -* ]] || sed -i "/^$id|/d" "$FAKE_CONTAINERS"
        done
        ;;
esac
exit 0
FAKE
chmod +x "$SCRATCH/bin/docker"
export PATH="$SCRATCH/bin:$PATH"

# image_tar FILE CONFIG [TAG...] -- a docker-save-shaped tar whose manifest names TAGs (none: null).
image_tar() {
    python3 -I - "$@" <<'PY'
import io, json, sys, tarfile

tags = sys.argv[3:] or None
data = json.dumps([{"Config": f"blobs/sha256/{sys.argv[2]}", "RepoTags": tags}]).encode()
with tarfile.open(sys.argv[1], "w") as tar:
    info = tarfile.TarInfo("manifest.json")
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))
PY
}
image_tar "$SCRATCH/pkg/docker-images/b.tar" cafe a/b:latest

# shellcheck source=scripts/release-tests/test-offline-install.sh
source "${OI_SCRIPT:-$SCRIPT_DIR/test-offline-install.sh}"
trap cleanup_scratch EXIT
# shellcheck source=scripts/lib/selftest.sh
source "$SCRIPT_DIR/../lib/selftest.sh"
ST_STYLE=colour
oi_compose_plugin() { echo /bin/true; }
# The fake daemon has no root-owned files to fail on: keep the install tree so the helper path is exercised.
gr_remove_test_root() { :; }
printf 'c1|ot-reltest-o-backend|ot-reltest-o\nf0|%s-backend|%s\nf1|ot-reltest-stock-backend|ot-reltest-stock\nf2|ot-reltest-fresh-backend|ot-reltest-fresh\n' "$SC_STOCK_PROJECT" "$SC_STOCK_PROJECT" >"$FAKE_CONTAINERS"

set +e
export TEST_ASSERT_LEDGER="$SCRATCH/ledger"
fails() {
    : >"$TEST_ASSERT_LEDGER"
    "$@" >/dev/null 2>&1
    as_ledger_count FAIL
}

echo "Offline-install scenario self-test (fake docker)"

echo "1. the pull check: a planted pull fails, a dead stream fails, foreign pulls are ignored"
watched() {
    printf '%s\n' "$FAKE_EVENTS" >"$TEST_ROOT/image-events.log"
    echo "$FAKE_ALIVE" >"$TEST_ROOT/events.alive"
}
FAKE_EVENTS="" FAKE_ALIVE=1 watched
[[ "$(fails oi_check_no_pulls "$SCRATCH/pkg")" == 0 ]] && ok "no pull events: no FAIL recorded" || bad "clean event list recorded a FAIL"
FAKE_EVENTS="pull sha256:aa a/b:latest" FAKE_ALIVE=1 watched
[[ "$(fails oi_check_no_pulls "$SCRATCH/pkg")" -ge 1 ]] && ok "a pull of a package image is recorded as FAIL" || bad "a pull event did not fail the scenario"
FAKE_EVENTS="pull sha256:bb other/project:1" FAKE_ALIVE=1 watched
[[ "$(fails oi_check_no_pulls "$SCRATCH/pkg")" == 0 ]] && ok "another project's pull is ignored" || bad "a foreign pull failed the scenario"
FAKE_EVENTS="" FAKE_ALIVE=0 watched
[[ "$(fails oi_check_no_pulls "$SCRATCH/pkg")" -ge 1 ]] && ok "a dead event stream fails closed" || bad "a dead stream passed the pull check"

echo "2. loaded images: no load event, an id mismatch or a missing image fails; containerd skips the id compare"
FAKE_ALIVE=1
FAKE_EVENTS="load sha256:cafe a/b:latest"
FAKE_IMAGE_ID="sha256:cafe"
watched
[[ "$(fails oi_check_image_ids "$SCRATCH/pkg")" == 0 ]] && ok "load event and matching id pass" || bad "matching load and id recorded a FAIL"
FAKE_EVENTS="" watched
[[ "$(fails oi_check_image_ids "$SCRATCH/pkg")" -ge 1 ]] && ok "no load event fails (installer loaded nothing)" || bad "an image the installer never loaded passed"
FAKE_EVENTS="load sha256:cafe a/b:latest" watched
FAKE_IMAGE_ID="sha256:beef"
[[ "$(fails oi_check_image_ids "$SCRATCH/pkg")" -ge 1 ]] && ok "different id fails" || bad "a different id did not fail"
FAKE_IMAGE_ID=""
[[ "$(fails oi_check_image_ids "$SCRATCH/pkg")" -ge 1 ]] && ok "missing image fails" || bad "a missing image did not fail"
FAKE_CONTAINERD=1 FAKE_IMAGE_ID="sha256:manifestdigest"
[[ "$(fails oi_check_image_ids "$SCRATCH/pkg")" == 0 ]] && ok "containerd store: id compare skipped, no false FAIL" || bad "containerd store produced a false FAIL"
FAKE_CONTAINERD=""

echo "2b. an archive with no tag, or a compose image no archive names, fails"
mkdir -p "$SCRATCH/pkg2/docker-images" "$TEST_ROOT/install/deploy/compose"
image_tar "$SCRATCH/pkg2/docker-images/b.tar" cafe a/b:latest
image_tar "$SCRATCH/pkg2/docker-images/silo.tar" beef pgsty/silo:R1
FAKE_EVENTS="load sha256:cafe a/b:latest
load sha256:beef pgsty/silo:R1" watched
FAKE_IMAGE_ID="" FAKE_CONTAINERD=1
[[ "$(fails oi_check_image_ids "$SCRATCH/pkg2")" == 0 ]] && ok "tagged archives pass" || bad "tagged archives recorded a FAIL"
image_tar "$SCRATCH/pkg2/docker-images/redis.tar" d00d
[[ "$(fails oi_check_image_ids "$SCRATCH/pkg2")" -ge 1 ]] && ok "an archive with no tag fails" || bad "an untagged archive passed"
rm -f "$SCRATCH/pkg2/docker-images/redis.tar"
FAKE_CONTAINERD=""
printf 'services:\n  b:\n    image: a/b:latest\n  s:\n    image: docker.io/pgsty/silo:R1\n  e:\n    image: ${OT_ENGINE_IMAGE:-x:dev}\n' >"$TEST_ROOT/install/docker-compose.yml"
printf 'services:\n  b:\n    image: "a/b:latest"\n' >"$TEST_ROOT/install/deploy/compose/docker-compose.offline.yml"
[[ "$(fails oi_check_compose_refs "$SCRATCH/pkg2")" == 0 ]] && ok "compose images the package names pass (docker.io/ prefix, quotes, interpolation)" ||
    bad "a compose file the package satisfies recorded a FAIL"
printf '  r:\n    image: redis:8@sha256:%064d\n' 0 >>"$TEST_ROOT/install/docker-compose.yml"
[[ "$(fails oi_check_compose_refs "$SCRATCH/pkg2")" -ge 1 ]] && ok "a digest-pinned compose image no archive names fails" || bad "a digest-pinned compose image passed"
: >"$TEST_ROOT/install/docker-compose.yml"
: >"$TEST_ROOT/install/deploy/compose/docker-compose.offline.yml"
[[ "$(fails oi_check_compose_refs "$SCRATCH/pkg2")" -ge 1 ]] && ok "no compose image read fails" || bad "an empty compose set passed"

echo "3. cleanup touches only ot-reltest-o resources"
: >"$FAKE_LOG"
INSTALL_DIR="$TEST_ROOT/install" TEST_ROOT_DEFAULTED=0 oi_cleanup >/dev/null 2>&1
if grep -qE '^(rmi|image rm)' "$FAKE_LOG"; then bad "cleanup removed an image"; else ok "no docker rmi"; fi
if grep -qE '^(stop|rm|volume rm|network rm).*(f0|f1|f2|ot-reltest-stock|ot-reltest-fresh)' "$FAKE_LOG"; then
    bad "cleanup acted on a foreign container" "$(grep -E '^(stop|rm)' "$FAKE_LOG")"
else ok "no foreign container stopped or removed"; fi
if grep -qE '^(stop|rm).*c1' "$FAKE_LOG"; then ok "the namespace's own container was removed"; else bad "cleanup left the namespace container"; fi
if grep -q '^run .*--network none' "$FAKE_LOG" && grep -q 'release-test=offline-install' "$FAKE_LOG"; then
    ok "install tree removed from a labelled no-network helper"
else bad "no labelled no-network helper ran for the install tree"; fi
[[ -f "$FAKE_CONTAINERS" ]] && grep -q '^f0|' "$FAKE_CONTAINERS" && grep -q '^f1|' "$FAKE_CONTAINERS" && grep -q '^f2|' "$FAKE_CONTAINERS" &&
    ok "foreign containers still present" || bad "a foreign container is gone"

echo "3b. a failing tree removal still removes the containers, and says so"
printf 'c1|ot-reltest-o-backend|ot-reltest-o\nf1|ot-reltest-stock-backend|ot-reltest-stock\n' >"$FAKE_CONTAINERS"
: >"$FAKE_LOG"
FAKE_RUN_FAIL=1
(INSTALL_DIR="$TEST_ROOT/install" TEST_ROOT_DEFAULTED=0 oi_cleanup >/dev/null 2>&1) && bad "a failed tree removal returned success" || ok "tree failure is reported"
FAKE_RUN_FAIL=""
grep -q '^c1|' "$FAKE_CONTAINERS" && bad "container left behind after a tree failure" || ok "container removed despite the tree failure"
if grep -n -m1 -E '^(stop|rm)' "$FAKE_LOG" | cut -d: -f1 | {
    read -r first
    run="$(grep -n -m1 '^run ' "$FAKE_LOG" | cut -d: -f1)"
    ((first < run))
}; then
    ok "containers are removed before the tree"
else bad "the tree was emptied before the containers were removed"; fi
printf 'c1|ot-reltest-o-backend|ot-reltest-o\nf0|%s-backend|%s\nf1|ot-reltest-stock-backend|ot-reltest-stock\nf2|ot-reltest-fresh-backend|ot-reltest-fresh\n' "$SC_STOCK_PROJECT" "$SC_STOCK_PROJECT" >"$FAKE_CONTAINERS"

echo "4. the harness guard still refuses a leftover namespace container"
printf 'c9|ot-reltest-o-postgres|ot-reltest-o\n' >"$FAKE_CONTAINERS"
(gr_check_container_names >/dev/null 2>&1) && bad "guard passed with a running ot-reltest-o container" || ok "guard refuses residue"
: >"$FAKE_CONTAINERS"
(gr_check_container_names >/dev/null 2>&1) && ok "guard passes on a clean host" || bad "guard refused a clean host"

echo "5. the overlay puts every service on an internal network"
if grep -q '^    internal: true' "$OI_OVERLAY" && ! grep -qE '^    networks:' "$REPO_ROOT/docker-compose.yml" \
    "$REPO_ROOT/deploy/compose/docker-compose.offline.yml" "$REPO_ROOT/deploy/compose/docker-compose.engine-gpu.yml"; then
    ok "default network is internal and no service names another network"
else bad "a service may sit outside the internal default network"; fi

echo
echo "$ST_PASS passed, $ST_FAIL failed"
((ST_FAIL == 0))
