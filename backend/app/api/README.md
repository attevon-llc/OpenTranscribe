# API layer

FastAPI routers and endpoint handlers. Handlers stay thin: they validate input, call a service
and shape the response; SQL lives in the repository layer and long work goes to a Celery job.

- [`CLAUDE.md`](CLAUDE.md): router and endpoint conventions.
- The contract is generated from code: [`../../openapi.json`](../../openapi.json), live at
  `/api/docs` when the deployment publishes it. There is no hand-kept endpoint list.
- [`../schemas/CLAUDE.md`](../schemas/CLAUDE.md): request and response models.
- [`../services/CLAUDE.md`](../services/CLAUDE.md): the business logic handlers call.
