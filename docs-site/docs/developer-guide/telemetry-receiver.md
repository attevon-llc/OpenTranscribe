---
title: Running a usage-report receiver
description: Set up the PostHog project that receives the anonymous usage report, for maintainers and anyone running their own receiver
---

# Running a usage-report receiver

The anonymous usage report is described for operators in [Telemetry](../operations/telemetry.md).
No receiver ships in the image: the report can only be turned on once a project key is configured.

For the project that receives the reports (maintainers and anyone running their own receiver):

1. Create a PostHog project used only for this report, in the region matching the endpoint.
2. In the project settings, turn on "Discard client IP data", so the address is dropped on
   arrival even though the request already asks for that.
3. Put the project API key in `OPENTRANSCRIBE_TELEMETRY_PROJECT_KEY`. The key can only write
   events, so it is not a secret in the access-control sense, but keep it out of the git history
   of forks; set it in `.env` or the release environment.
4. Turn the report on in a test install (`DO_NOT_TRACK=0`, then Settings > Privacy & Redaction)
   and check that one `opentranscribe_heartbeat` event arrives with the four properties above.
