<div align="center">
  <img src="../.github/assets/logo-banner.png" alt="OpenTranscribe Logo" width="400">

# Frontend

</div>

The OpenTranscribe web client: a static, client-side-only single-page app that talks to the
FastAPI backend over `/api` (REST) and `/api/ws` (WebSocket).

Conventions, gotchas and per-folder rules live in `CLAUDE.md` files next to the code, starting
with [`frontend/CLAUDE.md`](CLAUDE.md). Read the one for the directory you are changing before you
edit it.

## Quick start

Prerequisites: Node 26 (`frontend/.nvmrc`; `package.json` `engines` only requires `>=20`) and npm.

The normal way to develop is through the whole stack, which runs Vite with hot reload in a
container and bind-mounts this directory:

```bash
# from the repo root
./opentr.sh start dev        # frontend at http://localhost:5173, backend at :5174
```

Standalone Vite, if you only want the frontend and already have a backend running:

```bash
cd frontend
npm install
npm run dev                  # http://localhost:5173
```

The dev server proxies `/api` (including the `/api/ws` WebSocket), `/health`, `/s3`, `/minio`,
`/flower` and `/docs` to the compose service names (`backend:8080`, `minio:9000`, ...). Outside
Docker, point it at a reachable backend with `VITE_API_PROXY_TARGET`
(for example `VITE_API_PROXY_TARGET=http://localhost:5174 npm run dev`) and `VITE_MINIO_URL`
for the object store (Silo). See `vite.config.ts`.

In production the same static build is served by nginx (`Dockerfile.prod`, container port 8080,
published on `FRONTEND_PORT`, default 5173). Local source changes only reach a prod-style stack
after you rebuild its images; see the root `CLAUDE.md`.

## More

- Per-folder rules: `CLAUDE.md` files under `src/` (`git ls-files 'frontend/src/**/CLAUDE.md'`).
- Cloud extension seam: [`src/lib/cloud/README.md`](src/lib/cloud/README.md).
- Testing: [Testing guide](../docs-site/docs/developer-guide/testing.md).
- [Svelte](https://svelte.dev/docs), [SvelteKit](https://svelte.dev/docs/kit) and
  [Vite](https://vite.dev/guide/) documentation.
