---
title: Release Themes
sidebar_label: Release Themes
description: What each OpenTranscribe release is for, and how we know when it is done.
---

**For what is in each release right now, see the [Roadmap](/roadmap).** That page is generated
from the issue tracker, so its issue lists and progress counts are always current.

This page is the part the generated roadmap has no field for: what each release is **for**, and
**how we know it is done**. It deliberately contains no issue lists, no counts and no dates, so
there is nothing on it that can go stale when an issue moves.

Every release has one **theme**, a **goal** in a sentence, and **exit criteria** you can check by
looking at the product and saying yes or no. A release that cannot state its exit criteria is not
a release. It is a pile of issues with a version number on it.

---

## How the version numbers work

OpenTranscribe is pre-1.0 and follows [Semantic Versioning](https://semver.org/). Until 1.0 the
minor number is the unit of release, and each one carries a single theme.

| | Meaning |
|---|---|
| `0.x.0` | A themed release. One goal, stated below. |
| `0.x.y` | A patch on a shipped `0.x.0`. Defects and security fixes only, no new capability. |
| `1.0.0` | The commitment point: a stable API surface, a formal compliance posture, and enough platform breadth to run outside a Linux and CUDA box. |

Three rules keep the numbers honest.

**A release gets one theme, not a date's worth of work.** When a milestone picks up a second
unrelated theme it splits into a new number instead of growing. Version numbers are cheap and
coherence is not, which is why the ladder runs past `0.9.0`. To be clear, `0.10.0` sorts *after*
`0.9.0`. That is correct SemVer, not a typo.

**Themes that land together ship together.** When several themed milestones finish on the same branch,
they are released as one version. Their milestones stay as the record of each theme and are marked
as shipped with that version. The December release is the current example, described below.

**The cadence is fixed. The scope floats.** Releases ship on a regular cadence. A release goes out
with whatever is finished on its date; unfinished work rolls to the next one, instead of the date
floating until the scope is done.

Every issue on the board carries a **Size** (XS to XL), and summed against one maintainer's month
the backlog is far larger than any single release, so each milestone is split in two on the
project board:

- **Ready**: the slice that fits the month, chosen by priority then size. This is the commitment.
- **Backlog**: in the milestone, but expected to roll. Not a promise.

A release is "on time" when its **Ready** slice ships, not when the milestone empties. If you want
more in a release, something else has to come out of the Ready slice.

**Dates come from dependencies, not from ambition.** A release is never dated before one it
depends on. Where a date looks aggressive, argue with the scope rather than the date.

## Between the themed releases: patch releases

A themed `0.x.0` is weeks apart. Dependency updates, security fixes and one-line corrections do
not keep that schedule, and holding them until the next minor is how they rot and pile up into
bundles that are far harder to review and to revert than small frequent ones.

So `0.x.y` patch releases run **between** the minors, on their own rhythm.

**What goes in a patch**

- Dependency bumps, especially security ones. Small and frequent beats large and quarterly: a
  big bundle is not reviewable, and when it breaks something you cannot tell which line did it.
- Security fixes that should not wait for a theme.
- Defect fixes with no schema change and no new capability.
- Documentation and packaging corrections.

**What does not**

- New capability. That belongs to a theme, or the version numbers stop meaning anything.
- Alembic migrations. A patch must be safe to skip and safe to roll back; a migration is neither.
- Anything that changes an interface a user or integration depends on.

**The rule that keeps it honest:** a patch release must be **revertible by pulling the previous
image**. If reverting needs a migration, a data fix, or a config change, it was never a patch and
should not have been numbered as one.

Cutting one uses the same `scripts/release/release.sh` pipeline as a minor. Nothing is hand-run.

## Requirements every release carries

These are not one release's work. They apply to all of them, and a release is not done until they
hold.

- **Translation.** Any user-facing copy added or changed ships in all **12** locales, with `ar`
  checked in RTL. `npm run check:i18n` enforces key *parity* only: a key present in all 12 files
  with English text passes and ships untranslated. It runs in CI and inside the `frontend-check`
  pre-commit hook, but a commit that touches only locale JSON files does not trigger that hook,
  so run it locally before pushing.
- **Light and dark parity.** Every UI change is looked at in both themes, in a browser. A
  type-check is not a look.
- **The tests could fail.** New tests are watched failing before the fix. `audit-tests.py` and its
  frontend sibling stay at zero unallowlisted findings.
- **Docs move with the code.** A feature that ships without its docs page is not done.

## Themes by release

- [Shipped: v0.5.0 to v0.7.0](./roadmap-shipped.md)
- [v0.8.0 and v0.9.0](./roadmap-next.md)
- [v0.10.0 to v1.0.0](./roadmap-later.md)

---

## How to change this page

Do not add issue numbers, counts or dates here. Those live in the tracker and are rendered by
[/roadmap](/roadmap), which is generated.

1. Change the **issue's milestone** on GitHub, and its `Target` on the
   [Roadmap project board](https://github.com/orgs/attevon-llc/projects/1).
2. Run `python3 scripts/build/generate-roadmap.py` to refresh the committed snapshot. The published site
   regenerates `/roadmap` itself on every docs deploy (`deploy-docs.yml`), and `release.sh bump`
   refreshes the snapshot the docs image ships.
3. Update the theme, goal or exit criteria **here** only if the *meaning* of the release changed.
4. If a milestone has picked up a second theme, **split it into a new number** rather than
   widening its goal statement. New numbers are free.

A release whose exit criteria you cannot write is a release that is not scoped yet.
