---
title: Privacy and data rights, user guide
description: How a person sees and controls their own data - consent, exports, requests, speaker profile consent and deletion
---

![/settings > Privacy & data rights > My data: Consent summary, export, request, erasure](/img/screenshots/settings/privacy-my-data.png)

Settings, System, **Privacy & data rights**, tab **My data**. This is for everyone with an
account.

:::note
Template material, not legal advice; counsel to review. What your administrator has switched on
decides which parts you see. The hosted EU offer (EU region, EU representative, transfer
mechanisms) is out of scope of the open-source core.
:::

![/settings > Privacy & data rights > My data: Consent summary, export, request, erasure](/img/screenshots/settings/privacy-my-data.png)

## My consent

A summary of the voice identification consents on your recordings and speaker profiles: how many
are granted, declined, withdrawn or not yet decided, with the profiles listed and their state.
Voice identification can also be switched off for your account in your privacy settings; that
stops new voiceprints without deleting the old ones.

![/settings > Privacy & data rights > My data: Consent summary and a ready export](/img/screenshots/settings/privacy-my-exports.png)

## My exports

You can ask for a copy of your data (when your administrator allows it).

1. Choose **Export my data**. The export is built in the background; its status moves from
   pending to running to ready.
2. When it is **ready**, choose **Download**. The link works for a few minutes; ask for a new one
   if it lapses. The archive itself stays available until the date shown, then it is deleted.
3. The archive is JSON: your recordings' metadata, transcripts, summaries, speaker labels, profile
   metadata and your consent records. It does not contain raw voiceprint vectors; it says how many
   you have, which model made them and when.

If an export is already being built you get that one instead of a second.

## My requests

Use **New request** to ask your administrator about your data: access, export, erasure,
rectification, restriction or objection, with a message of up to 2000 characters.

- **Access** and **export** start an export for you at once when that is allowed.
- **Erasure** starts the account erasure only if your administrator has allowed self-service
  erasure and you confirm with your password or code. Otherwise your administrator handles it.
  An erasure is irreversible.
- Every request shows its status, its deadline and, when closed, how it was answered.
- **Cancel** withdraws a request that is still open.

![Speakers > Profiles > Voice identification consent: Record consent form](/img/screenshots/speakers/privacy-speaker-profile-consent.png)

## Speaker profiles

A speaker profile is a named person recognised across recordings, using a voiceprint. From the
speakers page, for a profile you own (or administer):

- **Consent.** When your administrator requires it, a profile is matched only after a consent is
  recorded. Choosing **Grant** shows the consent text (with its version), asks how the consent was
  given (the person themselves, a signed release held on file, or recorded by an administrator),
  and an optional evidence reference such as a document number.
- **Withdraw.** Choose **Withdraw consent** and type `WITHDRAW` to confirm. The voiceprints of the
  profile are deleted and the page follows the deletion to the end with counts. The name, picture
  and the names already on recordings stay; they are not biometric data. Withdrawing is as easy
  as granting.
- **Restrict.** A restricted profile is kept but is not matched against new recordings and is not
  updated. Release the restriction to use it again.
- **Export profile.** Queues an export of just this profile.
- **Delete.** Removes the profile and every voiceprint made for it, in the database, the search
  index and the picture in storage. You get a **deletion report**: the counts removed per store, what
  is left (it should be nothing) and whether the check passed. Deleting a recording never deletes
  a named profile; delete the profile itself.

Recording-level consent works the same way from the recording: declining voice identification for
a recording deletes its voiceprints.

## Deleting my account

Use the account erasure card in "My data" (when your administrator allows it); how it works is in [Erase my account](../user-guide/erase-my-account.md) and [GDPR erasure and receipts](../operations/gdpr-erasure.md).
