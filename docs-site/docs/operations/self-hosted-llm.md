---
title: "Run a self-hosted LLM server"
description: "Run a self-hosted LLM server"
---

![Add connection > Provider: Cloud and self-hosted groups](/img/screenshots/settings/llm-connections-provider-picker.png)
![Add connection > Connect: API-key form](/img/screenshots/settings/llm-connections-connect.png)

Part of [Performance Tuning](./performance-tuning.md).

## LLM Throughput

Summaries, chat answers and speaker identification all wait on the LLM, so their speed is set by a
chain of limits: the **innermost one binds**. Raising an outer limit does nothing while an inner one
is lower, so size the chain together. In order from the request outward:

```text
requests the caller sends at once  <  app concurrency limits  <  vLLM --max-num-seqs
```

### vLLM side

The test overlay (`deploy/compose/dev/docker-compose.llm-test.yml`) starts vLLM with these flags; the same flags apply
to any vLLM you point OpenTranscribe at.

| Flag | Overlay default | Notes |
|------|-----------------|-------|
| `--max-num-seqs` | 16 (`LLM_TEST_VLLM_MAX_SEQS`) | Sequences decoded together. The hard ceiling on parallel requests; anything above it queues. |
| `--max-num-batched-tokens` | 20000 (`LLM_TEST_VLLM_BATCHED_TOKENS`) | Do not raise it expecting more throughput. Measured on this host, 32768 was **worse**: the KV cache shrank and "Maximum concurrency" fell from 16.45x to 12.03x. |
| `--limit-mm-per-prompt` | `{"image":0,"audio":0,"video":0}` | A text-only workload must zero every modality, including `"video":0`. A modality left at its default reserves memory that the KV cache then does not get. |

Read the numbers vLLM actually gave you in its startup log instead of guessing:

```bash
docker logs <your-vllm-container> 2>&1 | rg "GPU KV cache size|Maximum concurrency"
```

`GPU KV cache size` is the total token budget; `Maximum concurrency for N tokens per request` is how
many full-length requests fit at once. If that number is below `--max-num-seqs`, the KV cache binds
first, not the sequence limit.

Measured on 2026-08-21 (160-token answers, about 1,700-word prompts): 12 concurrent requests finished
in about 7.1 s against 6.7 s for one, an 11.3x throughput gain with flat per-request latency. A
single stream leaves the GPU mostly idle; parallelism is nearly free until a limit above binds.

### App side

| Limit | Where | Default | Effect |
|-------|-------|---------|--------|
| Summary slices in parallel | `services/llm_summarization.py` (`max_workers = min(num_chunks, 4)`) | 4, fixed in code | A long transcript is summarized in slices; at most 4 are in flight per summary, so one summary never uses more than 4 vLLM sequences. |
| Chat streams per user | `chat.limits.max_concurrent_streams` (`core/chat_defaults.py`) | 6 | Simultaneous streaming answers one user can hold open. Edit in the admin chat settings. |
| NLP Celery worker | `--concurrency ${NLP_CONCURRENCY:-4}` (`docker-compose.yml`) | 4 | Summaries and other LLM tasks that run at once. Total sequences wanted is roughly `NLP_CONCURRENCY x 4` for summaries. |

Worked example: with `--max-num-seqs 16`, the NLP worker at 4 and 4 slices per summary asks vLLM for
up to 16 sequences, exactly the server ceiling. Raise `NLP_CONCURRENCY` past 4 only after raising
`--max-num-seqs` (and checking "Maximum concurrency" above still covers it); otherwise the extra
tasks just queue inside vLLM and per-summary latency rises with no throughput gain.

If vLLM runs out of memory, reduce `--max-num-seqs` or `--gpu-memory-utilization`. For slow first
tokens add `--enable-prefix-caching`, and for requests that time out raise `--swap-space`.

For evaluation runs, `scripts/bench/run-summary-eval.sh --concurrency N` applies the same reasoning to the
summary-quality harness. See [Testing](../developer-guide/testing-fixtures.md#summary-evaluation-concurrency).

### LLM Firewall (Self-Hosted Models)

When running vLLM or Ollama on the host machine, Docker containers need firewall rules to reach the LLM server.

**Restrictive approach -- allow only Docker containers:**

```bash
# Allow vLLM only from Docker network
sudo ufw allow from 172.17.0.0/16 to any port 8000 proto tcp comment 'vLLM from Docker'

# Allow Ollama only from Docker network
sudo ufw allow from 172.17.0.0/16 to any port 11434 proto tcp comment 'Ollama from Docker'
```

**Alternative -- use Docker bridge IP in configuration:**

Instead of `localhost`, configure the LLM endpoint as:
- `http://172.17.0.1:8000/v1` (Docker bridge gateway on Linux)
- `http://host.docker.internal:8000/v1` (Docker Desktop on macOS/Windows)

Or add `extra_hosts` to relevant services in `docker-compose.yml`:

```yaml
services:
  backend:
    extra_hosts:
      - host.docker.internal:host-gateway
  celery-nlp-worker:
    extra_hosts:
      - host.docker.internal:host-gateway
```

:::tip
Both the `backend` and `celery-nlp-worker` containers need access to the LLM server. The Settings UI test runs from `backend`, but actual summarization runs from `celery-nlp-worker`.
:::
