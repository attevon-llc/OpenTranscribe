---
title: "Cloud ASR setup: Google, Azure and AWS"
description: "Set up Google Cloud Speech, Azure Speech and Amazon Transcribe as cloud transcription providers: credentials, regions, the S3 bucket, models and common errors."
---
![Settings > Transcription > Cloud providers: Cloud ASR provider list (none configured)](/img/screenshots/settings/settings-cloud-asr-providers.png)

Part of [Cloud transcription providers](./cloud-asr-providers.md). These three use cloud-platform credentials rather than a single key. The others are on [Cloud ASR setup: API-key providers](./cloud-asr-setup-api-key.md) and [Cloud ASR setup: OpenAI](./cloud-asr-setup-openai.md). Prices and languages come from `backend/app/services/asr/catalog.py`.

## Google Cloud Speech

| Item | Value |
|------|-------|
| Provider ID | `google` |
| Status | Experimental |
| Authentication | Service account JSON, not an API key |
| Speakers, vocabulary | Yes, no |
| Translation | No |

```bash
ASR_PROVIDER=google
GOOGLE_CLOUD_CREDENTIALS=/path/to/service-account.json
GOOGLE_ASR_MODEL=chirp-3        # or long, short
```

1. Create a GCP project and enable the Speech-to-Text API.
2. Create a service account with the Cloud Speech Client role and download its JSON key.
3. Mount the file into the backend and worker containers and set `GOOGLE_CLOUD_CREDENTIALS` to its path inside the container, or pass it in the UI config.

| Model | Languages | Price per minute | Notes |
|-------|-----------|------------------|-------|
| `chirp-3` | 100 | $0.024 | Default, best multilingual |
| `long` | 100 | $0.024 | Long recordings |
| `short` | 100 | $0.024 | Short clips |

A language of `auto` falls back to `en-US`, because Google needs an explicit code. The job uses long-running recognition with a one-hour timeout. The connection test makes no network call, so a bad credential still passes it and fails on the first real job.

| Error | Cause and fix |
|-------|---------------|
| `DefaultCredentialsError` | No credentials file found; set `GOOGLE_CLOUD_CREDENTIALS` |
| `403 permission denied` | Service account lacks the Speech role; add it in IAM |

## Azure Speech

| Item | Value |
|------|-------|
| Provider ID | `azure` |
| Status | Experimental |
| Authentication | Key plus region (both required) |
| Speakers, vocabulary | Yes (segment timing), no |
| Translation | No |

```bash
ASR_PROVIDER=azure
AZURE_SPEECH_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
AZURE_SPEECH_REGION=eastus       # must match your resource's region
AZURE_ASR_MODEL=whisper          # or standard
```

| Model | Languages | Price per minute | Notes |
|-------|-----------|------------------|-------|
| `whisper` | 99 | $0.017 | Default, Whisper hosted by Azure |
| `standard` | 100 | $0.017 | Azure's own model |

Speaker detection works only through the `ConversationTranscriber` API. A configuration routed through plain recognition silently returns no speakers rather than an error. As with Google, the connection test makes no network call, so verify with a short file.

| Error | Cause and fix |
|-------|---------------|
| `401 PermissionDenied` | Key and region do not match the Azure resource |
| Region validation error | Typo or unsupported region; the supported regions are listed in `backend/app/schemas/asr_settings.py` |

## Amazon Transcribe (AWS)

| Item | Value |
|------|-------|
| Provider ID | `aws` |
| Status | Tested |
| Authentication | IAM role (preferred) or access key and secret |
| Speakers, vocabulary | Yes, yes (not on `multilingual`) |
| Translation | No |

```bash
ASR_PROVIDER=aws
AWS_REGION=us-east-1
# Leave both blank to use the instance or task role, or set explicit credentials:
AWS_ACCESS_KEY_ID=
AWS_SECRET_ACCESS_KEY=
AWS_ASR_MODEL=standard           # or multilingual, medical
AWS_TRANSCRIBE_BUCKET=my-transcribe-bucket   # required, no default
# AWS_TRANSCRIBE_BUCKET_OWNER=   # account id, only when the bucket is in another account
```

`AWS_TRANSCRIBE_BUCKET` must be a private bucket you own in the same region as `AWS_REGION`. There is no default, because bucket names are global and a guessable one could send audio to someone else's account; every S3 call is pinned to your account id with `ExpectedBucketOwner`. Audio is uploaded to the bucket, transcribed, and deleted afterwards, also on failure.

| Model | Price per minute | Notes |
|-------|------------------|-------|
| `standard` | $0.024 | Default, single language |
| `multilingual` | $0.024 | Code-switching, no custom vocabulary |
| `medical` | $0.075 | HIPAA-eligible, medical vocabulary |

| Error | Cause and fix |
|-------|---------------|
| `AccessDeniedException` | The IAM policy lacks Transcribe permissions (or S3 access to the bucket) |
| `NoSuchBucket` | Bucket missing or in another region than `AWS_REGION` |
| `InvalidClientTokenId` | Bad access key; verify it in IAM |
