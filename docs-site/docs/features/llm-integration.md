---
title: LLM Integration
---

# LLM Integration

OpenTranscribe uses a Large Language Model (LLM) provider for AI features: summaries, topic and tag
suggestions, speaker name suggestions and chat. Transcription, speaker detection and search work
without one (see [No LLM mode](#no-llm-mode)).

## Supported providers

| Provider | Notes |
|---|---|
| **vLLM** | Self-hosted, OpenAI-compatible server |
| **OpenAI** | GPT models |
| **Anthropic** | Claude models through the first-party API |
| **Ollama** | Local LLM server |
| **OpenRouter** | Many models through one API |
| **Amazon Bedrock** | AWS-native access to Claude, Nova, Llama and Mistral; no API key required |
| **Groq** | Fast hosted open-weight models (gpt-oss) over an OpenAI-compatible API |
| **Google Gemini** | Gemini API through its OpenAI-compatible layer; needs a paid key |
| **Google Vertex AI** | Gemini on Google Cloud; signs in with the server's Google credentials, no API key |
| **Tinfoil** | Open-weight models in confidential-computing enclaves (attestation is not verified by this server) |

## What the AI features do

- **Summaries** in the BLUF (Bottom Line Up Front) layout: executive summary, key points, speaker
  analysis and talk time, action items, decisions. Output can be generated in 12 languages
  (Settings, Transcription, Language for AI features).
- **Speaker name suggestions** from the conversation. They are never applied automatically; you
  confirm each one.
- **Auto-Labeling (Tags & Collections):** after transcription the LLM suggests tags and collections
  with a confidence score. Suggestions at or above the threshold (default 0.75) are applied
  automatically, near-duplicate tag names are matched to existing tags, and related files from one
  batch upload can be grouped into a shared collection. Applied labels show a sparkle icon.
  Configure in Settings, AI & Chat, Auto-Labeling (Tags & Collections).
- **Chat** with your transcripts: see [RAG chat](./rag-chat.md).
- **Organization Context** (Settings, Organization Context): terminology and acronyms added to
  summarization and speaker-identification prompts.
- **Per-collection prompts:** a collection can carry a default summary prompt. Priority is per-file
  prompt, then collection prompt, then your default, then the system default.

## Configuration

Configure providers in **Settings, AI & Chat, AI connections** with **Add connection**; the steps, the
test results, per-task models and what leaves your machine are in
[Bring your own model](./bring-your-own-model.md). Each user can have their own configurations, and the model
list is discovered from the provider where it offers one (vLLM, Ollama, Anthropic, Groq, Gemini,
Tinfoil and other OpenAI-compatible servers; Vertex AI offers none). The `.env`
variables are only the deployment's fallback defaults; a configuration saved in the UI takes
precedence:

```bash
LLM_PROVIDER=vllm  # or: openai, anthropic, ollama, openrouter, bedrock, groq, gemini, vertex, tinfoil
VLLM_BASE_URL=http://your-vllm-server:8000/v1
VLLM_MODEL_NAME=<your-model>
OPENAI_API_KEY=<key>
ANTHROPIC_API_KEY=<key>
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL_NAME=<your-model>
```

Endpoints on a private network are refused unless `LLM_ALLOW_PRIVATE_ENDPOINTS=true`; see
[Environment variables](../configuration/environment-variables.md). Defaults when no model is set:
Anthropic `claude-haiku-4-5`, Ollama `llama2:7b-chat` (set a current model of your own).

## What reaches the provider

Transcript text sent to an LLM is masked or not depending on **where the model runs**, not on a
global setting:

- A **local** model (a vLLM, Ollama or custom endpoint whose address is loopback, a private network
  or a compose service name) receives the text unmasked. It never leaves your machine, and masking
  would only cost answer quality.
- A **remote** provider receives masked text, because sending unredacted personal data to a third
  party is a data-egress event. This holds even when the user's own redaction is off (the **Mask personal information before remote LLM providers** setting, on by default; see [Bring your own model](./bring-your-own-model.md#the-masking-floor-for-cloud-providers)).
- Anything ambiguous reads as remote.
- A super admin can turn on **Mandate masking before every LLM provider (including self-hosted)** (Settings, Privacy & Redaction, Redaction Policy). It masks for every provider, local included.

This rule applies to chat excerpts and to the other features that send transcript text. The
voice-versus-name gender comparison follows the same split: only a local model receives it. The
display-side redaction of what the model writes is separate; see
[Content redaction](./content-redaction.md).

## Turning AI features off

### Automatic AI suggestions

After a file is transcribed, OpenTranscribe can automatically ask your configured AI provider for two things, and each one sends the transcript text to that provider. Both are **on by default** and each has its own switch:

| Switch | Where | What it controls |
|---|---|---|
| **Suggest tags and collections automatically after transcription** (`auto_topic_extraction`) | Settings → AI & Chat → Auto-Labeling (Tags & Collections) | The topic-extraction step that produces tag and collection suggestions. Suggestions are applied automatically only if Auto-Labeling itself is on; otherwise you review them. |
| **Suggest speaker names automatically with AI** (`auto_llm_speaker_identification`) | Settings → Speaker Identification → Voice Attributes | The AI step that suggests who each speaker is. Suggestions are never applied automatically; you confirm each one. It is independent of voice-attribute (gender) detection. |

The switches only affect the automatic step. The manual buttons on a file (suggest speaker names, extract suggestions, auto-label, reprocessing selected stages) always work. With no AI provider configured the switches are disabled, because nothing is sent either way. The background recovery sweep respects the switches too: it will not re-queue a step you turned off.

Administrators can set a deployment-wide default by adding the system settings `auto_llm.topic_extraction` or `auto_llm.speaker_identification` with the value `false`; a user's own choice always wins over it.

### Disable AI summary generation

Users can disable automatic AI summarization:

- **Per-upload**: Turn **Generate AI summary** off on the **Options** step of the upload dialog to skip summarization for a specific file
- **User default**: Turn off **Auto-generate summaries** in Settings → LLM Provider Configuration → AI Summary Settings to prevent automatic summarization after every transcription
- Disabling auto-summarize does not prevent manual summarization — users can still click **Generate AI Summary** on any transcript at any time

### Prompt sharing

Custom AI prompts can be shared between users:

- Users can share a custom summarization prompt with all users (**Share with all users**)
- Shared prompts appear for the other users under **Shared by Others**, and in the prompt selection dropdown alongside their own prompts
- Sharing is managed from Settings → AI Summarization Prompts
- Useful for standardizing summarization output across a team without each member creating identical prompts
- The owner turns sharing on or off for their own prompt. In an organization, an organization admin can do it for a member's prompt; being a platform administrator is not enough. A personal workspace belongs to its owner alone, and a prompt in another organization or workspace is not reachable and answers "not found". A deployment without organizations keeps administrator access to every user's prompts.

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

## No LLM Mode

OpenTranscribe works without any LLM configuration. Leave `LLM_PROVIDER` empty (and configure no
provider in **Settings → LLM Provider Configuration**) and these still work in full:

- **Transcription** and **speaker diarization**
- **Cross-recording speaker matching** (voiceprints are local models, not an LLM)
- **Search — keyword *and* semantic.** The embedding model runs inside your OpenSearch container;
  an embedding model is not a language model
- **Content redaction** (the optional LLM detector is off by default)
- Tags, collections, sharing, exports, subtitles, watch sources, analytics

These need a provider:

- AI summarization
- Topic / tag / collection suggestions
- Speaker identification suggestions from conversational content
- **AI Chat** — the chat page shows a setup prompt instead of a composer

Adding a provider later is retroactive: existing recordings become summarizable and chattable
immediately, with no re-processing.

Full breakdown: [Working Without an AI Model](../user-guide/without-an-ai-model.md).

## Next steps

- [User Guide: AI Summarization](../user-guide/ai-summarization.md)
- [Usage tracking](./usage-tracking.md)
- [Environment Variables](../configuration/environment-variables.md)
- [FAQ](../faq.md)
