---
title: "Build the public demo seed bundle"
description: "Build the public demo seed bundle"
---

Part of [Public demo](./public-demo.md).

## Building the seed bundle

The demo never transcribes anything itself. Recordings are processed once, on a machine with a
GPU, and packed into a seed bundle:

```text
manifest.json
media/<item>.mp3
transcripts/<item>.json
conversations/<id>.json      (optional, see below)
```

Each item in `manifest.json` records its source, licence, licence page and attribution. Only
these licences are accepted: CC0-1.0, CC-BY-4.0, CC-BY-SA-4.0, the Public Domain Mark, and works
of the US federal government. Every item must declare that it contains no private individual;
any personal details used to show redaction must be invented and marked `synthetic_pii`.
`deploy/demo/seed-catalog.json` lists the candidate sources. Check a bundle before copying it to the
host:

```bash
./opentr.sh shell backend
python -m app.scripts.demo_seed validate --bundle /path/to/bundle
```

The transcripts come from a real stack. Write the manifest (media paths, hashes, licences), copy
the media into the bundle's `media/`, then upload each recording to a throwaway `--fresh` stack
so it is transcribed and diarized. Name each upload with the item's `title` or media filename;
`export` finds the newest completed file with that title or filename and writes
`transcripts/<item>.json` (segments in time order, plus the speakers' display names):

```bash
./opentr.sh shell backend
python -m app.scripts.demo_seed export --bundle /path/to/bundle --manifest /path/to/manifest.json
```

It copies the manifest into the bundle and lists every item with no finished file instead of
writing a partial bundle.

### What goes in the bundle

`deploy/demo/seed-catalog.json` lists the candidate sources by collection. Each item in a bundle names
its `collection`, one of: News, Government meetings & public talks, Business & finance, Training & education,
Science & briefings, Privacy demo. The seeder creates each collection for the demo user and files
the item in it; `demo_seed validate` refuses an item whose collection is missing or unknown.

| Collection | Sources | Licence |
|---|---|---|
| News | Voice of America English reports (VOA Learning English) | US-GOV-PD |
| Government meetings & public talks | NASA public meetings, USGS public lectures | US-GOV-PD |
| Business & finance | Federal Reserve FOMC introductory statements, SEC open-meeting openings, BLS explainers | US-GOV-PD |
| Training & education | NASA education, FEMA preparedness, BLS career tools, NOAA National Ocean Service | US-GOV-PD |
| Science & briefings | NASA, NOAA / National Weather Service | US-GOV-PD |
| Privacy demo | The scripted clip with invented personal details | CC0-1.0 |

The catalogue records, for every source, its licence, licence page, attribution, why it is
allowed, and exclusion rules (for example, public-comment segments by private citizens are always
cut, and third-party material a page marks as such is excluded). Items must also be politically
and socially neutral: no elections or partisan politics, health or drug controversy, crashes or
casualties, conflict, crime or immigration. FCC and OSHA are excluded because their licence pages
could not be read, and LibriVox is excluded because volunteer readers are private individuals.
Re-read every licence page and set `license_checked_on` when you build the bundle. A project
maintainer approves the final item list.

### Pre-generated chat conversations

The demo cannot answer new questions, so the bundle carries finished conversations. They must
be real model output produced by the application's own chat pipeline over the seeded
recordings; the mock LLM is refused. Generate them once, when you build the bundle, on a
throwaway stack:

1. Seed the bundle's recordings into a `--fresh` stack with `DEMO_MODE=false` and configure a
   real model for the demo user (for example a vLLM server).
2. Write the questions in `deploy/demo/conversation-prompts.json` (conversation id, title, the bundle
   item ids it covers, the questions).
3. Run the generator, which asks each question over the chat API and writes the answers, with
   their citations, into the bundle:

   ```bash
   DEMO_USER_PASSWORD=... python3 scripts/ops/demo/generate_demo_conversations.py \
       --bundle /path/to/bundle --base-url http://localhost:<frontend port> \
       --email demo@example.com
   ```

   The generator finds each recording by the key the seeder records (the `demo__<item id>.transcript`
   filename), then by the media filename it was uploaded under, then by manifest title, so it
   works on a stack seeded with `demo_seed import` and on one where you uploaded the media.
   A prompt naming an item that is not in the bundle is skipped with a message (`--strict` fails
   instead). A remote model's hourly chat limit (HTTP 429) is waited out using the server's
   `Retry-After`, and an answer with no citations stops the run, because it means retrieval failed.

4. Read every answer. Do not edit model text: delete the conversation and regenerate.
5. `python -m app.scripts.demo_seed validate --bundle /path/to/bundle` checks the structure
   (alternating question and answer, provider and model recorded, citations inside the
   conversation's recordings).

The seeder stores each conversation as a finished chat owned by the demo user, with citations
pointing at the seeded recordings, so the visitor can open and read them; sending a message is
refused like every other write.
