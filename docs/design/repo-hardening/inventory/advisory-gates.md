# Advisory gates: what merged, and the proof (DEP-5, R13)

Verified on `6cf1defee` (branch `hardening/phase-0`), 2026-12-17. No file outside this note changed.
The audit itself (`scripts/dependency-audit.py`) needs the network and is not run by this lane. It
belongs to the phase exit. The coordinator's W-pre run on `b4035b9dc` reported 0 findings at or
above the threshold for npm, pip and cargo (log: `.claude/work/repo-hardening/w-pre/dependency-audit.log`).

Unit proof run here: `pytest test_dependency_audit.py test_release_dependency_audit_gate.py
test_dependabot_yml_validity.py -n 0` exits 0 (all pass). No case was missing, so no test was added.

## 1. Each "Done" row and its proof

| Row | Proof |
|---|---|
| pip-audit blocks on any vulnerability | `test_pip_every_vulnerability_blocks_and_prefers_the_ghsa_id`; `test_pip_report_without_dependencies_key_is_unavailable` (unreadable report is not "clean") |
| npm audit blocks at high and above (frontend, docs site, root) | `test_npm_blocks_at_or_above_threshold_and_names_the_advisory`, `test_npm_lower_threshold_also_reports_moderate`, `test_npm_cascade_entries_are_not_findings`, `test_npm_report_without_vulnerabilities_key_is_unavailable_not_clean`; `test_every_audited_npm_directory_has_a_lockfile` |
| cargo-deny advisories block in every workspace | `test_every_audited_rust_workspace_has_a_manifest_and_a_deny_config`; each `deny.toml` sets `yanked = "deny"` and `unmaintained = "all"` (engine, tools/engine-spikes; the whisper-native spike sets `yanked = "deny"`) |
| Allowlist: id, reason, expiry; expired fails | `test_live_allowlist_entry_suppresses_exactly_its_finding`, `test_expired_entry_does_not_suppress_and_is_reported`, `test_entry_for_another_package_or_advisory_suppresses_nothing`, `test_allowlist_entry_missing_a_reason_is_rejected`, `test_shipped_allowlist_parses`. The script prints `EXPIRED` and `UNUSED` lines (entry that matches nothing is reported) |
| A pin with a known advisory fails the audit | Fixture reports in `test_dependency_audit.py` (npm and pip) make the findings blocking; exit code 1 |
| Release refuses a tree with an advisory | `test_a_blocking_advisory_records_fail_and_names_it`, `test_an_audit_that_could_not_run_records_not_measured`, `test_any_other_exit_is_not_a_pass[2,4]`, `test_the_opt_out_is_recorded_as_waived_not_as_a_pass`, `test_a_clean_audit_records_pass`; criterion `dependency-audit-clean` in `scripts/release/release-criteria.yaml:230`, run by `scripts/release/30-verify.sh:261-268` (verify stage) |
| Dependabot covers every ecosystem, grouped security updates | `.github/dependabot.yml` has 26 `package-ecosystem` entries; `test_every_tracked_lockfile_dockerfile_and_requirements_file_is_watched` and the other validity tests pass. Dependabot `directory:` entries go on ROOT-3's list for the Dockerfile moves |
| Scans on release images | `scripts/security-scan.sh`, workflow `security-scan.yml`; gate level is DEP-6 |
| Secret scanning and push protection | Repository settings, not readable from the tree; recorded on the standards page (XL-5) |

Live allowlist: `security/dependency-audit-allowlist.yaml` has `entries: []`, so nothing is
tolerated for npm or pip today.

## 2. cargo-deny ignores (reason, date, what retires it)

| File | Id | Reason in file | Date | Retires when | OK |
|---|---|---|---|---|---|
| `engine/deny.toml` | RUSTSEC-2026-0543 (chrono) | informational, only via object_store | 2026-12-05 | object_store drops chrono or engine moves to aws-sdk-s3 | yes |
| `engine/deny.toml` | RUSTSEC-2026-0542 (humantime) | informational, only via object_store | 2026-12-05 | same | yes |
| `engine/deny.toml` | RUSTSEC-2024-0436 (paste) | compile-time macro of tokenizers 0.23.2 | 2026-12-05 | tokenizers drops paste (1.0.0-rc.5 has none) | yes |
| `tools/engine-spikes/deny.toml` | RUSTSEC-2024-0436 | build-time macro behind the opt-in CTranslate2 spike | 2026-12-05 | tokenizers moves to pastey or the bridge is dropped | yes |
| `tools/engine-spikes/whisper-native/deny.toml` | RUSTSEC-2024-0436 | build-time macro of tokenizers 0.22.2 | none | none stated | **gap** |

Gap: the whisper-native entry has a reason but no date and no retirement condition. Its file is
not owned by this lane. Proposed fix for the owner of `tools/engine-spikes/`: add a date and
"retires when the faster-whisper tokenizer pin moves past 0.22.x or the spike is removed".
All four other ignores are informational "unmaintained" notices, none is a vulnerability.

## 3. Scorecard (per check, before the work starts)

`gh run list --workflow scorecard.yml` returns HTTP 404: the workflow file exists on this branch
(`.github/workflows/scorecard.yml`, weekly, push to master) but is not on the default branch of
`attevon-llc/OpenTranscribe`, so there is no run and no score to read. Every row is therefore
**not measured**. The first scheduled run after phase 0 merges gives the baseline; this table
then gets its scores. Expected disposition of the checks that will score below 10:

| Check | Disposition |
|---|---|
| Pinned-Dependencies | CTR-3 (images by digest). Actions are already pinned by SHA in the 13 workflows read |
| Binary-Artifacts | stays: the engine's fixtures stay in git (D7 item 8) |
| Branch-Protection | repository settings; the maintainer's |
| Code-Review | repository settings and practice; the maintainer's |
| CII-Best-Practices | section 4 below; badge registration is the maintainer's, not done from a work item |
| Vulnerabilities | gate in section 1; expected 10 once the first run exists |
| Dependency-Update-Tool | `.github/dependabot.yml`, expected 10 |
| Security-Policy | `SECURITY.md` with private reporting, expected 10 |
| SAST | `codeql.yml`, expected high |
| Token-Permissions | scorecard.yml uses `permissions: {}`; other workflows to be read at first score |
| Fuzzing, Signed-Releases, Packaging, Maintained, Contributors, License, CI-Tests, Dangerous-Workflow | not assessed before a first score; each below 10 gets a row then |

## 4. OpenSSF Best Practices "passing" walk

Criteria page: https://www.bestpractices.dev/en/criteria/0 . Not re-fetched by this lane (no
network); groups follow the published "passing" level. `met` names the file. `not pursued` names
the reason. Nothing is registered on the badge site from here.

| Group | Status | Evidence or reason |
|---|---|---|
| Basics: project description, how to contribute, FLOSS licence, licence at a standard location, documentation | met | `README.md`, `docs-site/docs/developer-guide/contributing.md`, `LICENSE`, `docs-site/` |
| Basics: HTTPS sites, discussion forum | met | GitHub issues and discussions over HTTPS |
| Basics: `CONTRIBUTING` file in repo root | gap (`known-red` row for DOC lane) | no root `CONTRIBUTING.md`; the guide sits at `docs-site/docs/developer-guide/contributing.md`. Closed by a root pointer file (DOC-1b) |
| Change control: public VCS, unique versions, release notes | met | GitHub; `VERSION`; `CHANGELOG.md` |
| Reporting: bug tracker, report responses, vulnerability report process, private channel, 14-day initial response | met | `.github/ISSUE_TEMPLATE/`, `SECURITY.md` (private advisory form, acknowledge within 5 working days) |
| Quality: working build system, automated test suite, new-functionality tests policy, warning flags | met | `docker-compose.yml`, `backend/tests/`, `.github/workflows/pre-commit.yml` (lint, mypy, ruff), `backend/pyproject.toml` |
| Security: secure design knowledge, crypto practices (no home-grown crypto, TLS, secure storage), delivery against MITM, no leaked credentials in repo | met | `docs-site/docs/developer-guide/architecture.md`, `backend/app/auth/`, release images by tag and digest, secret scanning on (repository settings) |
| Security: known vulnerabilities fixed within 60 days, none unpatched at medium or higher | met | `scripts/dependency-audit.py` (section 1), `security/dependency-audit-allowlist.yaml` empty |
| Analysis: static analysis applied, dynamic analysis | met (static); dynamic not pursued | `codeql.yml`, bandit, ruff, cargo-deny. Dynamic analysis is a "suggested" criterion at this level; fuzzing is not planned |

Rows that rely on a repository setting (secret scanning, branch rules) are the maintainer's to confirm.
