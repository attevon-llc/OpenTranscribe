---
title: "LLM provider notes"
description: "LLM provider notes"
---
![Add connection > Provider: Cloud and self-hosted groups](/img/screenshots/settings/llm-connections-provider-picker.png)

Part of [LLM Integration](./llm-integration.md).

## Provider notes

### Amazon Bedrock

Bedrock has no API key and no base URL; it is reached through the AWS SDK. Choose **AWS Bedrock**
as the provider. A configuration gets credentials one of two ways:

1. **Enter them in the configuration** (the **Amazon Bedrock account** block: AWS region, Model
   name, Access key ID, Secret access key, Session token). The keys are write-only: stored
   encrypted, never shown again. Tick "Remove the saved credentials" to go back to the server's own.
2. **Leave the key fields blank** and use the server's own AWS credentials (instance role, task role,
   shared profile or environment). On AWS this is the better choice, since a role needs no stored secret.

Newer Claude models are offered only through an **inference profile** (an id starting with `global.`
or a geography prefix); a bare on-demand model id is refused for those. The model must also be
enabled for your account in the Amazon Bedrock console. **Test Connection** answers the failures a
first run hits: no credentials, credentials rejected, access denied, model not enabled, a base model
id that needs an inference profile, and a region without Bedrock or the model.

The IAM identity needs `bedrock:InvokeModelWithResponseStream` (chat and Test Connection) and
`bedrock:InvokeModel` (summaries, topics, speaker ID).

```bash
LLM_PROVIDER=bedrock
BEDROCK_REGION=us-east-1              # falls back to AWS_REGION / AWS_DEFAULT_REGION
BEDROCK_MODEL_NAME=global.anthropic.claude-haiku-4-5-20251001-v1:0
```

Transient capacity errors are retried (botocore `adaptive` mode, up to 8 attempts; tune with
`BEDROCK_RETRY_MODE` and `BEDROCK_MAX_ATTEMPTS`). A bare foundation-model id is prefixed with the
geography derived from `BEDROCK_REGION` (`us.`, `eu.`, `apac.`); a fully qualified id or an
inference-profile ARN is used as given. Run `aws bedrock list-inference-profiles --region <region>`
to see what your account can invoke. Requests carry `requestMetadata` so Bedrock's invocation logs
can be reconciled with usage records.

Bedrock has its own rate card, so OpenTranscribe reports Bedrock usage in tokens only and does not
estimate a dollar cost. See [usage tracking](./usage-tracking.md) and
[AWS Bedrock pricing](https://aws.amazon.com/bedrock/pricing/).

### Groq

Choose **Groq**, paste a key from the Groq console, and pick a model (the default is
`openai/gpt-oss-120b`, 131,072 tokens of context). Groq answers a request containing `logprobs`,
`logit_bias` or `top_logprobs` with an error; OpenTranscribe never sends them. By default Groq does
not keep prompts or answers, but it may log them for up to 30 days to investigate reliability or
abuse; turn on **Zero Data Retention** in your Groq Data Controls to stop that. Models Groq has
retired (for example `llama-3.3-70b-versatile`) are not offered as defaults.

```bash
LLM_PROVIDER=groq
GROQ_API_KEY=<key>
GROQ_MODEL_NAME=openai/gpt-oss-120b
```

### Google Gemini

Choose **Google Gemini** and paste a Gemini API key. OpenTranscribe uses Google's OpenAI-compatible
layer (`https://generativelanguage.googleapis.com/v1beta/openai/`), which Google still calls beta.
**Use a paid key** (a Google Cloud project with billing enabled): under the free tier Google may use
your prompts to improve its products and reviewers may read them, so a transcript should never go
through an unpaid key. The model list Gemini returns names models as `models/<id>`; OpenTranscribe
shows and stores them without the prefix.

```bash
LLM_PROVIDER=gemini
GEMINI_API_KEY=<paid key>
GEMINI_MODEL_NAME=gemini-3.8-flash
```

### Google Vertex AI

Vertex AI has no API key: the **server** signs in to Google Cloud, and every user of this deployment
shares that identity. Set it up once:

1. Enable the Vertex AI API on a Google Cloud project and grant the server's service account the
   **Vertex AI User** role (`roles/aiplatform.user`).
2. Give the server credentials. On GCE, GKE or Cloud Run the attached service account is found
   automatically. Anywhere else, create a service-account key file, mount it into the backend and
   Celery worker containers, and set `GOOGLE_APPLICATION_CREDENTIALS` to its path in `.env`.
3. In **Settings, AI & Chat**, choose **Google Vertex AI**, enter the **project ID** and a **region**
   (`global`, or a region such as `us-central1` or `europe-west4` to keep requests in that region),
   and a model (`google/gemini-3.8-flash`; ids carry the `google/` prefix).

**Test Connection** makes a real one-token generation, which proves the service account may invoke
the model. Vertex's OpenAI-compatible endpoint does not report token usage, so token counts are
estimated. An access token lives an hour; OpenTranscribe refreshes it automatically and never logs
or stores it. Because the identity is the server's, **only an administrator can create, edit or test a Vertex AI
connection** (the API answers 403 `llm_provider_admin_only` to anyone else, and the provider is
hidden from their picker): otherwise any user could point it at any project the server can reach
and spend that quota. An admin can share a Vertex connection with other users, who may then use it
without being able to change or test it.

```bash
LLM_PROVIDER=vertex
VERTEX_PROJECT_ID=<project id>        # falls back to GOOGLE_CLOUD_PROJECT
VERTEX_REGION=global
VERTEX_MODEL_NAME=google/gemini-3.8-flash
GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp-key.json   # not needed on Google Cloud
```

### Tinfoil

Tinfoil runs open-weight models inside confidential-computing enclaves behind an OpenAI-compatible
API (`https://inference.tinfoil.sh/v1`). Tinfoil's own SDK and proxy verify the enclave's
attestation before sending data; a plain OpenAI-compatible client does not, and **this server is
such a client: it does not verify the attestation.** Requests still go to Tinfoil, so Tinfoil is a
remote provider like any other (the redaction setting applies to it). To have the attestation
verified, run the Tinfoil proxy next to the server, set the base URL to its address
(`http://127.0.0.1:3301/v1`) and set `LLM_ALLOW_PRIVATE_ENDPOINTS=true`; the provider stays remote
either way. The model list is public and typed; OpenTranscribe offers the `chat` models only.

```bash
LLM_PROVIDER=tinfoil
TINFOIL_API_KEY=<key>
TINFOIL_MODEL_NAME=gpt-oss-120b
```
