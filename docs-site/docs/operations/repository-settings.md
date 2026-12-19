---
title: Repository settings
description: Recommended GitHub security settings and the owner commands that enable them
---

These GitHub settings are not stored in the repository, so a maintainer sets them once. They are **owner actions**: nothing in the repository's CI changes them. The [OpenSSF Scorecard](https://github.com/ossf/scorecard) workflow (`.github/workflows/scorecard.yml`) re-scores the repository when they change.

Recommended state:

- Secret scanning and push protection on.
- Dependabot alerts on.
- Private vulnerability reporting on (see [Vulnerability Reporting](./security-hardening.md#vulnerability-reporting)).
- Branch protection (or a ruleset) on the default branch: pull request required, status checks required, force-push and deletion blocked.

Owner actions, run with the `gh` CLI as a repository admin (see GitHub's [enabling secret scanning features](https://docs.github.com/en/code-security/secret-scanning/enabling-secret-scanning-features) and [REST API for repositories](https://docs.github.com/en/rest/repos/repos#update-a-repository)):

```bash
# Secret scanning and push protection
gh api -X PATCH repos/attevon-llc/OpenTranscribe --input - <<'JSON'
{"security_and_analysis": {
  "secret_scanning": {"status": "enabled"},
  "secret_scanning_push_protection": {"status": "enabled"}
}}
JSON

# Dependabot alerts
gh api -X PUT repos/attevon-llc/OpenTranscribe/vulnerability-alerts

# Private vulnerability reporting
gh api -X PUT repos/attevon-llc/OpenTranscribe/private-vulnerability-reporting

# Verify
gh api repos/attevon-llc/OpenTranscribe --jq '.security_and_analysis'
```

Branch protection is configured under Settings, Rules, in the GitHub UI or with `gh api -X PUT repos/attevon-llc/OpenTranscribe/branches/<default-branch>/protection`; choose the required status checks to match the jobs in `.github/workflows/`.
