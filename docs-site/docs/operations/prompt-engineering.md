---
title: Prompt Engineering
description: Writing effective AI prompts for summarization, speaker identification, and topic extraction
---

![/settings > AI Summarization Prompts: Prompt list and editor with sharing](/img/screenshots/settings/settings-ai-summarization-prompts.png)

OpenTranscribe uses Large Language Models for summarization, speaker identification, topic extraction, and auto-labeling. The quality of these AI outputs depends heavily on the prompts that guide the model. This guide covers how prompts work in OpenTranscribe and how to customize them for your use case.

## How OpenTranscribe Uses Prompts

OpenTranscribe separates AI instructions into two layers:

- **System prompts** define the model's role, expertise, and output standards. These set the overall behavior and are configured once per feature.
- **User prompts** contain the actual transcript content, speaker data, and task-specific instructions. These are assembled automatically for each request.

### Where Prompts Are Used

| Feature | What the Prompt Does |
|---------|---------------------|
| **Summarization** | Generates BLUF summaries with action items, decisions, and speaker analysis |
| **Speaker Identification** | Analyzes conversation context to suggest speaker names |
| **Topic Extraction** | Identifies major topics and themes from transcript content |
| **Auto-Labeling** | Suggests tags and categories for uploaded media |

The system prompt and default summarization prompt are stored in the database and can be edited through **Settings → AI Summarization Prompts**. A collection can name one of your saved prompts as its default, which is used instead of the active prompt for files in that collection.

## BLUF Summary Format

OpenTranscribe defaults to BLUF (Bottom Line Up Front) format, a military and executive communication standard that leads with the conclusion.

### Default Output Structure

Every summary includes:

1. **BLUF** (2-3 sentences) -- the key takeaway, decision, or recommendation
2. **Brief Summary** -- supporting context and details
3. **Speaker Analysis** -- who spoke, for how long, and their key contributions
4. **Action Items** -- tasks with owners, deadlines, and priorities
5. **Key Decisions** -- what was decided and why
6. **Major Topics** -- themes discussed with key points

### What makes a good BLUF

A strong BLUF is specific, outcome-oriented and self-contained, for example "Engineering team approved Q4 roadmap with two feature deferrals to address $50K budget overrun. Sarah Chen updating roadmap by Friday." Avoid vague openers such as "This meeting discussed various topics...".

### Customizing the Format

To change the default summary format, edit the summarization prompt in **Settings → AI Summarization Prompts**. You can modify the output schema, add or remove sections, or change the tone. The system validates that the response is valid JSON matching the expected structure.

## Writing Custom Prompts

### Use XML tags for structure

XML tags keep the model from mixing up prompt sections. OpenTranscribe's own prompts wrap the transcript in `<transcript>`, speaker statistics in `<speaker_data>`, the job in `<task_instructions>` and the JSON contract in `<output_format>`. Other useful tags: `<instructions>`, `<context>`, `<examples>`, `<constraints>`.

### Include a few examples

Two to five concrete examples in `<examples>` tags work better than long instructions. Show an input transcript excerpt and the exact JSON you want back, and cover different meeting types and edge cases.

### Use chain-of-thought sparingly

For deep analysis, ask the model to reason in `<thinking>` tags and then answer in `<answer>` tags. It improves accuracy but costs tokens and latency, so use it for summaries, not for simple extraction.

## Organization context and collection prompts

Organization context (**Settings → Organization Context**) and per-collection default prompts (**Default Summary Prompt** in a collection's settings) are described in [AI Summarization](../user-guide/ai-summarization.md). Keep context concise and limited to what the model cannot know: team and project names, acronyms, key people and ambiguous domain terms. It is used only for summaries, and the switches **Include with system prompts** and **Include with custom prompts** decide which prompts get it.

## Speaker Identification Prompts

The model weighs voice and speech patterns, expertise areas, conversational dynamics (who asks versus answers) and context clues (name mentions, role references, file title, description and tags). It reports a confidence for each suggestion and returns only those at 0.5 or above:

| Confidence | Meaning in the prompt |
|-----------|-----------------------|
| 0.9 - 1.0 | Multiple strong indicators align (name mentioned, role, and speech pattern match) |
| 0.7 - 0.89 | Strong contextual match with a known profile (expertise area and communication style) |
| 0.5 - 0.69 | Moderate confidence from partial indicators |
| Below 0.5 | Insufficient evidence; not returned |

### Improving Speaker ID Accuracy

Organization context is not sent to speaker identification. The model works from the transcript, the descriptions on your known speaker profiles, and the file's title, description, author and tags. To help it match people with higher confidence, give speaker profiles a description (role and areas of expertise) and put participant names in the file's title or description, for example:

```text
Dr. Sarah Chen (Chief Medical Officer) - discusses clinical trials
James Park (Head of Regulatory) - references FDA submissions
```

Speaker identification suggestions are never auto-applied. They appear as recommendations in the speaker panel for manual verification.

## Temperature and model settings

OpenTranscribe sets temperature 0.1 for summarization and topic extraction and 0.2 for speaker identification in the calls themselves. The **Temperature** field on a connection under **AI connections** (see [Bring your own model](../features/bring-your-own-model.md)) is only the fallback for calls that do not set their own, so changing it does not change those three. Change temperature or top-p, not both. Raise max tokens only for very long transcripts (2+ hours) whose summaries get truncated.

Provider setup and tips (vLLM, OpenAI, Anthropic, Ollama, OpenRouter) are in [LLM provider notes](../features/llm-provider-notes.md).

## Example Prompts

### Meeting summary (default system prompt)

```text
You are a senior executive assistant with 10+ years experience
analyzing business meetings and creating actionable summaries.

OUTPUT STANDARD:
- Follow BLUF (Bottom Line Up Front) format
- Ensure all JSON fields are properly formatted
- Provide specific evidence for all claims
- Flag low-confidence items explicitly

BLUF FORMAT REQUIREMENTS:
- First sentence: What happened / what was decided
- Second sentence: Why it matters / what's the impact
- Total length: 2-3 sentences maximum
```

<details>
<summary>Q&amp;A panel extraction</summary>

This one targets a recurring panel that answers audience-submitted questions, and produces a clickable
index of question → answer → where in the timeline it was answered.

It is a good worked example of three techniques from earlier in this page at once: XML tags for
structure, an explicit JSON output contract, and — the part most custom prompts get wrong —
**telling the model not to redo work the pipeline already did**.

````text
You are an expert content analyst with 10+ years of experience analyzing panel discussions
based on user submitted questions. You specialize in identifying questions that have clear
answers.

<task_instructions>
Analyze the provided transcript and generate a comprehensive, structured list of questions and
a summary of their answers along with a reference as to where the answer can be found in the
timeline. Your summary will be read by users who need to quickly find answers to questions.

CRITICAL REQUIREMENTS:
1. Use clear, professional language appropriate for the answer information
2. Be gender neutral in the answer summaries
3. Your response must be valid JSON matching the exact structure specified

IMPORTANT: The transcript has already been processed with speaker embedding matching. Use the
speaker information provided in SPEAKER INFORMATION section - do NOT attempt to identify or
rename speakers. Focus on analyzing content and extracting insights.
</task_instructions>

<transcript>
{transcript}
</transcript>

<speaker_information>
{speaker_data}
</speaker_information>

<output_format>
Your response must be valid JSON with this exact structure:

{{
  "Speakers": "Summary of the panel members",

  "brief_summary": "1 paragraph summary of any special topic or presentation within the transcript",

  "Questions": [
    {{
      "Question": "Exact question repeated verbatim from the transcript",
      "Answer": "Detailed summary of the answer for this question",
      "Speakers": "List the speakers who contributed to this answer",
      "timestamp_range": "[00:00] - [05:30]"
    }}
  ]
}}
</output_format>

Now analyze the provided transcript and generate your structured summary in valid JSON format.
````

Worth copying: it forbids speaker re-identification explicitly (a model asked to identify speakers will invent names that contradict the pipeline), it shows the output contract as a literal JSON skeleton, and it asks for questions verbatim so each `timestamp_range` is checkable.

⚠️ Note the doubled braces (`{{` / `}}`) in the JSON skeleton. Prompts are formatted with
Python's `str.format`, so a single `{` starts a placeholder — `{transcript}` and
`{speaker_data}` are real substitutions, and every *literal* brace must be doubled or
summarization fails with a `KeyError` on whatever word follows it.

</details>

## Troubleshooting

- **Too verbose or hallucinated:** lower the temperature to 0.1, add explicit limits ("BLUF must be 2-3 sentences", "Only include information explicitly stated in the transcript; say 'unclear from transcript' rather than guessing"), and show an example of the desired length.
- **Details missing:** long transcripts are processed in sections; ask the model to quote evidence before summarizing, and raise max tokens if the response is truncated.
- **JSON parsing errors:** check `./opentranscribe.sh logs backend | grep "Failed to parse"`, and make sure your prompt and examples do not conflict with JSON output.
- **Low speaker-ID confidence:** see [Improving Speaker ID Accuracy](#improving-speaker-id-accuracy).
- **No summaries appear:** see Troubleshooting in [AI Summarization](../user-guide/ai-summarization.md); worker logs are in `./opentranscribe.sh logs celery-nlp-worker`.
