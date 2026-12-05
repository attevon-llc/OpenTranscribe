---
title: Fresh & Isolated Deployments
description: Spin up throwaway stacks that can never touch your live data, and find out exactly where your data lives
---

# Fresh & Isolated Deployments

:::info[Git checkout only]
`--fresh` is a feature of `./opentr.sh`, the script of a git checkout. An installed deployment
(`./opentranscribe.sh`) has no `--fresh` mode; to try something without risking live data there,
use a second checkout or another machine.
:::

OpenTranscribe's primary data lives in either **Docker named volumes** (default)
or **bind-mounted host directories** (the NAS/NVMe overlay, when configured in
`.env`; see [Deployment configuration](./deployment-configuration.md#storage-overlay-nas--nvme)).
Experimental work, demos, and one-off tests should **never** run against
that live data. The `--fresh` mode gives you a fully isolated stack that runs in
its own compose project with its own named volumes, with the NAS/bind overlay
guaranteed off.

:::warning[Protect your live data]
Before deleting or "cleaning up" any directory, run `./opentr.sh data-paths` to
see which paths hold live, bind-mounted data. Those directories carry a
`.opentranscribe-live-data` marker file when the NAS overlay is active.
:::

## Starting a fresh deployment

A fresh deployment uses the compose project `otfresh-<name>`. Containers are
named `otfresh-<name>-*` and volumes are `otfresh-<name>_*`, so there is no
collision with the main `opentranscribe-*` stack. **The NAS overlay is never loaded in
fresh mode, even when `.env` defines storage paths.**

```bash
# Start an isolated stack on the standard dev ports (5173-5181).
# Refuses to start if the main stack already holds those ports.
./opentr.sh start dev --fresh test1

# Run side-by-side with the main stack by offsetting every published port.
# With +100: backend on :5274, frontend on :5273, OpenSearch on :5280, etc.
./opentr.sh start dev --fresh test1 --port-offset 100

# The offset is remembered per deployment, so a later re-up keeps the same
# ports. Pass --port-offset 0 to move it back to the standard ports.
./opentr.sh start dev --fresh test1

# Upload a couple of small sample media files once the stack is healthy.
# Idempotent: files the deployment already holds are skipped.
./opentr.sh start dev --fresh test1 --seed-benchmark

# The --with-* test overlays come along, isolated with the deployment.
./opentr.sh start dev --fresh test1 --port-offset 100 --with-ldap-test

# Run the image built at `up --build` time instead of bind-mounting ./backend
# (no uvicorn --reload), so a measurement attributes to a commit.
./opentr.sh start dev --fresh test1 --no-bindmount

# Print the compose files and command that would run, and launch nothing.
./opentr.sh start dev --fresh test1 --dry-run
```

`--port-offset N` adds `N` to every published host port, including the ports of the `--with-*`
overlays you pass, and checks them first: it refuses to start when something else already holds
one. If `.env` already sets a port variable, the offset is applied to that value.

### Production stacks: `start prod --fresh`

`--fresh` also isolates the production chain (`docker-compose.prod.yml`): a prod stack behind the
nginx HTTPS proxy that cannot touch the live one. `NGINX_SERVER_NAME` and its certificate come from
`.env`, as for a normal prod start, and production needs `FLOWER_PASSWORD` and the usual secrets.

```bash
./opentr.sh start prod --fresh demo1 --port-offset 300 --dry-run   # print the chain, start nothing
./opentr.sh start prod --fresh demo1 --port-offset 300 --build     # build and run local images
```

The proxy's `NGINX_HTTP_PORT` and `NGINX_HTTPS_PORT` take the offset (+300 gives 380 and 743), and
`--with-pki` offsets `PKI_HTTPS_PORT`. With `--build`, images are tagged
`davidamacey/opentranscribe-*:otfresh-<name>`, so the main stack's `:latest` is not retagged;
`fresh-destroy` removes them. Set `CORS_ORIGINS` in `.env` for the offset HTTPS origin if you drive
the WebSocket from a browser.

## Managing fresh deployments

```bash
./opentr.sh stop   --fresh test1   # stop containers (named volumes kept)
./opentr.sh status --fresh test1   # show this deployment's containers
./opentr.sh fresh-list             # list all fresh deployments + their volumes
./opentr.sh fresh-list --names     # bare names, one per line (for scripts)
./opentr.sh fresh-destroy test1    # remove containers AND volumes (y/N confirm)
./opentr.sh fresh-destroy test1 --yes   # skip the prompt (required without a tty)
```

`fresh-destroy` is the **only** destructive fresh operation. It always shows
exactly which containers, volumes, and generated files it will remove, and
prompts for confirmation (defaults to **No**). It never touches any bind path or
any other stack.

## What is and is not isolated

The `--with-*` test overlays (`--with-ldap-test`, `--with-smb-test`, `--with-monitoring`,
`--with-keycloak-test`, `--with-authentik-test`, `--with-mock-llm`, `--with-mock-asr`,
`--with-llm-test`, `--with-embeddings`, `--with-pki`) are isolated: container names, host ports, and named volumes all
move with the deployment. `LLM_TEST_GPU_DEVICE_ID` and `EMBEDDINGS_GPU_DEVICE_ID` are deliberately not offset, because a port
offset never renumbers a physical GPU. The test LDAP server keeps the `LDAP_TEST_*` port names; the
application's own `LDAP_PORT` is never offset.

:::warning[Host-bind overlays are still shared]
`--with-watch` and `--with-backup` mount **live host directories**
(`WATCH_HOST_PATH`, `BACKUP_HOST_PATH`, `BACKUP_MIRROR_HOST_PATH`) into the
stack. A fresh deployment reads and writes the same folders as the main stack:
the isolation `--fresh` gives you is on containers, ports, and named volumes,
not on a host path you explicitly asked to bind. `opentr.sh` warns when you
combine them; point the variables at a scratch directory first if that matters.
:::

The mechanics (how container names are re-pinned, how the offset reaches each port, the files
under `.fresh/`) are in `scripts/notes/fresh-deployments.md` in the repository.

## Inspecting data locations

```bash
./opentr.sh data-paths
```

Prints the resolved live data locations (the media store, PostgreSQL and OpenSearch bind paths and
whether the NAS overlay is active, or the named-volume names used otherwise) plus any fresh
deployments. This is the canonical thing to check, by both humans and automated cleanup agents,
before deleting anything.
