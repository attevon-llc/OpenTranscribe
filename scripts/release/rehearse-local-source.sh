#!/bin/bash
# Sourced by scripts/release/65-rehearse.sh: rehearse from the LOCAL commit, nothing pushed.
#
# Scenarios A and C install through setup-opentranscribe.sh, which DOWNLOADS every
# release-manifest.txt file from <raw base>/<ref>/ and, before it keeps any of them, fetches the
# release's signed file list (release-artifacts.sums + .sig) from <asset base> and checks it. The
# default bases are GitHub, so a rehearsal needed the branch pushed, and a branch has no signed list,
# so the check could only take its unsigned override. RELEASE_REHEARSE_SOURCE=local instead installs
# the VERSION under test (`OPENTRANSCRIBE_VERSION=<version>`, the path a real `--version` user takes)
# with the signature check fully on:
#
#   * `git archive HEAD` of exactly the manifest's paths is served as <base>/<version>/<path> by a
#     short-lived Python http.server (https://docs.python.org/3/library/http.server.html) wrapped in
#     TLS (https://docs.python.org/3/library/ssl.html), bound to 127.0.0.1 only. TLS because the
#     installer fetches the signed list over https ONLY (`curl --proto =https`): the plain-http
#     server this file used to start answered every one of those fetches with HTTP 000, so the
#     installer refused the install. A throwaway certificate for IP 127.0.0.1 is trusted through
#     CURL_CA_BUNDLE (the system CAs plus that certificate), which curl reads for every request.
#   * release-artifacts.sums is built for HEAD by the release's own builder (signing-lib.sh's
#     signing_build_sums, the one 95-finish.sh signs) with its header naming <version>, and signed
#     with a throwaway P-256 key (`openssl dgst -sha256 -sign`, the DER form the installer verifies).
#     The release key is never used before `finish`: a list signed with it here would be a valid
#     signed v<version> for files that may still change.
#   * The installer the scenarios run is HEAD's setup-opentranscribe.sh with ONLY its embedded keyring
#     replaced by that throwaway public key (OT_REHEARSE_INSTALLER). rls_start proves the copy differs
#     from HEAD nowhere else, then runs the copy's own release_signing_begin against the server (no
#     override) and its release_signing_check_staged on every served file, so a scenario starts only
#     when the installer's real verification passes for exactly HEAD's bytes. The published key's half
#     of the check is `finish`'s signed-install-verified criterion.
#   * The same for the manager (OT_REHEARSE_MANAGER): HEAD's opentranscribe.sh with only its keyring
#     replaced, for the upgrade that starts from the manager alone (Scenario B-doc). Its verifier pin
#     is HEAD's, so it accepts the served HEAD scripts/lib/release-verify.sh and nothing else.
#
# The tree must have no uncommitted tracked changes, because the ledger records the rehearsal against
# HEAD. Everything lives under .release/<version>/rehearse-src/ (git-ignored; a pipeline leg gets
# rehearse-src-<OT_PIPELINE_LEG>/, so parallel scenarios never share a root); the key is removed as
# soon as the list is signed. The server is stopped by rls_stop from the caller's EXIT trap (a plain
# TERM to the one pid this file started; never pkill, never -9).
#
# rls_start <version>   archive, sign, serve, export, verify; 0 ok, 1 with a reason
#                       exports OPENTRANSCRIBE_RAW_BASE, OPENTRANSCRIBE_RELEASE_ASSET_BASE,
#                       OPENTRANSCRIBE_API_BASE (<base>/releases/latest names <version>),
#                       CURL_CA_BUNDLE, OT_REHEARSE_INSTALLER, OT_REHEARSE_MANAGER,
#                       OT_REHEARSE_INSTALL_VERSION
# rls_verify <version>  every served manifest file equals HEAD's bytes, and the installer copy's
#                       signature check accepts every one of them
# rls_stop              stop the server this file started (idempotent)

RLS_PID=""
RLS_ROOT=""
RLS_KEYRING_OPEN="cat <<'OT_RELEASE_KEYRING'"
RLS_KEYRING_CLOSE="OT_RELEASE_KEYRING"
RLS_VERIFY_BEGIN='# --- BEGIN release-verify (verbatim copy of scripts/lib/release-verify.sh, minus its shebang) ---'
RLS_VERIFY_END='# --- END release-verify ---'

# The manifest's paths at HEAD (comments and blanks skipped; first tab field), plus the manifest.
rls_manifest_paths() {
    local line path
    echo "release-manifest.txt"
    while IFS= read -r line || [[ -n "$line" ]]; do
        case "$line" in '' | '#'*) continue ;; esac
        path="$(printf '%s' "$line" | cut -f1 | tr -d '[:space:]')"
        [[ -n "$path" ]] && echo "$path"
    done < <(git -C "$REPO_ROOT" show HEAD:release-manifest.txt)
}

rls_free_port() {
    python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'
}

# Print file $1 with the keyring heredoc's body left out: what must be equal between HEAD's installer
# and the rehearsal copy.
rls_without_keyring() {
    awk -v open="$RLS_KEYRING_OPEN" -v close_="$RLS_KEYRING_CLOSE" '
        $0 ~ open"$" { print; skip = 1; next }
        $0 == close_ { skip = 0 }
        !skip { print }' "$1"
}

# Write HEAD's file $1 (the installer or the manager) to $3 with its keyring body replaced by public
# key file $2.
rls_keyring_copy() {
    local path="$1" pub="$2" out="$3"
    git -C "$REPO_ROOT" show "HEAD:${path}" >"$out.head" || {
        echo "HEAD has no ${path}" >&2
        return 1
    }
    grep -qF "$RLS_KEYRING_OPEN" "$out.head" || {
        echo "HEAD's ${path} has no embedded keyring to replace" >&2
        return 1
    }
    awk -v open="$RLS_KEYRING_OPEN" -v close_="$RLS_KEYRING_CLOSE" -v f="$pub" '
        $0 ~ open"$" { print; print "# rehearsal-only throwaway key (scripts/release/rehearse-local-source.sh)"
                       while ((getline line < f) > 0) print line; skip = 1; next }
        $0 == close_ { skip = 0 }
        !skip { print }' "$out.head" >"$out"
    if ! cmp -s <(rls_without_keyring "$out.head") <(rls_without_keyring "$out"); then
        echo "the rehearsal copy of ${path} differs from HEAD's outside the keyring" >&2
        return 1
    fi
    rm -f "$out.head"
    chmod +x "$out"
}

# A throwaway signing key and TLS certificate under $1, the signed list for <version> $2 under $3.
rls_sign_release() {
    local dir="$1" version="$2" assets="$3"
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$dir/sign.key" 2>/dev/null &&
        openssl pkey -in "$dir/sign.key" -pubout -out "$dir/sign.pub" 2>/dev/null || {
            echo "could not create the rehearsal signing key" >&2
            return 1
        }
    # signing-lib.sh in a subshell: it sources the image-signing library, which the stage does not need.
    if ! (source "$REPO_ROOT/scripts/release/signing-lib.sh" && signing_build_sums HEAD "$dir/sums.head"); then
        echo "could not build release-artifacts.sums for HEAD" >&2
        return 1
    fi
    {
        printf '# opentranscribe-release-sums v1 %s\n' "$version"
        tail -n +2 "$dir/sums.head"
    } >"$assets/release-artifacts.sums"
    rm -f "$dir/sums.head"
    openssl dgst -sha256 -sign "$dir/sign.key" -out "$assets/release-artifacts.sums.sig" \
        "$assets/release-artifacts.sums" || {
            echo "could not sign release-artifacts.sums" >&2
            return 1
        }
    rm -f "$dir/sign.key"
}

rls_tls_cert() {
    local dir="$1" system
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 \
        -subj "/CN=127.0.0.1" -addext "subjectAltName=IP:127.0.0.1" \
        -keyout "$dir/tls.key" -out "$dir/tls.crt" 2>/dev/null || {
            echo "could not create the rehearsal TLS certificate" >&2
            return 1
        }
    # The system CAs stay trusted: the scenarios' other https fetches must keep working.
    system="$(python3 -c 'import ssl; print(ssl.get_default_verify_paths().openssl_cafile)')"
    {
        [[ -r "$system" ]] && cat "$system"
        cat "$dir/tls.crt"
    } >"$dir/ca-bundle.pem"
}

rls_verify() {
    local version="$1" path want have bad=0 count=0 served="$RLS_ROOT/check"
    rm -rf "$served"
    mkdir -p "$served"
    while IFS= read -r path; do
        # A path HEAD does not have is one the installer would fail on too: report, do not skip.
        want="$(git -C "$REPO_ROOT" show "HEAD:${path}" 2>/dev/null | sha256sum | cut -d' ' -f1)"
        mkdir -p "$(dirname "$served/$path")"
        curl -fsS --max-time 10 --cacert "$CURL_CA_BUNDLE" "${OPENTRANSCRIBE_RAW_BASE}/${version}/${path}" \
            -o "$served/$path" 2>/dev/null || : >"$served/$path"
        have="$(sha256sum <"$served/$path" | cut -d' ' -f1)"
        count=$((count + 1))
        if [[ "$want" != "$have" ]]; then
            echo "served ${path} differs from HEAD" >&2
            bad=1
        fi
    done < <(rls_manifest_paths)
    ((count > 0)) || {
        echo "release-manifest.txt at HEAD lists nothing" >&2
        return 1
    }
    ((bad == 0)) || return 1
    # The installer's own verification, from the copy the scenarios run, with no override.
    local lib="$RLS_ROOT/release-verify.sh"
    awk -v b="$RLS_VERIFY_BEGIN" -v e="$RLS_VERIFY_END" '$0 == e { on = 0 } on { print } $0 == b { on = 1 }' \
        "$OT_REHEARSE_INSTALLER" >"$lib"
    if ! (
        unset RELEASE_ALLOW_UNSIGNED OPENTRANSCRIBE_ALLOW_UNSIGNED
        # shellcheck source=/dev/null
        source "$lib"
        release_signing_begin "$version" >/dev/null || exit 1
        [[ "$RELEASE_SIGNING_MODE" == verified ]] || exit 1
        while IFS= read -r path; do
            release_signing_check_staged "$served/$path" "$path" >&2 || exit 1
        done < <(rls_manifest_paths)
    ); then
        echo "the installer's signature check refused the served release ${version}" >&2
        return 1
    fi
    echo "served ${count} file(s), each equal to HEAD $(git -C "$REPO_ROOT" rev-parse --short HEAD) and accepted by the installer's signature check" >&2
}

rls_start() {
    local version="$1" port base paths=() www assets ref
    # The ref the installer pins: it gives a bare number its `v` (resolve_install_ref).
    ref="v${version#v}"
    if [[ -n "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=no)" ]]; then
        echo "uncommitted tracked changes: the rehearsal is recorded against HEAD, so commit first" >&2
        return 1
    fi
    # One root per pipeline leg: the round starts several scenarios at once, and a shared root that
    # each start deletes first would swap one leg's CA bundle, key and served tree under another.
    local leg="${OT_PIPELINE_LEG:-}"
    leg="${leg//[^A-Za-z0-9._-]/-}"
    RLS_ROOT="$REPO_ROOT/.release/${version}/rehearse-src${leg:+-$leg}"
    www="$RLS_ROOT/www"
    assets="$www/releases/${ref}"
    rm -rf "$RLS_ROOT"
    mkdir -p "$www/$ref" "$assets"
    chmod 700 "$RLS_ROOT"
    mapfile -t paths < <(rls_manifest_paths)
    # Only paths HEAD has; a missing one then fails rls_verify by name.
    local present=() p
    for p in "${paths[@]}"; do
        git -C "$REPO_ROOT" cat-file -e "HEAD:$p" 2>/dev/null && present+=("$p")
    done
    git -C "$REPO_ROOT" archive --format=tar HEAD -- "${present[@]}" | tar -x -C "$www/$ref" || {
        echo "git archive HEAD of the manifest files failed" >&2
        return 1
    }
    rls_sign_release "$RLS_ROOT" "$ref" "$assets" || return 1
    # The latest-release answer GitHub's API gives (only the field the manager reads), so an
    # unpinned install's update-full resolves the served version as a real one resolves the newest.
    printf '{"tag_name": "%s"}\n' "$ref" >"$www/releases/latest"
    rls_keyring_copy setup-opentranscribe.sh "$RLS_ROOT/sign.pub" "$RLS_ROOT/setup-opentranscribe.sh" || return 1
    rls_keyring_copy opentranscribe.sh "$RLS_ROOT/sign.pub" "$RLS_ROOT/opentranscribe.sh" || return 1
    rls_tls_cert "$RLS_ROOT" || return 1
    port="$(rls_free_port)" || return 1
    python3 - "$port" "$www" "$RLS_ROOT/tls.crt" "$RLS_ROOT/tls.key" >"$RLS_ROOT.log" 2>&1 <<'PY' &
import functools, http.server, ssl, sys
port, root, cert, key = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=root)
server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(cert, key)
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
PY
    RLS_PID=$!
    base="https://127.0.0.1:${port}"
    # curl's own bounded retry (10 tries, 1 s apart) for the one process this function just started.
    if ! curl -fsS --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
        --cacert "$RLS_ROOT/ca-bundle.pem" "${base}/${ref}/release-manifest.txt" -o /dev/null; then
        echo "the local file server on ${base} did not answer (log: $RLS_ROOT.log)" >&2
        rls_stop
        return 1
    fi
    export OPENTRANSCRIBE_RAW_BASE="$base"
    export OPENTRANSCRIBE_RELEASE_ASSET_BASE="${base}/releases/${ref}"
    export OPENTRANSCRIBE_API_BASE="$base"
    export CURL_CA_BUNDLE="$RLS_ROOT/ca-bundle.pem"
    export OT_REHEARSE_INSTALLER="$RLS_ROOT/setup-opentranscribe.sh"
    export OT_REHEARSE_MANAGER="$RLS_ROOT/opentranscribe.sh"
    export OT_REHEARSE_INSTALL_VERSION="$ref"
    rls_verify "$ref" || {
        rls_stop
        return 1
    }
}

rls_stop() {
    [[ -n "$RLS_PID" ]] || return 0
    kill "$RLS_PID" 2>/dev/null || true
    wait "$RLS_PID" 2>/dev/null || true
    RLS_PID=""
}
