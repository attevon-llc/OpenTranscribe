---
---

# AI Summarization

OpenTranscribe generates AI-powered summaries of your transcripts using Large Language Models (LLMs).

## Overview

AI summarization provides:
- **BLUF Format**: Bottom Line Up Front executive summaries
- **Speaker Analysis**: Talk time, key contributions by speaker
- **Action Items**: Extracted with priorities and assignments
- **Key Decisions**: Important conclusions and agreements
- **Follow-up Items**: Next steps and pending tasks

## Requirements

- LLM provider configured (see [LLM Integration](../features/llm-integration.md))
- Completed transcription with or without speakers
- Sufficient LLM API credits (for cloud providers)

## Generating Summaries

### From Web UI

1. Open the file from the gallery
2. Click **Generate AI Summary** in the file's action row
3. Wait for AI processing; the button then reads **AI Summary** and opens the summary
4. To regenerate with a different prompt, choose one in the summary dialog (**Use active prompt** or one of your prompts) and click **Regenerate**

### AI Summarization Pipeline

```mermaid
flowchart TD
    A[Transcript] --> B{Length Check}
    B -->|Short| C[Single LLM Call]
    B -->|Long| D[Chunk at Speaker/Topic Boundaries]
    D --> E[Section 1 Summary]
    D --> F[Section 2 Summary]
    D --> G[Section N Summary]
    E & F & G --> H[Final Summary Stitch]
    C & H --> I[BLUF Output]
```

### Automatic Processing

For long transcripts, OpenTranscribe automatically:
- Splits content into sections at speaker/topic boundaries
- Processes each section independently
- Stitches results into cohesive summary
- Handles transcripts of any length

## Summary Formats

### BLUF (Default)

Bottom Line Up Front format includes:

**Executive Summary**:
- 2-3 sentence overview
- Key takeaways
- Critical information first

**Speaker Analysis**:
- Talk time percentage
- Key contributions
- Speaking patterns

**Action Items**:
- Task description
- Priority (High/Medium/Low)
- Assigned person (if mentioned)
- Due date (if mentioned)

**Key Decisions**:
- Important conclusions
- Agreements reached
- Changes approved

**Follow-up Items**:
- Pending questions
- Future discussions
- Next steps

![BLUF-format AI summary with executive overview, topics, and action items](/img/screenshots/ai-features/ai-summary.png)

The BLUF and action items of a summary in the light theme:

![AI Summary panel showing the executive summary (BLUF) and a prioritised action item list, light theme](/img/screenshots/ai-features/08-summary-panel-light.png)

### Custom Prompts

Create custom summarization prompts for specific use cases:
- Meeting notes format
- Interview analysis
- Podcast highlights
- Legal deposition summaries
- Medical consultation notes

### Organization Context

You can configure **organization context** (Settings → Organization Context, under **AI & Chat**) that is automatically injected into AI prompts. This provides the LLM with background information about your organization, improving summary relevance:

- Describe your organization, team structure, or domain
- Choose whether to include context with system prompts (**Include with system prompts**), your custom prompts (**Include with custom prompts**), or both
- Up to 10,000 characters of context text
- The context is per user; you can also share yours with all users (**Share with all users**), and others can adopt a shared one (**Use this**)

### Per-Collection Default Prompts

Collections can have a **default AI prompt** assigned. When generating a summary for a file in that collection, the collection's default prompt is automatically selected:

1. Click **Collections** in the gallery toolbar
2. Create a collection, or click **Edit collection** on an existing one
3. Select a **Default Summary Prompt** (the default is **None (use active prompt)**)
4. Files in the collection will use that prompt by default when generating summaries

This is useful for organizing different types of content (e.g., interviews vs. meetings) that need different summarization approaches.

### Disable AI Summary

Automatic AI summarization can be turned off:

- **Per-upload**: Turn **Generate AI summary** off on the **Options** step of the upload dialog to skip summarization for that file
- **User default**: Go to Settings → LLM Provider Configuration → AI Summary Settings and turn off **Auto-generate summaries** to skip automatic summarization after every transcription
- **System-wide** (administrators): **System-wide AI summaries** in the same place turns summaries off for all users
- When disabled, summaries can still be generated manually by clicking **Generate AI Summary** on any completed transcript

### Auto-Label Pipeline

```mermaid
flowchart LR
    A[Transcript] --> B[LLM Topic Extraction]
    B --> C[Fuzzy Dedup Against Existing Tags]
    C --> D{Confidence > Threshold?}
    D -->|Yes| E[Auto-Apply as Tag]
    D -->|No| F[Suggest Only]
    E --> G[Link to Collection if Match]
```

## Auto-Labeling

When an AI provider is configured, OpenTranscribe can analyze a finished transcription and suggest tags and collections:

- **Auto-Apply Tags**: topics above the confidence threshold are attached to the file as tags. They are matched against your existing tags first, so a close match reuses your tag instead of adding a near-duplicate. On the file page these tags carry a sparkle icon (**Auto-applied by AI**), and the [tag manager](./tags.md) lists their source as **Applied by AI**.
- **Auto-Apply Collections**: the same for collections.
- **Bulk Import Grouping**: when you upload several files, they can be grouped into collections by shared topic.
- Suggestions below the threshold are not applied; they wait under **AI Suggested Tags** on the file page, where one click on a suggestion adds it. If a suggestion is close to an existing tag, the editor asks whether to use that tag or create a new one, the same prompt as for a name you type (see [Tags](./tags.md#creating-and-applying-tags)).

Configure it in **Settings → AI & Chat → Auto-Labeling (Tags & Collections)**:

- **Enable Auto-Labeling**, the master switch
- **Confidence Threshold** (default 0.75); only suggestions above it are applied automatically
- **Auto-Apply Tags** and **Auto-Apply Collections**, switched independently
- **Suggest tags and collections automatically after transcription**: sends the transcript text to your AI provider to generate suggestions
- **Apply to Existing Files**: runs auto-labeling on files that were already processed

## LLM providers

Summaries use the provider you activate under **Settings → LLM Provider Configuration**. Local and cloud providers, and what each one receives, are covered in [LLM Integration](../features/llm-integration.md).

## Configuration

### Provider Settings

![LLM provider configuration in settings](/img/screenshots/settings/settings-llm-config.png)

Configure providers in **Settings → LLM Provider Configuration** (**Create Configuration**, then **Activate**). A configuration saved there takes precedence over deployment defaults; see [LLM Integration](../features/llm-integration.md).

### Custom Prompts

Create custom prompts in UI:
1. Go to Settings → AI Summarization Prompts
2. Click **Create Prompt**
3. Configure:
   - **Prompt Name**
   - **Content Type** (General, Meeting, Interview, Podcast, Documentary or Speaker Identification)
   - **Description**
   - **Prompt Text** (use the `{transcript}` and `{speaker_data}` placeholders)
4. Save

Use custom prompts:
1. Click **Activate** on a prompt to make it the one used for new summaries, or
2. Open a file's summary, choose the prompt, and click **Regenerate**

A prompt can be shared with all users (**Share with all users**); others see it under **Shared by Others**.

## Best Practices

1. **Review AI Summaries**: Always verify critical information
2. **Speaker Labels Help**: Labeled speakers produce better summaries
3. **Clear Audio**: Better transcription = better summaries
4. **Choose Right Provider**: Local for privacy, Cloud for quality
5. **Custom Prompts**: Tailor summaries to your workflow

## Troubleshooting

### Summary Generation Fails

**Check**:
- LLM provider configured correctly
- API key valid (for cloud)
- LLM server running (for local)
- Sufficient credits (for cloud)

**Solution**:
```bash
# Test LLM connection
./opentr.sh logs celery-worker | grep -i llm
```

Also check that a configuration under **Settings → LLM Provider Configuration** is active (**Currently Active**) and passes **Test Connection**.

### Poor Quality Summaries

**Causes**:
- Weak LLM model
- Poor transcription quality
- Insufficient context

**Solutions**:
- Use larger model (70B+ parameters recommended)
- Improve transcription (use `large-v3` Whisper model for maximum accuracy)
- Add speaker labels for better context

### Slow Processing

**Solutions**:
- Use cloud LLM (faster)
- Upgrade local LLM hardware
- Use smaller model (trade-off with quality)

## Limits and usage

**Settings → AI & Chat → AI usage** shows the tokens you used today (UTC) by feature, with an estimated cost. An administrator can set a daily limit per user and a monthly limit for the server (see [AI usage and token limits](./admin-panel.md#ai-usage-and-token-limits)). A request that would go over a limit is refused before it is sent, so a summary can fail with a limit message until the limit resets. Chat is subject to the same limits ([Chatting with transcripts](./chatting-with-transcripts.md)).

![AI usage page with tokens used today, a per-feature table for the last 30 days and the administrator token-limits card](/img/screenshots/settings/17-ai-usage.png)

## Next Steps

- [LLM Integration](../features/llm-integration.md)
- [Usage tracking](../features/usage-tracking.md)
- [Speaker Management](./speaker-management.md)
- [Search & Filters](./search-and-filters.md)
