# Text carried over from deleted `docs/` guides (DOC-2)

DOC-2 deleted the loose guides under `docs/`. Most were covered by a docs-site page or were
history. The blocks below are the parts the site does not have. Each block is copied verbatim
from the named file at commit `4bfd587b0` (`git show 4bfd587b0:<path>` gives the whole file; the
two blocks added in session 2 are from `9b4754aa9`) and sits
under the docs-site section it belongs to; the phase-5 work item for that section places it.

The text is copied, not checked. Before placing a block, check every setting name, command,
path and number in it against the code (`.env.example`, `backend/app/`, `scripts/`): several
of these guides were last revised for v0.4.0. Delete a block from this file in the commit that
places it. The file is deleted when it is empty.

| Block | From | Lines | Section | Suggested page |
|---|---|---|---|---|
| YouTube cookie sign-in and ban recovery | `docs/YOUTUBE_COOKIE_AUTH.md` | 29-161, 219-499, 640-662 | Using the app | `user-guide/uploading-files.md` (settings rows: Reference, `configuration/environment-variables.md`) |
| Cloud speech-to-text providers: setup and checks | `docs/ASR_CLOUD_TESTING.md` | 19-630 | Models and integrations | `features/transcription.md` |
| Response cache: lifetimes and manual invalidation | `docs/CACHE_INVALIDATION.md` | 3-249 | Developers | `developer-guide/architecture.md` |
| Docs site DNS records | `docs/CUSTOM_DOMAIN_SETUP.md` | 359-372 | Developers | `developer-guide/contributing.md` |
| Pipeline timing: per-stage marker tables, queries and recipes | `docs/PIPELINE_TIMING.md` | 47-149, 174-299 | Developers | `developer-guide/performance-testing.md` ("Pipeline timing markers" has the verified part) |
| FIPS 140-2 validated deployment: host, images, overlay, checks | `docs/FIPS_COMPLIANCE.md` | 36-609 | Operations | `operations/fips-mode.md` |

Headings inside a block are pushed down two levels so this file keeps one outline.

## Using the app

### YouTube cookie sign-in and ban recovery

From `docs/YOUTUBE_COOKIE_AUTH.md`.

#### Why Cookie Authentication?

**Without cookies:** Can only download public videos
**With cookies:** Can download sign-in required, age-restricted, and members-only videos

**Anti-Bot Benefit:** Cookies make your downloads look like normal browser traffic, reducing bot detection risk.

---

#### ⚠️ CRITICAL: Account Ban vs IP Ban

##### Two Types of Bans

**IP Ban (what you likely have):**
- Your machine's IP address is flagged
- Affects ALL activity from that IP
- Browser shows "Are you a bot?" challenge
- Temporary - usually clears after IP change + 24-48 hours

**Account Ban (much worse!):**
- Your Google account gets suspended
- Permanent - affects all Google services
- Can happen if you use cookies from a banned IP

##### The Risk of Cookies on a Banned IP

**DANGER:** If you use cookies from your Google account while your IP is banned, YouTube will associate your legitimate account with bot behavior and could ban your ACCOUNT permanently.

**Safe approach:**
1. Enable VPN → Get new IP
2. Clear all browser cookies
3. Wait 24-48 hours
4. THEN log into YouTube fresh (with new IP)
5. THEN set up cookie extraction

**Never use cookies from the banned IP period!**

---

#### Do You Even Need Cookies?

**Most users don't!** Ask yourself:

❌ **Public videos only?** → Don't need cookies (90% of YouTube)
✅ **Age-restricted videos?** → Need cookies
✅ **Members-only content?** → Need cookies
✅ **Private/unlisted videos?** → Need cookies

**Recommendation:** Run WITHOUT cookies for 24-48 hours first. The anti-bot features (staggering, jitter, rate limits) work perfectly without cookies and keep your Google account safe.

---

#### Setup Methods

##### Method A: Browser Extraction (Recommended for XRDP/GUI)

**Requirements:**
- Firefox installed in Docker container
- Browser profile directory accessible to container
- You logged into YouTube in that browser

**Step 1: Add Firefox to backend container**

Edit `backend/Dockerfile.prod`, add after other apt-get installs:

```dockerfile
RUN apt-get update && \
    apt-get install -y firefox-esr && \
    rm -rf /var/lib/apt/lists/*
```

**Step 2: Mount your Firefox profile**

Edit `docker-compose.yml`, add under backend service volumes:

```yaml
volumes:
  - ~/.mozilla/firefox:/home/appuser/.mozilla/firefox:ro
```

**Step 3: Enable in `.env`**

```bash
YOUTUBE_COOKIE_BROWSER=firefox
```

**Step 4: Rebuild and restart**

```bash
docker build -t davidamacey/opentranscribe-backend:latest -f backend/Dockerfile.prod backend/
./opentr.sh restart-backend
```

**Step 5: Log into YouTube**

Open Firefox on your Linux machine and log into YouTube. The cookies are automatically shared with the container.

---

##### Method B: Manual Cookie File (Headless Servers)

**Best for:** Servers without GUI/XRDP

**Step 1: Export cookies from your desktop browser**

1. Install browser extension "Get cookies.txt LOCALLY" (Firefox/Chrome)
2. Visit youtube.com while logged in
3. Click extension to export `cookies.txt`
4. Copy file to server

**Step 2: Mount cookies.txt to container**

Edit `docker-compose.yml`, add under backend service volumes:

```yaml
volumes:
  - /path/to/cookies.txt:/app/cookies.txt:ro
```

**Step 3: Enable in `.env`**

```bash
YOUTUBE_COOKIE_FILE=/app/cookies.txt
```

**Step 4: Restart**

```bash
./opentr.sh restart-backend
```

---


#### Recovering from IP Ban

##### Signs You're Banned

- Browser shows "Are you a bot?" challenge
- Downloads fail with "sign in to confirm you're not a bot" error
- Happens even with different YouTube accounts

##### ⚠️ CRITICAL: Clear Celery Queue First!

**BEFORE starting containers**, you must purge old failed tasks:

```bash
# Start Redis only
docker compose up -d redis

# Purge ALL queued tasks (old download attempts)
docker run --rm --network opentranscribe_default \
  -e REDIS_HOST=redis \
  -e REDIS_PORT=6379 \
  davidamacey/opentranscribe-backend:latest \
  celery -A app.core.celery purge -f

# Alternative: Use redis-cli to clear everything
docker exec -it opentranscribe-redis redis-cli FLUSHDB
```

**Why this matters:** Celery will auto-retry old failed downloads when backend starts. This will immediately trigger bot detection again!

##### Recovery Steps (MUST DO IN ORDER!)

###### 1. Enable VPN (CRITICAL!)

```bash
# Enable PIA VPN or any VPN service
# Verify new IP:
curl ifconfig.me
```

**DO NOT proceed without VPN!** Testing without VPN reinforces the ban.

###### 2. Clear Browser Cookies

- Firefox: Settings → Privacy → Clear Data → Cookies
- Chrome: Settings → Privacy → Clear Browsing Data → Cookies

This removes "tainted" cookies associated with the banned IP.

###### 3. Restart Browser with VPN Active

Open browser, verify YouTube doesn't show bot challenge. If it does, cycle VPN to a new IP.

###### 4. Log into YouTube Fresh

Log in with VPN active. These are "clean" cookies tied to the new IP.

###### 5. Set Up Cookie Authentication

Follow Method A or B above using the fresh cookies.

###### 6. Test Conservatively

**Start with anti-bot features but NO cookies:**

```bash
# Keep these in .env (default - already enabled):
YOUTUBE_PLAYLIST_STAGGER_ENABLED=true
YOUTUBE_PRE_DOWNLOAD_JITTER_ENABLED=true
YOUTUBE_USER_RATE_LIMIT_ENABLED=true

# Leave cookies disabled initially:
YOUTUBE_COOKIE_BROWSER=
YOUTUBE_COOKIE_FILE=
```

**Testing schedule:**

```bash
# Hour 0: Restart backend to pick up the .env changes above
./opentr.sh restart-backend

# Hour 0: Test ONE public video
# Submit single video, wait 15 minutes

# Hour 1: Test small playlist (2-3 videos)
# Check logs for staggering:
docker logs opentranscribe-celery-worker 2>&1 | grep "scheduled"

# Hour 2: 5 videos
# Hour 4: 10 videos
# Hour 8: 20 videos

# Day 2: Normal usage (50/hour, 500/day)
```

**Check logs during testing:**

```bash
# Verify jitter is working
docker logs opentranscribe-celery-worker 2>&1 | grep "jitter"
# Should see: "Applying pre-download jitter: X.Xs"

# Verify staggering is working
docker logs opentranscribe-celery-worker 2>&1 | grep "scheduled"
# Should see progressive delays

# Check for errors
docker logs opentranscribe-celery-worker 2>&1 | grep -i "error\|sign"
```

**If you see ANY errors: STOP immediately and wait 24 hours.**

###### 7. After 48 Hours: Consider Cookies (Optional)

If 48 hours pass with no errors AND you need sign-in required videos:

```bash
# Only NOW add cookies (with VPN still active)
YOUTUBE_COOKIE_BROWSER=firefox

# Your cookies are now tied to the clean VPN IP
```

---

#### Configuration Reference

##### Cookie Authentication

```bash
# Browser extraction (auto-detects cookies)
YOUTUBE_COOKIE_BROWSER=firefox
# Options: firefox, chrome, chromium, edge, safari, opera

# Explicit cookie file (manual export)
YOUTUBE_COOKIE_FILE=/app/cookies.txt
```

##### Rate Limiting (Prevents Future Bans)

```bash
# Enable rate limiting
YOUTUBE_USER_RATE_LIMIT_ENABLED=true

# Quotas per user
YOUTUBE_USER_RATE_LIMIT_PER_HOUR=50    # Downloads per hour
YOUTUBE_USER_RATE_LIMIT_PER_DAY=500    # Downloads per day
```

##### Playlist Staggering (Prevents Simultaneous Requests)

```bash
# Enable staggering
YOUTUBE_PLAYLIST_STAGGER_ENABLED=true

# Delay settings
YOUTUBE_PLAYLIST_STAGGER_MIN_SECONDS=5    # Min delay between videos
YOUTUBE_PLAYLIST_STAGGER_MAX_SECONDS=30   # Max delay (caps here)
YOUTUBE_PLAYLIST_STAGGER_INCREMENT=5      # Delay increases per video
```

##### Pre-Download Jitter (Adds Randomness)

```bash
# Enable jitter
YOUTUBE_PRE_DOWNLOAD_JITTER_ENABLED=true

# Random delay range
YOUTUBE_PRE_DOWNLOAD_JITTER_MIN_SECONDS=2
YOUTUBE_PRE_DOWNLOAD_JITTER_MAX_SECONDS=15
```

---

#### Best Practices Going Forward

##### Conservative Usage Patterns

**Good patterns (low risk):**
- Single videos throughout the day
- Small playlists (<10 videos) with default staggering
- Total: 20-30 videos/day spread over 8+ hours

**Moderate patterns (medium risk):**
- Medium playlists (10-30 videos) with staggering
- Total: 50-100 videos/day spread over full day

**Aggressive patterns (high risk):**
- Large playlists (50+ videos) back-to-back
- Total: 500 videos/day at rate limit max
- May work, but increases detection risk

##### If Errors Occur

**First error:**
- STOP all downloads immediately
- Wait 1 hour
- Test with single video

**Second error within 24 hours:**
- STOP completely
- Wait 24-48 hours
- May need to cycle VPN IP

**Third error:**
- Consider IP/account is flagged
- Switch VPN server/region
- Wait 48 hours minimum
- Consider reducing limits by 50%

---

#### Troubleshooting

##### "Containers auto-retry old failed tasks!"

**Problem:** Celery recovers failed tasks when backend starts, immediately triggering bot detection again.

**Solution:** Purge queue BEFORE starting:

```bash
# Start Redis only
docker compose up -d redis

# Purge ALL queued tasks
docker run --rm --network opentranscribe_default \
  -e REDIS_HOST=redis \
  davidamacey/opentranscribe-backend:latest \
  celery -A app.core.celery purge -f

# Or use redis-cli
docker exec -it opentranscribe-redis redis-cli FLUSHDB

# NOW restart backend
./opentr.sh restart-backend
```

##### "Still getting sign-in errors after enabling cookies"

**Check 1:** Is Firefox installed in the container?

```bash
docker exec opentranscribe-backend firefox --version
```

**Check 2:** Is the profile directory mounted?

```bash
docker exec opentranscribe-backend ls -la /home/appuser/.mozilla/firefox/
```

**Check 3:** Are you using VPN consistently?

Make sure VPN was active when you logged into browser AND when testing downloads.

**Check 4:** Check logs for cookie extraction

```bash
docker logs opentranscribe-celery-worker 2>&1 | grep -i cookie
```

##### "Videos work individually but playlists trigger bans"

**Solution:** Increase stagger delays temporarily

```bash
# Add to .env:
YOUTUBE_PLAYLIST_STAGGER_MIN_SECONDS=30
YOUTUBE_PLAYLIST_STAGGER_MAX_SECONDS=120

# Test with small playlists (2-3 videos) first
```

##### "Cookies expire or stop working"

**Cause:** YouTube sessions expire after ~2 weeks of inactivity

**Solution:** Log into YouTube in browser again to refresh cookies. No config changes needed.

---


#### Security Notes

- **Your Google password is NEVER stored** - only session cookies are used
- Cookies are read-only from browser database files
- Container only has read access to your browser profile
- Cookies are only used for yt-dlp downloads, not stored anywhere else

---

#### Disabling Cookie Authentication

To go back to non-authenticated downloads:

```bash
# Remove or comment out in .env:
# YOUTUBE_COOKIE_BROWSER=
# YOUTUBE_COOKIE_FILE=

# Restart backend
./opentr.sh restart-backend
```

Anti-bot features (staggering, jitter, rate limits) still work without cookies.


## Models and integrations

### Cloud speech-to-text providers: setup and checks

From `docs/ASR_CLOUD_TESTING.md`.

#### Deployment Mode: API-Lite (`DEPLOYMENT_MODE=lite`)

OpenTranscribe v0.4.0 introduces a lightweight deployment mode that removes the GPU worker entirely and routes all transcription through cloud ASR providers.

```bash
# .env
DEPLOYMENT_MODE=lite          # Disables GPU worker, enables cloud-only mode
ASR_PROVIDER=deepgram         # Required: set a cloud provider as default
```

**How it differs from full mode:**

| Aspect | `full` (default) | `lite` |
|--------|-----------------|--------|
| GPU worker | Required | Not started |
| Local (GPU) ASR | Yes | No |
| Cloud ASR | Optional | Required |
| PyAnnote diarization | Yes | Depends on provider |
| WhisperX models | Downloaded | Not downloaded |
| Min RAM for transcription | ~6GB VRAM | 0 (host RAM only) |
| Docker image size | ~12GB | ~3GB |

**Use cases for `lite` mode:**
- Deploying on CPU-only servers without GPU hardware
- Cost-optimized cloud deployments where GPU instances are too expensive
- Edge deployments with limited resources
- Development/testing without a GPU

**Limitations of `lite` mode:**
- No local fallback if cloud provider fails
- Speaker diarization depends entirely on the chosen provider's capabilities
- Translation to English requires a provider that supports it (only `whisper-1` via OpenAI)
- pyannote.ai provider (`transcribe()`) is not yet implemented (Phase A stub)

#### Custom Vocabulary

Several providers support custom vocabulary to improve accuracy for domain-specific terms, proper nouns, and jargon.

| Provider | Feature Name | Max Terms | Format |
|----------|-------------|-----------|--------|
| Local | `initial_prompt` | Unlimited | Free-text hint to Whisper |
| Deepgram | Keywords | 100 per request | List of strings with optional weight |
| AssemblyAI | `word_boost` | Unlimited | List of strings |
| AWS | Custom Vocabulary | 256 terms | S3-uploaded vocab file |
| Speechmatics | `additional_vocab` | Unlimited | List of strings |
| Gladia | `custom_vocabulary` | Unlimited | List of strings |
| OpenAI | No vocabulary support | — | — |
| Google | No vocabulary support | — | — |
| Azure | No vocabulary support | — | — |
| pyannote.ai | No vocabulary support | — | Phase A stub only |

**Configuration via Settings UI:** Settings → Transcription → Provider & Model → Edit Config → Custom Vocabulary field accepts comma-separated terms, stored per-provider config in the database.

**Custom vocabulary is passed to the provider at transcription time.** The local provider passes vocabulary as an `initial_prompt` to Whisper (e.g., `"Vocabulary: PyAnnote, WhisperX, CTranslate2"`), which biases the model toward those spellings.

---

#### Local Provider

No keys, no network. Requires a CUDA-capable GPU.

| Item | Value |
|------|-------|
| Provider ID | `local` |
| Default model | `large-v3-turbo` |
| Diarization | Yes (PyAnnote) |
| Translation | `large-v3` and `large-v2` only (`large-v3-turbo` cannot translate) |
| Vocabulary | Yes |

**.env configuration:**
```bash
ASR_PROVIDER=local          # default
WHISPER_MODEL=large-v3-turbo
```

**Quick validation:**
```bash
# Check GPU is visible inside the container
docker exec opentranscribe-celery-worker nvidia-smi

# Upload any short audio file via the UI -- should process without errors
```

---

#### Deepgram

| Item | Value |
|------|-------|
| Provider ID | `deepgram` |
| Console | https://console.deepgram.com |
| Key format | `dg_*` |
| Default model | `nova-3` |
| Diarization | Yes |
| Translation | No |
| Vocabulary | Yes (up to 100 keywords) |
| SDK | `deepgram-sdk>=3.0.0` |

**.env variables:**
```bash
ASR_PROVIDER=deepgram
DEEPGRAM_API_KEY=dg_xxxxxxxxxxxxxxxx
DEEPGRAM_MODEL=nova-3          # or nova-3-medical, nova-2
```

**UI configuration:** Settings > Transcription > Provider & Model > Add Config > Deepgram > paste API key > select model > Test Connection.

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `nova-3` | 36 | $0.0043 | Default, best accuracy |
| `nova-3-medical` | 1 (English) | $0.0043 | Medical terminology |
| `nova-2` | 36 | $0.0043 | Legacy |

**Expected behavior:**
- `validate_connection()` calls `client.manage.v("1").get_projects()` -- succeeds if the key has any project access.
- Diarization uses Deepgram's native utterance-based speaker labels (0-indexed integers normalized to `SPEAKER_XX`).
- `language: "auto"` sends `language=None` to Deepgram for auto-detection.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401 Unauthorized` | Invalid or expired key | Regenerate key in Deepgram console |
| `deepgram-sdk not installed` | Missing SDK in container | Included in full image; check `DEPLOYMENT_MODE` |
| Empty transcript | Audio format not supported | Convert to WAV/MP3 first |

**Free tier:** $200 credit on signup.

---

#### AssemblyAI

| Item | Value |
|------|-------|
| Provider ID | `assemblyai` |
| Console | https://www.assemblyai.com/dashboard |
| Key format | Starts with `aai_` (some legacy keys don't) |
| Default model | `universal` |
| Diarization | Yes (all models) |
| Translation | No |
| Vocabulary | Yes (`word_boost`) |
| SDK | `assemblyai>=0.30.0` |

**.env variables:**
```bash
ASR_PROVIDER=assemblyai
ASSEMBLYAI_API_KEY=aai_xxxxxxxxxxxxxxxx
ASSEMBLYAI_MODEL=universal      # or universal-multilingual, slam-1, nano
```

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `universal` | 1 (English) | $0.0025 | Default |
| `universal-multilingual` | 99 | $0.0045 | Auto language detection |
| `slam-1` | 1 (English) | $0.0062 | Highest accuracy |
| `nano` | 1 (English) | $0.0020 | Budget-friendly |

**Expected behavior:**
- `validate_connection()` does a lightweight `GET /v2/transcript?limit=1` with the API key in the `authorization` header.
- Speaker labels are single letters (`"A"`, `"B"`, ...) normalized to `SPEAKER_00`, `SPEAKER_01`, etc.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401 Unauthorized` | Bad API key | Check key in AssemblyAI dashboard |
| `402 Payment Required` | Exhausted free tier | Add payment method |
| Timeout on long files | Large audio + `slam-1` | Use `universal` for faster turnaround |

**Free tier:** Available (limited hours/month).

---

#### OpenAI

| Item | Value |
|------|-------|
| Provider ID | `openai` |
| Console | https://platform.openai.com/api-keys |
| Key format | `sk-*` |
| Default model | `gpt-4o-transcribe` |
| Diarization | No (neither model supports it) |
| Translation | `whisper-1` only |
| Vocabulary | No |
| File limit | **25 MB maximum** |
| SDK | `openai>=1.0.0` |

**.env variables:**
```bash
ASR_PROVIDER=openai
OPENAI_API_KEY=sk-xxxxxxxxxxxxxxxx    # shared with LLM provider if also using OpenAI
OPENAI_ASR_MODEL=gpt-4o-transcribe   # or whisper-1
```

**Models:**

| Model | Languages | Price/min | Translation | Notes |
|-------|-----------|-----------|-------------|-------|
| `gpt-4o-transcribe` | — | $0.006 | No | Higher accuracy, default |
| `whisper-1` | 99 | $0.006 | Yes | Supports translate to English |

**Expected behavior:**
- `validate_connection()` calls `client.models.list()` to verify the API key.
- No diarization at all. If diarization is needed, use a different provider.
- Files over 25 MB are rejected before upload.
- `whisper-1` returns `avg_logprob` per segment, converted to confidence via `exp()`.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `413 / file too large` | Audio exceeds 25 MB | Compress audio or use a different provider |
| `401 invalid_api_key` | Bad or revoked key | Regenerate at platform.openai.com |
| `429 rate_limit_exceeded` | Too many concurrent requests | Wait and retry, or upgrade plan |
| No speaker labels | Expected behavior | OpenAI does not support diarization |

**Free tier:** None (pay-as-you-go). New accounts may have usage limits.

---

#### Google Cloud Speech

| Item | Value |
|------|-------|
| Provider ID | `google` |
| Console | https://console.cloud.google.com/speech |
| Authentication | Service account JSON (not API key) |
| Default model | `chirp-3` |
| Diarization | Yes |
| Translation | No |
| Vocabulary | No |
| SDK | `google-cloud-speech>=2.24.0` |

**.env variables:**
```bash
ASR_PROVIDER=google
GOOGLE_CLOUD_CREDENTIALS=/path/to/service-account.json
GOOGLE_ASR_MODEL=chirp-3        # or long, short
```

**Setup steps:**
1. Create a GCP project at https://console.cloud.google.com
2. Enable the Speech-to-Text API
3. Create a service account with the "Cloud Speech Client" role
4. Download the JSON key file
5. Mount/copy the JSON file into the backend container
6. Set `GOOGLE_CLOUD_CREDENTIALS` to the path inside the container (or pass via UI config)

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `chirp-3` | 100+ | $0.024 | Default, best multilingual |
| `long` | 100+ | $0.024 | Optimized for long recordings |
| `short` | 100+ | $0.024 | Optimized for short clips |

**Expected behavior:**
- `validate_connection()` instantiates a `SpeechClient` -- succeeds if `GOOGLE_APPLICATION_CREDENTIALS` is valid.
- Speaker tags are 1-indexed integers from Google (1, 2, 3...) converted to 0-indexed `SPEAKER_XX` labels.
- `language: "auto"` defaults to `"en-US"` (Google requires an explicit language code).
- Uses `long_running_recognize` with a 1-hour timeout.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `DefaultCredentialsError` | No credentials file found | Set `GOOGLE_CLOUD_CREDENTIALS` or `GOOGLE_APPLICATION_CREDENTIALS` |
| `403 permission denied` | Service account lacks Speech API role | Add "Cloud Speech Client" role in IAM |
| `400 invalid encoding` | Audio format mismatch | Google expects LINEAR16; provider handles conversion |

**Free tier:** $300 credit on signup (90 days).

---

#### Azure Speech

| Item | Value |
|------|-------|
| Provider ID | `azure` |
| Console | https://portal.azure.com/#view/Microsoft_Azure_ProjectOxford/CognitiveServicesHub/~/SpeechServices |
| Key format | 32-character hex string |
| Region | **Required** (27 supported regions) |
| Default model | `whisper` |
| Diarization | Yes (via `ConversationTranscriber`) |
| Translation | No |
| Vocabulary | No |
| SDK | `azure-cognitiveservices-speech>=1.35.0` |

**.env variables:**
```bash
ASR_PROVIDER=azure
AZURE_SPEECH_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
AZURE_SPEECH_REGION=eastus       # must match your resource's region
AZURE_ASR_MODEL=whisper          # or standard
```

**Supported regions:**
`westus`, `westus2`, `eastus`, `eastus2`, `centralus`, `northcentralus`, `southcentralus`, `westeurope`, `northeurope`, `uksouth`, `ukwest`, `francecentral`, `germanywestcentral`, `switzerlandnorth`, `australiaeast`, `australiasoutheast`, `southeastasia`, `eastasia`, `japaneast`, `japanwest`, `koreacentral`, `koreasouth`, `canadacentral`, `canadaeast`, `brazilsouth`, `southafricanorth`, `uaenorth`

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `whisper` | 99 | $0.017 | Default, Whisper via Azure |
| `standard` | 100+ | $0.017 | Azure's own model |

**Expected behavior:**
- `validate_connection()` constructs a `SpeechConfig` object (lightweight, no audio processing).
- Diarization uses `ConversationTranscriber` (the only Azure SDK class with speaker IDs). Speaker labels are `"Guest-1"`, `"Guest-2"`, etc., normalized to `SPEAKER_00`, `SPEAKER_01`.
- Non-diarization path uses `SpeechRecognizer` with continuous recognition.
- Timestamps are in 100-nanosecond ticks, converted to seconds internally.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401 PermissionDenied` | Invalid key or wrong region | Verify key+region match your Azure resource |
| `CancellationReason.Error` | Network issue or unsupported format | Check Azure Speech service health; verify audio format |
| Region validation error | Typo or unsupported region | Use one of the 27 regions listed above |

**Free tier:** $200 Azure credit on signup; Speech Services has a free tier of 5 hours/month.

---

#### Amazon Transcribe (AWS)

| Item | Value |
|------|-------|
| Provider ID | `aws` |
| Console | https://console.aws.amazon.com/transcribe |
| Authentication | IAM role (preferred) or access key + secret |
| Region | **Required** (23 supported regions) |
| Default model | `standard` |
| Diarization | Yes |
| Translation | No |
| Vocabulary | Yes (custom vocabulary) |
| SDK | `boto3>=1.26.0` |

**.env variables:**
```bash
ASR_PROVIDER=aws
AWS_REGION=us-east-1

# Option A: IAM role (leave blank -- uses instance profile / task role)
AWS_ACCESS_KEY_ID=
AWS_SECRET_ACCESS_KEY=

# Option B: Explicit credentials
AWS_ACCESS_KEY_ID=AKIAxxxxxxxxxxxxxxxx
AWS_SECRET_ACCESS_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

AWS_ASR_MODEL=standard           # or medical
AWS_TRANSCRIBE_BUCKET=my-transcribe-bucket  # REQUIRED, no default: a private bucket you own
```

**Supported regions:**
`us-east-1`, `us-east-2`, `us-west-1`, `us-west-2`, `ca-central-1`, `ca-west-1`, `eu-west-1`, `eu-west-2`, `eu-west-3`, `eu-central-1`, `eu-north-1`, `eu-south-1`, `ap-southeast-1`, `ap-southeast-2`, `ap-southeast-3`, `ap-northeast-1`, `ap-northeast-2`, `ap-northeast-3`, `ap-south-1`, `ap-east-1`, `sa-east-1`, `me-south-1`, `af-south-1`

**Models:**

| Model | Price/min | Notes |
|-------|-----------|-------|
| `standard` | $0.024 | Default, general purpose |
| `medical` | $0.075 | HIPAA-eligible, medical vocabulary |

**Expected behavior:**
- `validate_connection()` calls `list_transcription_jobs(MaxResults=1)` to verify credentials and region.
- Audio is uploaded to a temporary S3 bucket, transcribed, and cleaned up after completion (even on failure).
- Speaker labels use `"spk_0"`, `"spk_1"`, etc. (0-indexed), normalized to `SPEAKER_XX`.

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `AccessDeniedException` | IAM policy missing `transcribe:*` permissions | Attach `AmazonTranscribeFullAccess` policy |
| `NoSuchBucket` | S3 bucket doesn't exist or wrong region | Create bucket in the same region as `AWS_REGION` |
| `InvalidClientTokenId` | Bad access key | Verify credentials in IAM console |
| Region validation error | Unsupported region string | Use one of the 23 regions listed above |

**Free tier:** 60 minutes/month for the first 12 months.

---

#### Speechmatics

| Item | Value |
|------|-------|
| Provider ID | `speechmatics` |
| Console | https://portal.speechmatics.com |
| Key format | Bearer token |
| Default model | `standard` |
| Diarization | Yes (3 modes: speaker / channel / none) |
| Translation | No |
| Vocabulary | Yes |
| SDK | `speechmatics-python>=1.11.0` |

**.env variables:**
```bash
ASR_PROVIDER=speechmatics
SPEECHMATICS_API_KEY=xxxxxxxxxxxxxxxx
SPEECHMATICS_MODEL=standard
```

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `standard` | 55+ | $0.004 | Only model; all features included |

**Expected behavior:**
- `validate_connection()` calls `GET /v2/jobs?limit=1` with the Bearer token.
- Speaker labels use `"S1"`, `"S2"`, etc. (1-indexed), normalized to `SPEAKER_00`, `SPEAKER_01`.
- Batch API with polling (10s intervals, 2-hour hard cap).

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401 Unauthorized` | Invalid API key | Regenerate key in Speechmatics portal |
| `speechmatics-python not installed` | Missing SDK | Included in full image |
| Job timeout | Very long audio + slow processing | Increase timeout or split audio |

**Free tier:** Free trial available.

---

#### Gladia

| Item | Value |
|------|-------|
| Provider ID | `gladia` |
| Console | https://app.gladia.io |
| Key format | Passed via `x-gladia-key` header |
| Default model | `standard` |
| Diarization | Yes |
| Translation | No |
| Vocabulary | Yes |
| SDK | None (REST API via `requests`) |

**.env variables:**
```bash
ASR_PROVIDER=gladia
GLADIA_API_KEY=xxxxxxxxxxxxxxxx
GLADIA_MODEL=standard
```

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `standard` | 100+ | $0.010 | All features bundled |

**Expected behavior:**
- `validate_connection()` calls `GET /v2/live` with the API key header.
- Speaker labels use `"speaker_0"`, `"speaker_1"`, etc. (0-indexed), normalized to `SPEAKER_XX`.
- Uses Gladia REST API v2 directly (no dedicated Python SDK required).

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401` from `/v2/live` | Invalid API key | Regenerate key at app.gladia.io |
| `requests not installed` | Missing dependency | Should be pre-installed; check container |
| Polling timeout | Long audio, slow processing | Audio is processed asynchronously; wait for webhook/poll |

**Free tier:** Available.

---

#### pyannote.ai

| Item | Value |
|------|-------|
| Provider ID | `pyannote` |
| Console | https://dashboard.pyannote.ai |
| Key format | Bearer token |
| Default model | `parakeet` |
| Diarization | Yes (premium, bundled) |
| Translation | No |
| Vocabulary | No |
| Status | **Phase A** -- `validate_connection()` only; `transcribe()` raises `NotImplementedError` |

**.env variables:**
```bash
# Not yet in .env.example (Phase A stub)
PYANNOTE_API_KEY=xxxxxxxxxxxxxxxx
PYANNOTE_MODEL=parakeet          # or whisper-large-v3-turbo
```

**Models:**

| Model | Languages | Price/min | Notes |
|-------|-----------|-----------|-------|
| `parakeet` | 100 | $0.027 | NVIDIA Parakeet + premium diarization |
| `whisper-large-v3-turbo` | 100 | $0.027 | OpenAI Whisper + premium diarization |

**Expected behavior:**
- `validate_connection()` calls `GET /v1/info` with the Bearer token. Returns success on HTTP 200, auth error on 401.
- `transcribe()` currently raises `NotImplementedError` (Phase B pending).

**Common errors:**
| Error | Cause | Fix |
|-------|-------|-----|
| `401 Invalid API key` | Bad token | Regenerate at dashboard.pyannote.ai |
| `httpx not installed` | Missing dependency | Should be pre-installed; check container |
| `NotImplementedError` | Transcription not yet implemented | Expected in Phase A; use another provider for actual transcription |

**Free tier:** Contact pyannote.ai for pricing.

---

#### Running the Test Suite

##### Unit tests (no API keys needed)

The ASR provider code is testable via mocked SDK calls. Currently there are no dedicated ASR provider unit tests. To run the existing test suite:

```bash
source backend/venv/bin/activate

# All backend tests
pytest backend/tests/ -v

# Unit tests only
pytest backend/tests/unit/ -v

# Sharing tests (includes ASR config sharing)
pytest backend/tests/api/endpoints/test_sharing.py -v
```

##### Connection test via API (requires running dev environment)

```bash
# Start dev environment
./opentr.sh start dev

# Test a provider connection (replace with real key)
curl -X POST http://localhost:5174/api/asr-settings/test \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <your-jwt-token>" \
  -d '{"provider": "deepgram", "api_key": "dg_xxxx"}'

# Response:
# {"success": true, "message": "Deepgram connection successful", "response_time_ms": 342.1}
```

##### End-to-end transcription test

1. Configure a cloud provider in Settings → Transcription → Provider & Model
2. Click "Test Connection" to verify credentials
3. Set the config as active
4. Upload a short audio file
5. Verify the transcript appears with expected segments/speakers

##### Provider catalog API (no auth needed for catalog, auth needed for configs)

```bash
# List all providers and their models
curl http://localhost:5174/api/asr-settings/providers

# Check current ASR status for authenticated user
curl http://localhost:5174/api/asr-settings/status \
  -H "Authorization: Bearer <your-jwt-token>"
```

---

#### Test Audio Recommendations

For quick validation of cloud providers, use short clips (5-15 seconds) to minimize cost and turnaround time.

| Clip Type | Duration | Why |
|-----------|----------|-----|
| Single speaker, clear English | ~10s | Baseline -- every provider should handle this |
| Two speakers, conversation | ~15s | Tests diarization (skip for OpenAI) |
| Non-English speech | ~10s | Tests language detection / multilingual models |
| Noisy background | ~10s | Tests robustness |

**Recommended free sources:**
- [LibriSpeech test-clean](https://www.openslr.org/12/) -- single speaker, clean English
- [AMI Corpus samples](https://groups.inf.ed.ac.uk/ami/corpus/) -- multi-speaker meetings
- Record a short clip with your phone (fastest approach for a quick smoke test)

**File format notes:**
- All providers accept WAV and MP3.
- OpenAI has a **25 MB file limit** -- use short clips or compressed formats.
- Google expects LINEAR16 encoding internally; the provider handles conversion.
- AWS uploads audio to S3 as an intermediate step; ensure the bucket exists.

---

#### Quick Reference: Provider Capabilities

| Provider | Diarization | Translation | Vocabulary | Region Required | Auth Method |
|----------|:-----------:|:-----------:|:----------:|:---------------:|-------------|
| Local | Yes | Partial | Yes | No | None |
| Deepgram | Yes | No | Yes | No | API key |
| AssemblyAI | Yes | No | Yes | No | API key |
| OpenAI | No | `whisper-1` only | No | No | API key |
| Google | Yes | No | No | No | Service account JSON |
| Azure | Yes | No | No | Yes (27) | API key + region |
| AWS | Yes | No | Yes | Yes (23) | IAM role or access keys |
| Speechmatics | Yes | No | Yes | No | API key |
| Gladia | Yes | No | Yes | No | API key |
| pyannote.ai | Yes | No | No | No | API key |

| Provider | Speaker Label Format | Indexing | Normalization Example |
|----------|---------------------|----------|----------------------|
| Local | `SPEAKER_XX` (PyAnnote) | 0-indexed | `SPEAKER_00` (pass-through) |
| Deepgram | `"0"`, `"1"`, ... | 0-indexed | `"0"` -> `SPEAKER_00` |
| AssemblyAI | `"A"`, `"B"`, ... | 0-indexed | `"B"` -> `SPEAKER_01` |
| Google | `1`, `2`, ... (int tags) | 1-indexed | `2` -> `SPEAKER_01` |
| Azure | `"Guest-1"`, `"Guest-2"`, ... | 1-indexed | `"Guest-2"` -> `SPEAKER_01` |
| AWS | `"spk_0"`, `"spk_1"`, ... | 0-indexed | `"spk_1"` -> `SPEAKER_01` |
| Speechmatics | `"S1"`, `"S2"`, ... | 1-indexed | `"S1"` -> `SPEAKER_00` |
| Gladia | `"speaker_0"`, `"speaker_1"`, ... | 0-indexed | `"speaker_0"` -> `SPEAKER_00` |


## Developers

### Response cache: lifetimes and manual invalidation

From `docs/CACHE_INVALIDATION.md`.

#### Overview

OpenTranscribe uses a two-tier caching system:
1. **Backend Redis Cache** - Server-side API response caching
2. **Frontend In-Memory Cache** - Client-side response caching (60s TTL for status)

#### Cache Invalidation Flow

```text
Database Change
    ↓
Backend Service (normal code path)
    ↓
Redis Cache Invalidation
    ↓
WebSocket Notification → cache_invalidate
    ↓
Frontend Receives Notification
    ↓
Frontend Clears In-Memory Cache
    ↓
Next API Call Gets Fresh Data
```

#### When Cache Doesn't Invalidate

**Problem:** Direct database changes (SQL, Python scripts) bypass the service layer.

**Symptoms:**
- UI shows old data after database update
- Browser refresh doesn't help (frontend cache still has stale data)
- API returns correct data, but frontend shows cached version

**Solution:** Manually trigger cache invalidation after direct DB changes.

---

#### Manual Cache Invalidation Methods

##### Method 1: Backend Python (After DB Scripts)

```python
# Add this after any direct database modification
from app.services.redis_cache_service import redis_cache

# Invalidate specific scope
redis_cache.invalidate_user_files(user_id)  # Files + status
redis_cache.invalidate_tags(user_id)         # Tags
redis_cache.invalidate_speakers(user_id)     # Speakers

# Or nuclear option
redis_cache.invalidate_all_for_user(user_id)

# Then send WebSocket notification to frontend
import asyncio
from app.api.websockets import send_notification

async def notify():
    await send_notification(
        user_id=user_id,
        notification_type='cache_invalidate',
        data={'scope': 'all'}
    )

asyncio.run(notify())
```

##### Method 2: Browser Console (User-Facing)

```javascript
// Open DevTools (F12), paste in Console:

// See current cache stats
window.__cacheStats && window.__cacheStats();

// Force cache clear and refresh
window.dispatchEvent(new CustomEvent('cache-invalidated', { detail: { scope: 'all' } }));

// Wait 2-3 seconds, then hard refresh
location.reload(true);
```

##### Method 3: API Endpoint (Admin)

Create an admin-only cache invalidation endpoint:

```python
@router.post("/admin/cache/invalidate")
async def invalidate_cache(
    user_id: Optional[int] = None,
    scope: str = "all",
    current_user: User = Depends(get_current_super_admin)
):
    """Manually trigger cache invalidation (admin only)."""
    from app.services.redis_cache_service import redis_cache

    if user_id:
        if scope == "all":
            redis_cache.invalidate_all_for_user(user_id)
        elif scope == "files":
            redis_cache.invalidate_user_files(user_id)
        # ... other scopes

        # Notify frontend
        await send_notification(
            user_id=user_id,
            notification_type='cache_invalidate',
            data={'scope': scope}
        )

        return {"status": "ok", "message": f"Invalidated {scope} cache for user {user_id}"}

    return {"status": "ok", "message": "Cache invalidated"}
```

---

#### Cache TTLs

**Backend Redis:**
- Tags: 5 minutes
- Speakers: 5 minutes
- Metadata: 5 minutes
- Files: 2 minutes
- Status: 1 minute

**Frontend In-Memory:**
- Tags: 5 minutes
- Speakers: 5 minutes
- Metadata: 5 minutes
- Files: 2 minutes
- Status: **60 seconds** (shortest - updates frequently)

**Note:** Status cache is intentionally short because file status changes frequently during processing.

---

#### Automatic Invalidation (Normal Code Path)

These service methods automatically invalidate cache:

**File Operations:**
- `create_media_file()` → invalidates files, status
- `update_media_file_status()` → invalidates files, status
- `delete_media_file()` → invalidates files, status, tags, speakers

**Tag Operations:**
- `add_tag()` → invalidates tags
- `remove_tag()` → invalidates tags

**Speaker Operations:**
- `update_speaker()` → invalidates speakers
- `merge_speakers()` → invalidates speakers

**Always use service layer methods** instead of direct database updates to ensure cache invalidation happens automatically.

---

#### Debugging Cache Issues

##### Check Redis Cache

```bash
# See all cache keys
docker exec opentranscribe-redis redis-cli -a "PASSWORD" KEYS "cache:*"

# Clear all cache (nuclear option)
docker exec opentranscribe-redis redis-cli -a "PASSWORD" DEL $(docker exec opentranscribe-redis redis-cli -a "PASSWORD" KEYS "cache:*")
```

##### Check Frontend Cache

```javascript
// Browser console
window.__cacheStats && window.__cacheStats();
// Output: Cache: 5 entries, 23 hits, 12 misses (65.7%)
```

##### Force Fresh API Call

```javascript
// Browser console - bypass cache completely
fetch('/api/my-files/status', {
  headers: {
    'Authorization': `Bearer ${localStorage.getItem('token')}`,
    'Cache-Control': 'no-cache'
  }
}).then(r => r.json()).then(console.log);
```

---

#### Common Scenarios

##### Scenario 1: Bulk Status Update Script

```python
# Bad - cache not invalidated
for file in files:
    file.status = FileStatus.ERROR
db.commit()

# Good - cache invalidated
from app.utils.task_utils import update_media_file_status
for file in files:
    update_media_file_status(db, file.id, FileStatus.ERROR)
```

##### Scenario 2: Manual Database Fix

```python
# After direct SQL changes
from app.services.redis_cache_service import redis_cache
redis_cache.invalidate_all_for_user(1)  # User 1

# Send WebSocket notification
import asyncio
from app.api.websockets import send_notification

asyncio.run(send_notification(
    user_id=1,
    notification_type='cache_invalidate',
    data={'scope': 'all'}
))
```

##### Scenario 3: Frontend Shows Stale Data

**User reports:** "I deleted a file but it still shows in the list"

**Quick fix:**
1. Open DevTools (F12)
2. Run: `window.dispatchEvent(new CustomEvent('cache-invalidated', { detail: { scope: 'all' } }));`
3. Wait 2 seconds
4. Hard refresh (Ctrl+Shift+R)

**Permanent fix:** Find why the delete operation didn't invalidate cache (check service layer).

---

#### Best Practices

1. ✅ **Use service layer methods** - They handle cache invalidation automatically
2. ✅ **After direct DB changes** - Always manually invalidate cache
3. ✅ **Test cache behavior** - Verify invalidation works for new features
4. ❌ **Don't rely on TTL alone** - Actively invalidate when data changes
5. ❌ **Don't clear entire Redis** - Use scoped invalidation (user_id specific)

### Docs site DNS records

From `docs/CUSTOM_DOMAIN_SETUP.md`.

After setup, your DNS should look like this:

```text
Domain: opentranscribe.io (Squarespace)
├── @ (root)          → Squarespace (A records)
├── www               → Squarespace (CNAME)
└── docs              → GitHub Pages (CNAME to davidamacey.github.io)
```

**Main site:** https://opentranscribe.io → Squarespace
**Documentation:** https://docs.opentranscribe.io → GitHub Pages

### Pipeline timing: per-stage marker tables, queries and recipes

From `docs/PIPELINE_TIMING.md`. The stage tables name functions of the Python pipeline; check each
against `backend/app/models/pipeline_timing.py` and the engine before placing it.

#### Marker reference

Markers are grouped by stage. Each entry lists the timestamp key in the Redis hash and the corresponding column in `file_pipeline_timing` (Redis key + `_ms`).

##### Stage 0 — Client-side (frontend instrumentation, optional)

| Marker | Description |
|---|---|
| `client_hash_start` / `client_hash_end` | SHA-256 hash compute in the browser. |
| `client_put_start` / `client_put_end` | Browser → MinIO or browser → API PUT. |

##### Stage 1-5 — API ingress

The exact set of markers depends on which upload flow the client used.
Every row-level marker is a no-op on the reprocess flow.

**Legacy direct POST** (`backend/app/api/endpoints/files/upload.py::process_file_upload`)
— the client streams bytes to the API, which then PUTs them to MinIO.

| Marker | When |
|---|---|
| `http_request_received` | Just after the handler enters. |
| `http_validation_end` | After streaming magic-byte validation on the first chunk. |
| `http_read_complete` | After the remainder of the body has been buffered. |
| `imohash_start` / `imohash_end` | Around the backend imohash computation (3×128 KiB ranged sample). |
| `minio_put_start` / `minio_put_end` | Around the tuned `upload_file_tuned` call (64 MiB multipart parts). |
| `db_commit_start` / `db_commit_end` | Around the single `db.commit()` that now bundles INSERT + UPDATE. |
| `http_response_end` | Just before `return db_file`. The thumbnail generation has been deferred to a background task so this marker fires right after the commit. |

**Presigned direct-to-MinIO** (`backend/app/api/endpoints/files/prepare_upload.py`
and `complete_upload.py`) — the browser PUTs bytes directly to MinIO, the
API only sees the prepare/complete round-trips.

| Marker | When |
|---|---|
| `http_request_received` | Top of `complete_upload` when the browser reports the PUT is done. |
| `prepare_upload_end` | End of `prepare_upload` — captures the presign+create-row handoff. |
| `imohash_start` / `imohash_end` | Around the `compute_from_minio` call (three ranged reads against MinIO, no full download). |
| `db_commit_start` / `db_commit_end` | Around the status-flip commit. |
| `http_response_end` | Just before the pipeline is dispatched. |
| Client-side (optional) | `client_hash_start/end`, `client_put_start/end` supplied by the frontend Web Worker + direct PUT. |

**URL ingest** (`backend/app/tasks/youtube_processing.py::process_youtube_url_task`)
— yt-dlp downloads on the CPU download worker, uploads into MinIO, then
dispatches the same transcription pipeline.

| Marker | When |
|---|---|
| `http_request_received` | Top of the task — captures the submission-to-processing handoff. |
| `url_download_start` / `url_download_end` | Around the yt-dlp download in `process_media_url_sync`. |
| `imohash_start` / `imohash_end` | Around the post-download `compute_from_stream` call against the local temp file. |
| `minio_put_start` / `minio_put_end` | Around the tuned `upload_file_tuned` call (64 MiB multipart parts). |
| `thumbnail_start` / `thumbnail_end` | Around `_get_thumbnail_with_fallback`. Source-supplied thumbnail (YouTube, Vimeo, …) resolves inline as a single CDN GET; the FFmpeg frame-extraction fallback is deferred to `generate_thumbnail_task`. |
| `db_commit_start` / `db_commit_end` | Around the metadata commit. |
| `http_response_end` | Just before `dispatch_transcription_pipeline`. |

All three flows set the `http_flow` context field to `"legacy"`, `"presigned"`, or `"url"` so you can partition the data in SQL without parsing markers.

##### Stage 6-10 — CPU preprocess

| Marker | Where |
|---|---|
| `dispatch_timestamp` | `dispatch_transcription_pipeline` right after `apply_async`. |
| `preprocess_task_prerun` | Top of the preprocess task body — captures queue pickup time. |
| `media_download_start` / `media_download_end` | Around `download_file_to_path` when FFmpeg falls back from the presigned URL. |
| `ffmpeg_start` / `ffmpeg_end` | Around `extract_audio_from_video` / `prepare_audio_for_transcription`. |
| `metadata_start` / `metadata_end` | Around `_extract_metadata_best_effort`. |
| `temp_upload_start` / `temp_upload_end` | Around `upload_temp_audio`. Disappears once the Phase 2 shared-memory handoff lands. |
| `preprocess_end` | End of the preprocess task body (original marker, preserved). |

##### Stage 11-12 — GPU (or CPU-lightweight) transcription

| Marker | Notes |
|---|---|
| `gpu_received` | Top of `transcribe_gpu_task` / `transcribe_cpu_task` (original marker). |
| `gpu_task_prerun` | Same position — the two should be within a few ms. |
| `gpu_audio_load_start` / `gpu_audio_load_end` | Around `download_temp_audio`. |
| `gpu_end` | End of the GPU task (original marker). |

The `VRAMProfiler` writes a separate `gpu:profile:{task_id}` blob with per-GPU-phase sub-timings (`model_load_transcriber`, `transcription`, `diarization`, `speaker_assignment`) and VRAM deltas. Read it alongside the benchmark hash for a full GPU breakdown.

##### Stage 13-15 — Postprocess + completion

| Marker | Where |
|---|---|
| `postprocess_received` | Top of `finalize_transcription` (original marker). |
| `postprocess_task_prerun` | Same position as above for consistency. |
| `postprocess_end` | In the `finally:` block at the bottom. Fires on both success and error paths. |
| `completion_notified` | Inside `send_completion_notification`, just before the WebSocket event fires. This is the **user-perceived "done"** moment. |

##### Stage 17-22 — Async enrichment (fire-and-forget)

These run after `completion_notified` and are what determine "fully indexed" completeness.

| Marker | Where |
|---|---|
| `search_index_start` / `search_index_end` | Around the inline `index_transcript` call in `enrich_and_dispatch`. |
| `search_index_chunks_start` / `search_index_chunks_end` | Around the chunk-level `TranscriptIndexingService` call in `index_transcript_search_task`. |
| `speaker_upsert_start` / `speaker_upsert_end` | Around `extract_speaker_embeddings_task`. Cloud-ASR path only. |
| `waveform_start` / `waveform_end` | In `generate_waveform_task` (runs in parallel with the pipeline). |
| `clustering_start` / `clustering_end` | Around `cluster_speakers_for_file` (not yet wired — reserved). |
| `summary_start` / `summary_end` | Around `generate_summary_task` (not yet wired — reserved, user-triggered). |


#### Reading the data

##### Live / ad-hoc

```bash
# Dump the current Redis hash for a specific task
redis-cli -h localhost -p 6379 HGETALL benchmark:<task_id>

# Dump the GPU VRAM profile blob
redis-cli -h localhost -p 6379 GET gpu:profile:<task_id>
```

##### Via the admin API

```bash
# Full timing for one task (merges Redis + Postgres views)
curl -H "Authorization: Bearer <admin token>" \
     http://localhost:5174/api/admin/timing/<task_id>

# Recent completed tasks (compact summary)
curl -H "Authorization: Bearer <admin token>" \
     "http://localhost:5174/api/admin/timing-summary/recent?limit=50"
```

##### Via SQL (Postgres)

```sql
-- p50/p95 user-perceived wall-clock over the last 24 hours
SELECT
    percentile_cont(0.5)  WITHIN GROUP (ORDER BY user_perceived_duration_ms) / 1000.0 AS p50_s,
    percentile_cont(0.95) WITHIN GROUP (ORDER BY user_perceived_duration_ms) / 1000.0 AS p95_s,
    count(*) AS n
FROM file_pipeline_timing
WHERE created_at > now() - interval '24 hours'
  AND user_perceived_duration_ms IS NOT NULL;

-- Preprocess vs GPU vs postprocess breakdown
SELECT
    count(*) AS n,
    avg((preprocess_end_ms       - dispatch_timestamp_ms) / 1000.0) AS preprocess_s,
    avg((gpu_received_ms         - preprocess_end_ms)     / 1000.0) AS queue_cpu_to_gpu_s,
    avg((gpu_end_ms              - gpu_received_ms)       / 1000.0) AS gpu_s,
    avg((postprocess_received_ms - gpu_end_ms)            / 1000.0) AS queue_gpu_to_post_s,
    avg((postprocess_end_ms      - postprocess_received_ms) / 1000.0) AS postprocess_s
FROM file_pipeline_timing
WHERE completion_notified_ms IS NOT NULL
  AND created_at > now() - interval '7 days';

-- Find tasks where the HTTP ingress took > 10 s
SELECT task_id, file_id,
       (http_response_end_ms - http_request_received_ms) / 1000.0 AS http_total_s,
       (minio_put_end_ms     - minio_put_start_ms)       / 1000.0 AS minio_s,
       (thumbnail_end_ms     - thumbnail_start_ms)       / 1000.0 AS thumb_s,
       file_size_bytes
FROM file_pipeline_timing
WHERE (http_response_end_ms - http_request_received_ms) > 10000
ORDER BY http_total_s DESC
LIMIT 20;

-- Cold-start filter (drop outliers from distribution analysis)
SELECT avg(user_perceived_duration_ms / 1000.0) AS avg_s, count(*) AS n
FROM file_pipeline_timing
WHERE gpu_worker_cold = 'false'
  AND created_at > now() - interval '24 hours';
```

#### Benchmarking recipes

##### Audit a single reprocess (the legacy baseline)

```bash
python scripts/benchmark_e2e.py --file-uuid <uuid> --detailed
```

Produces the same CSV + report as before, plus the extended stage columns.

##### Audit a fresh upload (full ingress → indexed path)

```bash
python scripts/benchmark_e2e.py \
    --mode upload --fixture-file /path/to/sample.mp4 \
    --iterations 3 --detailed
```

Each iteration creates a new MediaFile. After the run you can inspect the `file_pipeline_timing` rows by their `file_uuid` (written to the CSV).

##### Contention test under load

```bash
python scripts/benchmark_concurrent_uploads.py \
    --fixture-file /path/to/sample.mp4 --n 8
```

Launches 8 uploads in parallel, waits for all to finish, then reads the DB for p50/p95 of every stage. The plan's CPU-queue head-of-line-blocking hypothesis is visible in the `queue_cpu_to_gpu` and `queue_gpu_to_post` rows.

##### Regression guard

Record a baseline run with the pre-change code, then after each PR rerun the same fixture and diff the two reports. Changes should move the targeted stage and leave every other stage within 10%.

#### Interpretation notes

- **`user_perceived_duration_ms` is the headline number.** It's what the browser user experiences.
- **`fully_indexed_duration_ms` is the secondary number.** Search and AI enrichment may lag `completion_notified` by 1-5 s. Under heavy load the gap can be much larger.
- **Cold starts are fine to report separately.** The first task after a worker restart carries a 3-10 s model-load penalty. Filter with `cpu_worker_cold = 'false' AND gpu_worker_cold = 'false'` for steady-state numbers.
- **Clock skew is not a concern.** All Docker containers share the host kernel clock, so cross-process timestamps are directly subtractable.
- **Reprocess mode is missing the HTTP stages.** `http_request_received` and its siblings are null for reprocess runs — the headline number falls back to `completion_notified - dispatch_timestamp`.
- **`temp_upload_*` and `gpu_audio_load_*` are transient.** They disappear once the Phase 2 shared-memory handoff lands; plan queries that don't rely on those two being present indefinitely.

#### Debugging

- If no Redis hash exists, check that `ENABLE_BENCHMARK_TIMING=true` is set in `.env` *and* that the container you're testing has been restarted since the change.
- If a row is missing from `file_pipeline_timing` but the Redis hash exists, check the backend logs for `Failed to persist pipeline timing row`. The usual culprit is a mismatched `file_id` (task ran before the file record was created — never happens in practice, but worth eliminating).
- If markers are present in Redis but not in the CSV, double-check you're running the latest `scripts/benchmark_e2e.py` — `calculate_stages` was extended alongside the new markers.

#### Phase 2 landings (reference)

All Phase 2 PRs are now merged. Behaviour changes to be aware of:

- **Presigned upload flow** (PR #2): `minio_put_*` and the `http_read_*` ingress markers drop out of the API-side hash for the presigned path. `client_hash_*`, `client_put_*`, and `prepare_upload_end` take their place. `http_flow` flips from `legacy` to `presigned`.
- **URL ingest flow** (PR #9): adds `url_download_*`, and reuses `imohash_*`, `minio_put_*`, `thumbnail_*`, `db_commit_*`. `http_flow` is `url`. `thumbnail_*` wraps the source-thumbnail-or-defer helper — a cheap inline path or an async dispatch, not a long inline FFmpeg run.
- **Shared-memory handoff** (PR #4): `temp_upload_*` and `gpu_audio_load_*` become sub-millisecond on same-host deployments (atomic rename + hard-link into the scratch volume). They stay larger in multi-host deployments where the MinIO fallback path is taken.
- **Parallelization / deferral** (PR #5): `thumbnail_*` on the legacy flow is now dispatched asynchronously to `generate_thumbnail_task` — the HTTP handler returns before FFmpeg runs. `search_index_chunks_*` is the primary chunk-indexing marker; `search_index_*` wraps the full-doc index which also runs on the embedding worker now.
- **Resilience** (PR #8): `pipeline_error_end` fires when `on_pipeline_error` runs; `retry_count` and `per_retry_timings` accumulate per Celery retry so analysis can separate first-try wall-clock from retry-inflated wall-clock.
- **Parallel preprocess + diarizer overlap** (PR #9): `ffmpeg_start/end` and `metadata_start/end` now overlap on videos (the two subprocesses run on a `ThreadPoolExecutor`). The diarizer model load absorbs into the transcription window when diarization is enabled — this is NOT a separately-marked stage; it shows up as reduced wall-clock between `model_load_transcriber` and the next profiler snapshot.

This document stays authoritative — future changes should update the tables above rather than appending version-specific notes.

## Operations

### FIPS 140-2 validated deployment: host, images, overlay, checks

From `docs/FIPS_COMPLIANCE.md`. It names `docker-compose.fips.yml` and `scripts/verify-fips.sh`,
which the reader is told to create; neither is in the repository.

#### Full FIPS 140-2 Validated Deployment

For environments requiring FIPS 140-2 validated cryptographic modules (FedRAMP High, DoD IL4+), additional configuration is needed at the host and container levels.

##### Architecture Overview

```text
┌─────────────────────────────────────────────────────────────┐
│                     FIPS Boundary                           │
│  ┌───────────────────────────────────────────────────────┐  │
│  │                   Host System                         │  │
│  │  - RHEL/Rocky Linux with FIPS mode enabled           │  │
│  │  - FIPS-validated kernel crypto modules              │  │
│  │  - System crypto policy set to FIPS                  │  │
│  │                                                       │  │
│  │  ┌─────────────────────────────────────────────────┐  │  │
│  │  │              Container Runtime                  │  │  │
│  │  │  - Inherits FIPS mode from host                │  │  │
│  │  │  - UBI 9 base image (FIPS-enabled)             │  │  │
│  │  │  - OpenSSL 3.x with FIPS provider              │  │  │
│  │  │                                                 │  │  │
│  │  │  ┌───────────────────────────────────────────┐  │  │  │
│  │  │  │         OpenTranscribe App               │  │  │  │
│  │  │  │  - FIPS_MODE=true                        │  │  │  │
│  │  │  │  - Python using system OpenSSL           │  │  │  │
│  │  │  │  - PBKDF2-SHA256 password hashing        │  │  │  │
│  │  │  └───────────────────────────────────────────┘  │  │  │
│  │  └─────────────────────────────────────────────────┘  │  │
│  └───────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────┘
```

---

#### Step 1: Configure Host System

##### Prerequisites

- RHEL 8/9, Rocky Linux 8/9, or CentOS Stream 8/9
- Root or sudo access
- System reboot capability

##### Enable FIPS Mode on Host

```bash
# Install FIPS packages
sudo dnf install -y \
    dracut-fips \
    openssl \
    crypto-policies \
    crypto-policies-scripts

# Enable FIPS mode (requires reboot)
sudo fips-mode-setup --enable

# Reboot the system
sudo reboot
```

##### Verify FIPS Mode After Reboot

```bash
# Check FIPS status
fips-mode-setup --check
# Expected output: "FIPS mode is enabled."

# Verify kernel parameter
cat /proc/sys/crypto/fips_enabled
# Expected output: 1

# Check crypto policy
update-crypto-policies --show
# Expected output: FIPS
```

##### Set System-Wide Crypto Policy

```bash
# Set FIPS crypto policy (restricts to FIPS-approved algorithms)
sudo update-crypto-policies --set FIPS

# Verify
update-crypto-policies --show
```

---

#### Step 2: Update Container Base Images

##### Option A: Red Hat Universal Base Image (Recommended)

Update `backend/Dockerfile.prod`:

```dockerfile
# Use Red Hat UBI 9 with Python 3.11
FROM registry.access.redhat.com/ubi9/python-311:latest

# Set environment for FIPS
ENV OPENSSL_FIPS=1

# Rest of your Dockerfile...
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# ... rest of configuration
```

##### Option B: Debian/Ubuntu with OpenSSL 3.x FIPS Provider

If you must use Debian-based images:

```dockerfile
FROM python:3.11-slim-bookworm

# Install OpenSSL 3.x (has FIPS provider)
RUN apt-get update && apt-get install -y \
    openssl \
    libssl3 \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Configure OpenSSL FIPS provider
RUN mkdir -p /etc/ssl && \
    cat > /etc/ssl/openssl.cnf << 'EOF'
openssl_conf = openssl_init

[openssl_init]
providers = provider_sect
alg_section = algorithm_sect

[provider_sect]
fips = fips_sect
base = base_sect

[fips_sect]
activate = 1

[base_sect]
activate = 1

[algorithm_sect]
default_properties = fips=yes
EOF

# Set environment
ENV OPENSSL_FIPS=1
ENV OPENSSL_CONF=/etc/ssl/openssl.cnf

# Rest of your Dockerfile...
```

##### Frontend Nginx Container

Update `frontend/Dockerfile.prod`:

```dockerfile
# Use UBI 9 with nginx
FROM registry.access.redhat.com/ubi9/nginx-122:latest

# Or for Debian with OpenSSL 3.x
FROM nginx:1.25-bookworm

# Nginx will use system OpenSSL for TLS
```

---

#### Step 3: Create Docker Compose FIPS Overlay

Create `docker-compose.fips.yml`:

```yaml
# FIPS 140-2 Compliance Overlay
# Usage: docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.fips.yml up -d

version: '3.8'

services:
  backend:
    environment:
      # Enable application FIPS mode
      - FIPS_MODE=true
      - OPENSSL_FIPS=1
      - PBKDF2_ITERATIONS=210000
    volumes:
      # Mount host FIPS status (read-only verification)
      - /proc/sys/crypto/fips_enabled:/host/fips_enabled:ro
    security_opt:
      # May be needed for some FIPS crypto operations
      - seccomp:unconfined
    healthcheck:
      test: ["CMD", "python", "-c", "import hashlib; hashlib.sha256(b'test')"]
      interval: 30s
      timeout: 10s
      retries: 3

  celery-worker:
    environment:
      - FIPS_MODE=true
      - OPENSSL_FIPS=1
      - PBKDF2_ITERATIONS=210000
    volumes:
      - /proc/sys/crypto/fips_enabled:/host/fips_enabled:ro
    security_opt:
      - seccomp:unconfined

  celery-worker-gpu:
    environment:
      - FIPS_MODE=true
      - OPENSSL_FIPS=1
      - PBKDF2_ITERATIONS=210000
    volumes:
      - /proc/sys/crypto/fips_enabled:/host/fips_enabled:ro
    security_opt:
      - seccomp:unconfined

  frontend:
    # Nginx inherits FIPS from host for TLS operations
    volumes:
      - /proc/sys/crypto/fips_enabled:/host/fips_enabled:ro

  postgres:
    # PostgreSQL should use FIPS-approved TLS
    environment:
      - PGSSLMODE=verify-full
    command: >
      postgres
      -c ssl=on
      -c ssl_min_protocol_version=TLSv1.2
      -c ssl_ciphers=ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384

  redis:
    # Redis TLS configuration
    command: >
      redis-server
      --tls-port 6379
      --port 0
      --tls-cert-file /tls/redis.crt
      --tls-key-file /tls/redis.key
      --tls-ca-cert-file /tls/ca.crt
      --tls-protocols "TLSv1.2 TLSv1.3"
```

---

#### Step 4: Update Application Configuration

##### Environment Variables

Add to `.env` for FIPS 140-2 deployment:

```bash
# ============================================================================
# FIPS 140-2 COMPLIANCE SETTINGS
# ============================================================================

# Enable FIPS-approved algorithms in application
FIPS_MODE=true

# PBKDF2 iterations (OWASP 2023 recommendation for FIPS 140-2)
PBKDF2_ITERATIONS=210000

# For FIPS 140-3, use PBKDF2_ITERATIONS_V3=600000 and FIPS_VERSION=140-3
# See docs/FIPS_140_3_COMPLIANCE.md

# Force TLS 1.2+ for all connections
MINIO_SECURE=true
OPENSEARCH_VERIFY_CERTS=true
REDIS_SSL=true
DATABASE_SSL_MODE=verify-full

# Disable non-FIPS algorithms
# (Application enforces this when FIPS_MODE=true)
```

##### Python Dependencies

Ensure `requirements.txt` uses compatible versions:

```text
# Cryptography must be 41.0.0+ for OpenSSL 3.x FIPS provider support
cryptography>=41.0.0

# passlib uses hashlib which inherits FIPS from system OpenSSL
passlib[bcrypt]>=1.7.4

# PyJWT/python-jose for JWT tokens
python-jose[cryptography]>=3.3.0
```

---

#### Step 5: Verification

##### Create Verification Script

Create `scripts/verify-fips.sh`:

```bash
#!/bin/bash
# FIPS 140-2 Compliance Verification Script

set -e

echo "========================================"
echo "FIPS 140-2 Compliance Verification"
echo "========================================"
echo ""

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

pass() { echo -e "${GREEN}[PASS]${NC} $1"; }
fail() { echo -e "${RED}[FAIL]${NC} $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }

echo "=== Host System Checks ==="

# Check host FIPS mode
if [ -f /proc/sys/crypto/fips_enabled ]; then
    FIPS_HOST=$(cat /proc/sys/crypto/fips_enabled)
    if [ "$FIPS_HOST" = "1" ]; then
        pass "Host FIPS mode: ENABLED"
    else
        fail "Host FIPS mode: DISABLED"
    fi
else
    warn "Cannot determine host FIPS status (not Linux or no access)"
fi

# Check crypto policy
if command -v update-crypto-policies &> /dev/null; then
    CRYPTO_POLICY=$(update-crypto-policies --show 2>/dev/null || echo "unknown")
    if [ "$CRYPTO_POLICY" = "FIPS" ]; then
        pass "Crypto policy: FIPS"
    else
        warn "Crypto policy: $CRYPTO_POLICY (should be FIPS)"
    fi
fi

echo ""
echo "=== Container Checks ==="

# Check backend container
echo "Checking backend container..."
docker compose exec -T backend python3 << 'PYTHON_SCRIPT'
import sys
import ssl
import hashlib
import os

print(f"  Python version: {sys.version.split()[0]}")
print(f"  OpenSSL version: {ssl.OPENSSL_VERSION}")

# Check FIPS environment
fips_env = os.environ.get('FIPS_MODE', 'false')
print(f"  FIPS_MODE env: {fips_env}")

# Check if FIPS algorithms work
errors = []
for algo in ['sha256', 'sha384', 'sha512']:
    try:
        h = hashlib.new(algo)
        h.update(b'test')
        h.hexdigest()
    except Exception as e:
        errors.append(f"{algo}: {e}")

if errors:
    print(f"  FIPS algorithms: FAILED")
    for e in errors:
        print(f"    - {e}")
    sys.exit(1)
else:
    print(f"  FIPS algorithms: OK (sha256, sha384, sha512)")

# Check if MD5 is blocked (strict FIPS indicator)
try:
    hashlib.md5(b'test', usedforsecurity=True)
    print(f"  MD5 (security): Available (FIPS not strictly enforced)")
except (ValueError, TypeError):
    print(f"  MD5 (security): Blocked (FIPS strictly enforced)")

# Check application config
try:
    from app.core.config import settings
    print(f"  App FIPS_MODE: {settings.FIPS_MODE}")
    print(f"  PBKDF2 iterations: {settings.PBKDF2_ITERATIONS}")
except Exception as e:
    print(f"  App config: Could not load ({e})")

sys.exit(0)
PYTHON_SCRIPT

if [ $? -eq 0 ]; then
    pass "Backend container FIPS checks"
else
    fail "Backend container FIPS checks"
fi

echo ""
echo "=== TLS Configuration Checks ==="

# Check TLS versions
check_tls() {
    local service=$1
    local host=$2
    local port=$3

    if command -v openssl &> /dev/null; then
        # Try TLS 1.2
        if echo | openssl s_client -connect ${host}:${port} -tls1_2 2>/dev/null | grep -q "Cipher is"; then
            pass "$service: TLS 1.2 supported"
        fi

        # Check for TLS 1.0/1.1 (should be disabled)
        if echo | openssl s_client -connect ${host}:${port} -tls1 2>/dev/null | grep -q "Cipher is"; then
            warn "$service: TLS 1.0 still enabled (should be disabled for FIPS)"
        fi
    fi
}

# Add TLS checks for your services as needed
# check_tls "nginx" "localhost" "443"

echo ""
echo "=== Summary ==="
echo "Review any FAIL or WARN items above."
echo "For full FIPS 140-2 validation, ensure:"
echo "  1. Host OS has FIPS mode enabled"
echo "  2. Crypto policy is set to FIPS"
echo "  3. Container base images are FIPS-enabled"
echo "  4. Application FIPS_MODE=true"
echo "  5. All TLS connections use TLS 1.2+"
echo ""
```

Make executable:
```bash
chmod +x scripts/verify-fips.sh
```

---

#### Step 6: Deployment Commands

##### Deploy with FIPS Overlay

```bash
# Development with FIPS
docker compose -f docker-compose.yml -f docker-compose.fips.yml up -d

# Production with FIPS
docker compose \
    -f docker-compose.yml \
    -f docker-compose.prod.yml \
    -f docker-compose.fips.yml \
    up -d

# Verify FIPS compliance
./scripts/verify-fips.sh
```

---

#### FIPS-Approved Algorithms Reference

##### Symmetric Encryption
| Algorithm | Key Size | Status |
|-----------|----------|--------|
| AES | 128, 192, 256 bits | Approved |
| 3DES | 168 bits | Deprecated (avoid) |

##### Hash Functions
| Algorithm | Output Size | Status |
|-----------|-------------|--------|
| SHA-1 | 160 bits | Deprecated (signatures only) |
| SHA-224/256/384/512 | Various | Approved |
| SHA-3 | Various | Approved |
| MD5 | 128 bits | **NOT APPROVED** |

##### Key Derivation
| Algorithm | Status |
|-----------|--------|
| PBKDF2 (SHA-256) | Approved |
| HKDF | Approved |
| bcrypt | **NOT APPROVED** (use PBKDF2) |
| scrypt | **NOT APPROVED** |
| Argon2 | **NOT APPROVED** |

##### Digital Signatures
| Algorithm | Status |
|-----------|--------|
| RSA (2048+ bits) | Approved |
| ECDSA (P-256, P-384, P-521) | Approved |
| EdDSA | Not yet approved |

##### TLS
| Version | Status |
|---------|--------|
| TLS 1.3 | Approved |
| TLS 1.2 | Approved |
| TLS 1.1 | **NOT APPROVED** |
| TLS 1.0 | **NOT APPROVED** |

---

#### Troubleshooting

##### "FIPS mode not enabled" in container

```bash
# Verify host FIPS mode
cat /proc/sys/crypto/fips_enabled

# If 0, enable on host first
sudo fips-mode-setup --enable
sudo reboot
```

##### "Algorithm not available" errors

```bash
# Check if using FIPS-approved algorithm
# Replace MD5/SHA1 with SHA-256+
# Replace bcrypt with PBKDF2
```

##### Performance degradation

PBKDF2 with 210,000 iterations is slower than bcrypt. This is expected and necessary for FIPS compliance. Consider:
- Caching authentication tokens (already implemented)
- Using session cookies for repeat requests
- Async password verification

##### Container image compatibility

```bash
# Test image FIPS support
docker run --rm registry.access.redhat.com/ubi9/python-311:latest \
    python3 -c "import hashlib; print(hashlib.algorithms_available)"
```

---

#### Compliance Checklist

- [ ] Host OS FIPS mode enabled (`fips-mode-setup --enable`)
- [ ] Crypto policy set to FIPS (`update-crypto-policies --set FIPS`)
- [ ] Container base images are FIPS-enabled (UBI 9 or similar)
- [ ] `FIPS_MODE=true` in application `.env`
- [ ] `PBKDF2_ITERATIONS=210000` or higher
- [ ] TLS 1.2+ enforced for all connections
- [ ] MD5 and SHA-1 not used for security purposes
- [ ] bcrypt passwords migrated to PBKDF2-SHA256
- [ ] Verification script passes all checks
- [ ] Documentation updated in System Security Plan (SSP)

---

#### References

- [NIST FIPS 140-2](https://csrc.nist.gov/publications/detail/fips/140/2/final)
- [NIST SP 800-132 (PBKDF)](https://csrc.nist.gov/publications/detail/sp/800-132/final)
- [Red Hat FIPS Documentation](https://access.redhat.com/documentation/en-us/red_hat_enterprise_linux/9/html/security_hardening/using-the-system-wide-cryptographic-policies_security-hardening)
- [OpenSSL 3.0 FIPS Provider](https://www.openssl.org/docs/man3.0/man7/fips_module.html)
- [FedRAMP Cryptographic Requirements](https://www.fedramp.gov/assets/resources/documents/FedRAMP_Security_Controls_Baseline.xlsx)
