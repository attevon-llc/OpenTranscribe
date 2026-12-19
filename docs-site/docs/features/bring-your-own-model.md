---
description: Connect OpenTranscribe to an AI model you choose, pick a different model for each task, and understand what leaves your machine
---

# Bring your own model

OpenTranscribe does not ship an AI model. For summaries, tag and topic suggestions, speaker-name
suggestions and chat, you connect it to one you choose: a model on your own network (vLLM, Ollama or
any OpenAI-compatible server) or a cloud provider. Everything else (transcription, speaker
detection, search) works without one; see [No LLM mode](./llm-integration.md#no-llm-mode).

This page is the how-to; providers, setup notes and `.env` fallbacks are in [LLM Integration](./llm-integration.md).

## Concepts

| Term | Meaning |
|---|---|
| **Connection** | One saved way to reach a model: a provider, its credentials, and a model name. You can have several. |
| **Default connection** | The connection every task uses unless you choose another one for that task. |
| **Task** | A kind of AI work: **Summaries**, **Chat**, **Speaker suggestions**, **Topics**, and **Personal data detection**. |
| **Local** | The model runs on your network (a vLLM, Ollama or custom endpoint at a loopback, private-network or compose-service address). Transcript text stays on your side. |
| **Cloud provider** | Any other provider. Transcript text is sent to a third party, so it is masked for personal information first (see [What leaves your machine](#what-leaves-your-machine)). |

The server decides local or cloud from where the address leads, never from a setting on the connection, and anything ambiguous counts as cloud. Cards and task rows show **Runs on your network** or **Cloud provider**.

## Add a connection

Open **Settings, AI & Chat, AI connections** and choose **Add connection**. With no connection yet the page explains what a model is used for and says transcription works without one.

![AI connections page with no connection](/img/screenshots/settings/llm-connections-list.png)

The dialog has five steps (**Provider**, **Connect**, **Model**, **Test**, **Save**), with **Back** and **Next**, and works from the keyboard.

### Step 1: Provider

![Provider picker with Cloud providers and Self-hosted groups](/img/screenshots/settings/llm-connections-provider-picker.png)

Search or pick a card, grouped as **Cloud providers** and **Self-hosted and OpenAI-compatible**. Each shows what it needs (**API key**, **AWS credentials**, **Google Cloud credentials** or **No credentials needed**) and the local or cloud badge; a provider needing server-side setup says **Needs setup by an administrator on the server.**

### Step 2: Connect

![Connect step for an API-key provider](/img/screenshots/settings/llm-connections-connect.png)

Give the connection a **Connection name** (shown in lists and task menus), then fill what the
provider needs.

**API key providers** (OpenAI, Anthropic, OpenRouter, Groq, Google Gemini, Tinfoil):
paste the key. The base address is prefilled; change it only if you reach the provider through your
own gateway or proxy. Notes that matter appear on this step: Gemini needs a paid key, Groq has a
data-retention switch, and Tinfoil's attestation is not verified by this server (details in
[Provider data use](#provider-data-use)).

**Local and OpenAI-compatible servers** (vLLM, Ollama, Custom Provider): enter the **Base URL** of
the server, for example `http://192.168.1.10:11434` for Ollama or your vLLM address ending in `/v1`.
The key is optional ("Leave it empty if the server does not need one"). The server is refused if the
address is on a private network unless an administrator sets `LLM_ALLOW_PRIVATE_ENDPOINTS=true`; see
[Environment variables](../configuration/environment-variables.md). **Local LLM servers** lists
servers it finds running on the host, with a **Use this** button.

**Google Vertex AI (administrators only):** Vertex signs in with the server's own Google Cloud
credentials (Application Default Credentials), so there is no key to enter, only the **Google Cloud
project ID** and a **Region**. Only an administrator can create, edit or test one, and the provider
does not appear in other users' picker. An administrator can share the finished connection so that
others can use it. Server setup is in [Google Vertex AI](./llm-provider-notes.md#google-vertex-ai).

**Amazon Bedrock:** enter an AWS access key for this connection, or leave the key fields empty to
use the server's AWS credentials (an IAM role, for example). See
[Amazon Bedrock](./llm-provider-notes.md#amazon-bedrock).

An API key is **write-only**: once saved it can never be displayed again, by anyone, through the UI
or the API.

### Step 3: Model

![Model step with the fetched model list](/img/screenshots/llm-connections/model-step.png)

Where the provider can list its models, **Fetch models** shows them with a **Filter models** box.
You can always type a **Model name** yourself, which is what to do when the list fails or is long.
**Context window and sampling** holds the context window (how much transcript fits in one request,
not a cap on the reply) and the temperature.

### Step 4: Test

OpenTranscribe sends one very small request to check the provider accepts these settings.

![Test succeeded with latency](/img/screenshots/llm-connections/test-success.png)

![Test failed with a reason and what to do](/img/screenshots/llm-connections/test-failure.png)

Success reads "Connected. (model) answered in (N) ms." A failure gives one sentence per class of problem, never the provider's raw error text (it can echo your prompt):

| Reason | What the dialog says |
|---|---|
| `auth_failed` | The provider rejected the API key. Check that the key is correct, active and allowed to use this model. |
| `key_required` | This provider needs an API key. Enter one and test again. |
| `stored_key_unreadable` | The saved API key cannot be read. Enter the key again. |
| `model_not_found` | The provider does not know this model for your account. Check the model name and that your account may use it. |
| `endpoint_not_found` | The server answered, but not at this address. Check the base URL (many servers end it with /v1). |
| `unreachable` | The server could not be reached. Check the base URL, that the server is running, and that this deployment can reach it. |
| `timeout` | The provider took too long to answer. Try again, or check that the server is running and reachable. |
| `rate_limited` | The provider is limiting requests right now. Wait a moment and test again. |
| `quota_exceeded` | The provider reports that the account has no quota or credit left. Check its billing. |
| `endpoint_blocked` | This address is blocked because it points to a private network. Ask an administrator to allow private endpoints for this deployment. (The setting is `LLM_ALLOW_PRIVATE_ENDPOINTS=true`.) |
| `adc_unavailable` | The server has no Google Cloud credentials to sign in with. An administrator needs to set up Application Default Credentials on the server. |
| `credentials_unavailable` | No AWS credentials were found. Enter an access key, or run the server with an AWS role. |
| `config_invalid` | The provider does not accept these settings. Check the region and the model ID. |
| `empty_response` | The provider answered without any text. Check the model name and try again. |
| `provider_error` | The provider reported an error. Try again later. |
| `unknown` | The test failed for a reason that is not recognized. Check the settings and try again. |

The same classes (plus `budget_refused` and `egress_refused`) are what a connection's health shows after a real call fails.

If you change a setting after a test, the result is marked stale; test again.

### Step 5: Save

![Saved connection list with badges and health](/img/screenshots/settings/llm-connections-list.png)

**Save** is the normal path after a passing test. **Save without testing** is available if the test
failed or you skipped it; the connection then shows **Not tested**, and features that use it may
fail until you test it. After saving, **Use as my default** makes it the connection every task
without its own choice uses, and **Choose models per task** opens the task panel.

## Manage connections

Each card shows the name, provider, model, the local or cloud badge, health, usage, and the tasks
that use it. The menu **Actions for (the connection name)** offers:

- **Edit** reopens the steps with the saved values; the key is not shown.
- **Replace API key**: a write-only field; the new key is saved at once and tested (**Replace and test**), and the old one is gone for good. Leaving the key empty on any edit keeps the stored one.
- **Test now** re-runs the test with the stored credentials.
- **Disable / Enable**: a disabled connection is skipped, and tasks assigned to it use your default connection ("Disabled. The tasks that used it use your default connection."). Enabling restores its settings. The default connection cannot be disabled, and a disabled one cannot be made the default; through the API these are `409` answers with the codes `llm_default_connection_cannot_be_disabled` and `llm_connection_disabled`.
- **Set as default**.
- **Delete** asks for confirmation and names the tasks affected, for example "Used for Chat and
  Summaries. These tasks will use (the default connection's name) after deletion." If no default is
  left the message is "These tasks will stop working until you choose another connection."

![Delete confirmation naming the tasks that fall back](/img/screenshots/llm-connections/delete-confirmation.png)

**Health** on a card is **Healthy**, **Failing** with the reason and time (for example "Rate limited"), **Not tested**, or "Not used by any feature yet". **Usage** is the tokens used in the last 30 days and an estimated cost ("about $..."), or **Not priced**; your provider's bill is the authority. Limits and the administrator's spend view: [Usage tracking](./usage-tracking.md).

## A model for each task

By default every task uses your default connection. **Models for each task** lets you pick another
connection per task, for example a large cloud model for summaries and a small local one for topics.

![Models for each task panel](/img/screenshots/llm-connections/task-panel.png)

| Task | What it does |
|---|---|
| **Summaries** | Writes the AI summary of a recording. |
| **Chat** | Answers questions about your recordings in chat. A conversation keeps the model it started with. |
| **Speaker suggestions** | Suggests who is speaking. Suggestions are never applied automatically. |
| **Topics** | Finds the main topics of a recording. |
| **Personal data detection** | Finds personal information in transcripts so it can be masked. Local connections only. |

Locality is judged per call, so a summary on a local server and chat on a cloud provider each follow
their own rule. A row whose assigned connection cannot be used right now says the task will not run
until you fix or change it.

## What leaves your machine

- **Local connection:** transcript text goes only to your own server and is **not masked**, because
  masking there would cost answer quality and buy no privacy.
- **Cloud provider:** transcript text goes to a third party, so personal information (names, phone
  numbers, e-mail addresses and similar) is **masked before it is sent**.

### The masking floor for cloud providers

This holds **even when a user has content redaction turned off**. It is a deployment-wide setting,
**Mask personal information before remote LLM providers**, on by default. A super admin can change
it under **Settings, Privacy & Redaction, Redaction Policy**. Consequences you will notice:

- A file's first summary for a cloud provider waits until its personal-information scan has finished.
- Chat masks an excerpt entirely when its scan is not ready, rather than send it.
- A model on your own network is not affected.

A separate admin switch, **Mandate masking before every LLM provider (including self-hosted)**,
masks for local models too. Display-side redaction of what the model writes is a different layer; see
[Content redaction](./content-redaction.md).

### The AI redaction detector is local-only

The optional AI detector for personal data (task **Personal data detection**) sends the **raw**
transcript to the model to find personal information. It therefore only runs on a local connection.
The task menu lists only local connections ("Only connections on your own network are offered"), and
if the task resolves to a cloud connection the detector is skipped and nothing is sent.

## Provider data use

What each cloud provider does with what you send is the provider's own policy. Groq's retention and Zero Data Retention switch, Gemini's paid-key requirement, Vertex AI and Tinfoil's unverified attestation are in [Provider notes](./llm-provider-notes.md). All of them, including Tinfoil through a local proxy, count as cloud providers.

## Next steps

- [LLM Integration](./llm-integration.md): providers, `.env` fallbacks, turning AI features off
- [Content redaction](./content-redaction.md)
- [Usage tracking](./usage-tracking.md)
