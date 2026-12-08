# Datasets and licences: audit for the Rust engine paper

Written 2026-12-08 (UTC) by lane PAPER2, on the owner's rule of 2026-12-08: **the paper uses only
datasets we can legally use for this research and for its publication**, and OpenTranscribe is
published by a company, so every verdict below assumes a commercial entity runs the study and
publishes the results.

Method: for every dataset that `opentranscribe_engine.tex`, `preregistration.md`, `RUNBOOK.md`,
`docs/design/v080_research_benchmark_plan.md`, `benchmark/` or `docs/benchmark-corpus/` uses or
mentions, the licence was read on the **official** page of the dataset's publisher (links and access
dates in "Sources" at the end); the local snapshots in `/mnt/nas/datasets/speech/tools/provenance/`
(saved 2026-09-28) were compared with the live pages. The legal repo's `research/` folder holds no
dataset licence notes (its one file is about an unrelated product), so nothing there was reused.

This is an engineering reading of published terms, not legal advice. A verdict of USE WITH
CONDITIONS means the conditions are listed and the paper meets them; anything the owner wants
confirmed by counsel is listed under "Open questions for the owner".

## Verdicts

| Dataset | Role in the study | Licence (official source) | Research use | Redistribute audio | Redistribute derived annotations | Publish results | Use by a company | Verdict |
|---|---|---|---|---|---|---|---|---|
| AMI Meeting Corpus (Edinburgh release): test split, 16 meetings | H2 accuracy family; T3/T8 timing files; live and load legs (W3, W4) | CC BY 4.0, [AMI licence page][ami-lic] | yes | yes, with attribution (we do not) | yes, with attribution and a change notice (we do not; only scores) | yes | yes: CC BY 4.0 has no non-commercial term | **USE WITH CONDITIONS** (attribution, change notice, no endorsement) |
| ICSI Meeting Corpus (Edinburgh release): s8, 8 meetings | H2 accuracy family; T3/T8 timing files | CC BY 4.0, [ICSI licence page][icsi-lic] | yes | yes, with attribution (we do not) | yes, with attribution and a change notice (we do not) | yes | yes | **USE WITH CONDITIONS** (as AMI) |
| ICSI via LDC (LDC2004S02) | none | [LDC User Agreement for Non-Members][ldc-icsi] (fee) | under the agreement | no | no | under the agreement | under the agreement | not used; never mix with the Edinburgh copy |
| AMI via OpenSLR (SLR16) | none | older non-commercial licence (per `/mnt/nas/datasets/speech/README.md`) | non-commercial only | — | — | — | **no** | **DO NOT USE** |
| "Karpathy" recording (YouTube `kwSVtQ7dziU`, No Priors podcast, 66.5 min, 2 speakers), hand-labelled by the maintainer | was: acceptance row, word-timing anchor, one T8 timing file | no licence granted to us. The video page shows no Creative Commons licence; [YouTube Terms of Service][yt-tos] forbid downloading except as the Service expressly authorises or with YouTube's written permission, automated access other than search engines, and use other than "personal, non-commercial use" | no grant (the download through `yt-dlp` was outside the Terms) | **no** | **no** (the transcript is the rights holder's expression; the committed speaker-turn RTTM is discussed below) | not cleared | **no** | **DO NOT USE** (excluded appendix; replacement below) |
| Earnings-21 (Rev, 44 calls, ~39 h) | was: optional leg A-E (O-5), never run, audio never fetched | transcripts and alignment text CC BY-SA 4.0, [earnings21/LICENSE.md][e21-lic]; **the audio has no stated licence** ([repository][rev-repo] states none; the LICENSE covers "the transcripts and associated text files" only) | transcripts yes; audio not cleared | no | transcripts yes, share-alike | transcripts only | transcripts yes; audio not cleared | **DO NOT USE** for audio legs (excluded appendix) |
| Earnings-22 (Rev, 125 calls, ~119 h) | none (on the NAS beside Earnings-21) | as Earnings-21, [earnings22/LICENSE.md][e22-lic] | as Earnings-21 | no | share-alike | transcripts only | audio not cleared | **DO NOT USE** for audio legs |
| Duration ladder and seed videos (`docs/benchmark-corpus/parity_ladder.json`, `corpus.json`) | none in the paper (plan section 3: "Not used in the paper") | third-party media, no licence recorded | — | no | no | no | no | **DO NOT USE** (already excluded; stays so) |
| NOTSOFAR-1 recorded meetings (Microsoft), except Dev-set-2 | proposed optional replacement for Earnings-21's "second domain" role | CC BY 4.0, [NOTSOFAR1-Challenge "Data License"][nsf]; Dev-set-2 is "approved for use exclusively as part of the NOTSOFAR-1 Challenge, but not beyond it" | yes | yes, with attribution | yes, with attribution | yes | yes | **USE WITH CONDITIONS** if adopted (attribution, cite Vinnikov et al. 2024, never Dev-set-2). Not adopted by this lane: needs a pre-T-1 amendment and a manifest |
| Hacker Public Radio interview episode (to be chosen) | proposed replacement for the Karpathy role | CC BY 4.0 by default for shows since 2021, CC BY-SA 4.0 before, "unless otherwise stated", [HPR about page][hpr] | yes | yes, with attribution (share-alike for BY-SA shows) | yes | yes | yes | **USE WITH CONDITIONS** once a specific episode is chosen and its own page confirms the licence; not adopted yet |

Not datasets, listed because the paper names them: the BUT `AMI-diarization-setup` repository is
a **method** source (its "only_words" construction is re-implemented in `scripts/parity/diar_metrics.py`;
no file of it is read); DIHARD II is cited only for the definition of JER, no DIHARD data is used;
the Whisper text normaliser's spelling map is vendored code (MIT, `scripts/parity/data/whisper_normalizer/`).
Model weights are outside this audit.

## AMI Meeting Corpus

- Official page ([license.shtml][ami-lic], accessed 2026-12-08): "The AMI corpus and its annotations
  are released under the Creative Commons Attribution 4.0 license agreement (also called CC BY 4.0).
  Use of this data implies agreement with the terms below." The live page matches the 2026-09-28
  snapshot.
- The page source still carries the 2006 "Non-Commercial Non-Software Licence for the AMI Meeting
  Corpus" (Creative Commons BY-NC-SA 2.0 style), **inside an HTML comment**. It is not displayed and is
  not the operative licence; the displayed CC BY 4.0 statement is. Mirrors that still ship the old
  licence (OpenSLR SLR16) are not used.
- CC BY 4.0 permits copying, adaptation and publication for any purpose, commercial included
  (section 2(a)(1)). Conditions when sharing the material or an adaptation (section 3(a)): name the
  creator, keep any copyright notice, licence notice and disclaimer supplied with the material, give a
  link to it, say whether it was modified, and state the licence. No endorsement may be implied
  (section 2(a)(6)). Privacy and publicity rights of participants are not licensed (section 2(b)(1)).
- What we share: no audio and no transcript text. The paper publishes aggregate scores and
  per-recording scores. Per CC BY these are not the licensed material, but the paper still gives the
  attribution line below and says what was changed (references reformatted from NXT, diarization
  reference turns rebuilt from word times).
- Consent: AMI participants signed a consent form; a blank copy and the ethics part of the
  collection contract are on the official [ethics and consent page][ami-ethics].

## ICSI Meeting Corpus

- Official page ([icsi/license.shtml][icsi-lic], accessed 2026-12-08): "The ICSI corpus and its
  annotations are released under the Creative Commons Attribution 4.0 license agreement (also called
  CC BY 4.0)." Same conditions as AMI.
- The same audio is sold by LDC as LDC2004S02 under the LDC User Agreement. The study uses only the
  Edinburgh CC BY 4.0 release (`/mnt/nas/datasets/speech/icsi/`), and the paper names that release.
- Consent: Janin et al. (2003), section 4.2 "Participant Approval": every participant signed an
  approval form, could review transcripts and audio through a web interface, and material was removed
  on request.

## The Karpathy recording: excluded

- Source: `https://www.youtube.com/watch?v=kwSVtQ7dziU` ("Skill Issue: Andrej Karpathy on Code
  Agents, AutoResearch, and the Loopy Era of AI", No Priors), downloaded 2026-05-29 with `yt-dlp`
  (`benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/provenance.md`).
- The video page shows no Creative Commons licence, so the standard YouTube licence applies.
  [YouTube's Terms of Service][yt-tos] (accessed 2026-12-08), "Permissions and Restrictions": users may
  not "access, reproduce, download, distribute, transmit, broadcast, display, sell, license, alter,
  modify or otherwise use any part of the Service or any Content except: (a) as expressly authorized
  by the Service; or (b) with prior written permission from YouTube"; may not "access the Service using any automated means (such as robots, botnets or
  scrapers)" except search engines; and may not "use the Service to view or listen to Content other
  than for personal, non-commercial use". The Terms give no research permission.
- So a company has no licence to the copy we hold, and "publish metrics only" (the old rule in plan
  section 3 and the runbook) does not cure that: the copy itself was made outside the Terms. Whether a
  copyright exception (US fair use, an EU or UK text-and-data-mining exception) would cover the
  measurement is a question for counsel, and the owner's rule is to use only what we can clearly use.
- **Verdict: DO NOT USE.** It leaves the evaluation sets, the timing set T8 and the paper. It may
  return only with written permission from the rights holder (No Priors / its producer), recorded
  here with the date; it would then come back through a pre-registration amendment, before T-1.
- Its roles and what fills them:
  1. *Acceptance row* (never pooled, never in a hypothesis): dropped. H2 never used it.
  2. *Word-timing anchor* (hand-labelled word times): the word-timing figure uses AMI test word times
     (NXT, forced-aligned, not hand-timed to 10 ms; stated as a limitation). Plan section 9 already
     shows timing "on Karpathy and AMI"; it becomes AMI only.
  3. *Two-speaker long-form file in T8*: replaced by a recording with a clean licence before W7 (see
     "Replacement" below); until then T8 is not runnable as committed.
- **Replacement (proposed, not adopted).** A two-speaker, about one-hour, English interview episode
  from Hacker Public Radio whose own episode page states CC BY 4.0 (the default for shows since 2021,
  [HPR about page][hpr]), downloaded from hackerpublicradio.org (not YouTube), hand-labelled with the
  workflow of `benchmark/diarization-boundary/README.md`. It fills the acceptance row and the T8 slot
  with the same role. Choosing the episode and labelling it is maintainer work; adding it is a
  pre-T-1 amendment with a manifest and sha256s like the other sets.
- **Repository exposure found while auditing (outside the paper, for the owner):**
  `benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/reference.rttm` is committed: 382
  speaker turns of the recording with the two speakers' real names, no words. It is a derived
  annotation of a recording we hold no licence to, and names two private individuals. Recommendation:
  move it out of git into the main checkout's git-ignored copy and keep only its sha256 (as
  `parity_refs_karpathy.sha256` already does for the word references). Not done by this lane: it is
  outside the paper and changes a committed fixture other tests read.

## Earnings-21 and Earnings-22: excluded

- Official licence ([earnings21/LICENSE.md][e21-lic], accessed 2026-12-08): "The transcripts and
  associated text files that are used for alignment in this directory are licensed under a Creative
  Commons Attribution-ShareAlike 4.0 International license." The repository front page ([repository][rev-repo])
  says only "Various speech datasets made available to the public" and states no licence for the
  media. Earnings-22 carries the same file.
- The audio is of company earnings calls; neither file grants a licence to it. The transcripts alone
  cannot be scored against our systems without the audio.
- **Verdict: DO NOT USE** for any audio leg. Owner decision O-5 (fetch the audio) should not be
  approved on the current terms. It can return only if Rev or the call owners grant terms in writing.
- Its role (an optional second domain, plan section 3) is optional and not in the pre-registration.
  If a second domain is wanted, NOTSOFAR-1 (CC BY 4.0, far-field office meetings, 4 to 8 speakers) is
  the clean candidate, minus Dev-set-2. Adding it is a pre-T-1 amendment.

## Attribution text the paper carries

In the paper's data-availability statement and under every table or figure built on AMI or ICSI:

> Audio and transcripts from the AMI Meeting Corpus (Carletta et al., 2005) and the ICSI Meeting
> Corpus (Janin et al., 2003), University of Edinburgh, licensed under CC BY 4.0
> (https://creativecommons.org/licenses/by/4.0/). Changes: reference transcripts and RTTMs were
> reformatted from the NXT annotations, and diarization reference turns were rebuilt from reference
> word times. No endorsement by the corpus creators is implied.

The licence pages supply no separate copyright notice; if a downloaded annotation file carries one,
it is kept with any copy (we make none).

## What changed in the study because of this audit

| Where | Change | State |
|---|---|---|
| `preregistration.md` | amendment A-1 drops Karpathy from the evaluation sets, B-fp16's sets and the acceptance row | done (this branch) |
| `RUNBOOK.md` section 3 and 7 | dataset table and licence paragraph point here; leg commands pass sets without `parity_karpathy` | done (this branch) |
| `opentranscribe_engine.tex` | data statement, licence, ethics; Karpathy only in the excluded-data paragraph | done (this branch) |
| `scripts/paper_bench/systems.py` | `ACCURACY_SETS` and the `A-Bfp16` default still list `parity_karpathy` | **open**: code lane, before T-1 (runbook passes `--set` explicitly until then) |
| `docs/benchmark-corpus/paper_timing_t8.json` | still holds `karpathy_full`; its `licence` field says "metrics only" | **open**: replace with the licensed two-speaker file (or drop to 7 files by amendment) before W7 |
| `docs/benchmark-corpus/speaker_bank_sets.json`, `wn_oracle_windows.json` | list Karpathy | not used by any paper leg (RQ10 is not measured; U runs `--sets ami-test16`); dev tooling, out of scope |
| plan section 3 | Karpathy and Earnings-21 rows | superseded by this file; the plan is a historical design doc and is not rewritten |

## Excluded data (appendix)

| Dataset | Why excluded | What would bring it back |
|---|---|---|
| Karpathy recording | no licence; YouTube Terms forbid the download and non-personal use | written permission from the rights holder, then a pre-T-1 amendment |
| Earnings-21 / Earnings-22 audio | no licence stated for the audio | written terms from Rev or the call owners |
| AMI via OpenSLR | non-commercial licence | none needed: the Edinburgh release is used |
| ICSI via LDC | fee-based user agreement | none needed: the Edinburgh release is used |
| Duration ladder, seed videos | third-party media, no licence, no references | not planned |

## Open questions for the owner

1. Confirm the Karpathy exclusion, or seek written permission from No Priors.
2. Choose (or delegate) the replacement two-speaker recording and its labelling.
3. Decide whether the committed Karpathy `reference.rttm` leaves git (recommended above).
4. Whether counsel should review this table before publication (recommended for a company
   publication; the AMI/ICSI terms are plain CC BY 4.0, the exclusions are conservative).

## Sources (all accessed 2026-12-08 UTC unless noted)

- AMI licence: https://groups.inf.ed.ac.uk/ami/corpus/license.shtml (snapshot 2026-09-28 in
  `/mnt/nas/datasets/speech/tools/provenance/ami_license.shtml.html`)
- AMI ethics and consent: https://groups.inf.ed.ac.uk/ami/corpus/ethicsandconsent.shtml
- ICSI licence: https://groups.inf.ed.ac.uk/ami/icsi/license.shtml (snapshot
  `icsi_license.shtml.html`)
- Download pages: https://groups.inf.ed.ac.uk/ami/download/ and https://groups.inf.ed.ac.uk/ami/icsi/download/
  (snapshots 2026-09-28)
- LDC catalogue, ICSI: https://catalog.ldc.upenn.edu/LDC2004S02
- CC BY 4.0 legal code: https://creativecommons.org/licenses/by/4.0/legalcode
- YouTube Terms of Service: https://www.youtube.com/static?template=terms
- Video page: https://www.youtube.com/watch?v=kwSVtQ7dziU (no licence field shown)
- Rev speech-datasets repository: https://github.com/revdotcom/speech-datasets
- Earnings-21 licence: https://github.com/revdotcom/speech-datasets/blob/main/earnings21/LICENSE.md (the NAS copy at
  commit `c05ab6fd` has the same text)
- Earnings-22 licence: https://github.com/revdotcom/speech-datasets/blob/main/earnings22/LICENSE.md (NAS copy)
- NOTSOFAR-1: https://github.com/microsoft/NOTSOFAR1-Challenge ("Data License"; citation Vinnikov et al.,
  Interspeech 2024, doi:10.21437/Interspeech.2024-1788)
- Hacker Public Radio: https://hackerpublicradio.org/about.html
- Janin et al. 2003, doi:10.1109/ICASSP.2003.1198793 (consent, section 4.2); LDC overview
  https://catalog.ldc.upenn.edu/docs/LDC2004S02/overview.txt

[ami-lic]: https://groups.inf.ed.ac.uk/ami/corpus/license.shtml
[ami-ethics]: https://groups.inf.ed.ac.uk/ami/corpus/ethicsandconsent.shtml
[icsi-lic]: https://groups.inf.ed.ac.uk/ami/icsi/license.shtml
[ldc-icsi]: https://catalog.ldc.upenn.edu/LDC2004S02
[yt-tos]: https://www.youtube.com/static?template=terms
[rev-repo]: https://github.com/revdotcom/speech-datasets
[e21-lic]: https://github.com/revdotcom/speech-datasets/blob/main/earnings21/LICENSE.md
[e22-lic]: https://github.com/revdotcom/speech-datasets/blob/main/earnings22/LICENSE.md
[nsf]: https://github.com/microsoft/NOTSOFAR1-Challenge
[hpr]: https://hackerpublicradio.org/about.html
