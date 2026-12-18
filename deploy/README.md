# deploy

Everything that describes how OpenTranscribe is run, as opposed to the code that runs. Do not
start these files by hand: `./opentr.sh` (a source checkout) and `./opentranscribe.sh` (an
installed deployment) pick the right set for each flag.

| Folder | What it holds |
|---|---|
| `compose/` | the Compose overlays on top of the root `docker-compose.yml`: prod, GPU, lite, offline, NGINX, PKI, watch sources, backup and the rest |
| `compose/dev/` | overlays for development and test stacks (mock LLM and ASR, LDAP, Keycloak, Authentik, benchmarks) |
| `compose/services/` | optional services (embeddings, monitoring) |
| `monitoring/` | Prometheus rules, Alertmanager and Grafana configuration |
| `demo/` | the seed catalogue and prompts for the demo stack |
| `windows-installer/` | the Inno Setup sources of the Windows installer |

`compose/overlays.tsv` maps every flag to the overlay file it adds and the modes it applies to;
a test keeps it in step with `opentr.sh`.

- Installing: [Docker Compose installation](../docs-site/docs/installation/docker-compose.md) and
  [deployment variants](../docs-site/docs/installation/deployment-variants.md).
- Monitoring: [Monitoring](../docs-site/docs/operations/monitoring.md).
- Compose layering rules for contributors: [CLAUDE.md](../CLAUDE.md).
