---
title: "Workers and queues"
description: "Workers and queues"
---

Part of [Performance Tuning](../operations/performance-tuning.md).

### Worker Configuration

Each worker type has different concurrency and lifecycle settings:

| Worker | Queue(s) | Concurrency | max-tasks-per-child | Rationale |
|--------|----------|-------------|---------------------|-----------|
| GPU | `gpu` | 1 | 100,000 | Sequential GPU processing; keep models warm |
| Download | `download` | 5 | 10 | I/O-bound; restart frequently to release file handles |
| CPU | `cpu,utility,voiceprint-upgrade` | 8 | 20 | CPU-bound; restart to prevent memory leaks |
| Redaction | `redaction` | 2 | 200 | Content-redaction scans; runs under `nice` |
| Cloud ASR | `cloud-asr` | 16 | 50 | Waiting on cloud provider responses |
| NLP | `nlp,celery` | 4 | 50 | LLM API calls; moderate concurrency |
| Embedding | `embedding` | 1 | 500 | Single model loaded; keep warm |
