---
title: "Managing your files"
description: "Managing your files"
---

![/file-status: Files with tasks waiting on the engine and done](/img/screenshots/info/file-status-dashboard.png)

Part of [user-guide/uploading-files](./uploading-files.md).

## File Management

### Editing File Metadata

After upload, you can update a file's metadata from the detail page:

1. Click on a file to open the detail view
2. Click the **title** at the top to edit it inline
3. Press **Enter** (or click the save icon) to save, or **Escape** to cancel

The **title** is the display name shown in the gallery and search results (it also updates the search index).

### File Status Tracking

Each file has a status indicating its current state:

| Status | Description |
|--------|-------------|
| `pending` | File uploaded, waiting to be queued |
| `queued` | In the processing queue |
| `downloading` | URL-sourced file is being downloaded |
| `processing` | Transcription or speaker detection in progress |
| `completed` | Processing finished successfully |
| `error` | Processing failed (check the error message for details) |
| `cancelling` | Cancellation requested, waiting for worker |
| `cancelled` | Processing was cancelled by the user |
| `orphaned` | Processing appears stuck with no active worker |

Each file card in the gallery shows its status inline. For a summary of everything that is
processing, open **Settings → System → File status** (counts, the files that need attention and
the last 24 hours of uploads); **Open full screen** there opens the full **My Files Status** page
(`/file-status`) with the task list, filters and per-file details. There is no File Status button in
the main navigation.

![/file-status > File Details: Processing stages and one block per task](/img/screenshots/info/file-status-task-details.png)

You can view detailed status information -- including active task ID, last error message, and retry count -- via the **status detail** panel on the file page. **My Files Status** → **Details** also shows how the file was processed; see [What happened to a particular file](./uploading-files.md#what-happened-to-a-particular-file).

A file whose processing could not work with your settings (for example a choice this deployment
cannot run) goes straight to `error` with a plain explanation of which setting to change. Fix
the setting under **Settings → Transcription** or **Settings → Speaker Identification**, then
retry.

### Bulk Operations

Click **Select Files** in the gallery toolbar, tick files (or **Select all**), then use the selection toolbar. It groups actions into a **Process** menu, an **Organize** menu and a **Delete** button:

![Gallery > Select Files: Two files ticked with the Process, Organize and Delete actions enabled](/img/screenshots/gallery/gallery-bulk-actions.png)

| Menu | Action | Description |
|------|--------|-------------|
| **Process** | **Reprocess** | Re-run processing; opens the stage picker so you can choose which stages to re-run |
| **Process** | **AI chat with N** | Start a chat scoped to the selected completed recordings (see [Chatting with Your Transcripts](./chatting-with-transcripts.md)) |
| **Process** | **Summarize** | Generate AI summaries for the selected files |
| **Process** | **Redact** | Run content-redaction detection on the selected completed files |
| **Process** | **Retry Failed** | Retry files that failed processing |
| **Process** | **Speaker ID** | Run AI speaker identification on the selected completed files |
| **Process** | **Cancel Processing** | Cancel active transcription tasks |
| **Organize** | **Add to Collection** | Add the files to a collection |
| **Organize** | **Add or Edit Tags** | Apply a tag to all selected files (see [Tags](./tags.md)) |
| **Organize** | **Export SRT / Export WebVTT / Export Text** | Bulk export transcripts as a ZIP |
| (button) | **Delete N selected** | Move the files to the [Trash](./trash.md), where they can be restored until their time ends; only a file's owner or an organization admin can delete a file |

Administrators also see **Quarantine** in the Organize menu (see the [Admin Panel](./admin-panel.md)). All bulk operations report per-file success/failure results.

### Recovering Stuck or Failed Files

If a file is stuck in `processing` status or has failed:

1. **Check the status detail** -- Open the file, or open **Settings > System > File status** and click **Details**, and read the error message and recommendations
2. **Retry** -- Click **Retry** on a file listed under **Files That Need Attention** in **My Files Status**, or select failed files in the gallery and choose **Retry Failed** from the **Process** menu
3. **Cancel and retry** -- For stuck processing files, select them and choose **Cancel Processing** from the **Process** menu, then **Retry Failed**
4. **Recover** -- Click **Request Recovery for All** in **My Files Status** to attempt automatic recovery of stuck files
5. **Delete** -- Deleting a file that is still processing cancels its processing and moves it to the [Trash](./trash.md); restored, it comes back as cancelled and can be reprocessed

The system automatically detects stuck files (processing longer than the threshold, default 2 hours) and provides recovery recommendations.

:::info[Admin Tools]
Administrators have access to additional file management capabilities:
- **Stuck files report** -- View all files stuck in processing beyond a configurable threshold
- **Cleanup orphaned files** -- Bulk recover or mark files that lost their worker connection
- **Reset retry count** -- Allow re-processing beyond the normal retry limit
:::

---
