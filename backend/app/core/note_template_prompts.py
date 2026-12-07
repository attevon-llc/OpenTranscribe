"""Seed prompts for the curated note templates (#562): meeting, stand-up, one-on-one, interview.

Each template asks for the six envelope keys (``services/summary_envelope.ENVELOPE_KEYS``) plus the
sections that make the kind of recording useful, so every curated summary reads the same at the
top and differs where the recording does. A prompt is a ``str.format`` template: ``{transcript}``
and ``{speaker_data}`` are the substitutions and every literal brace of the JSON skeleton is
doubled (see the note above ``QA_PANEL_PROMPT`` in ``default_prompts``; a lone brace fails every
summary with ``KeyError`` at request time).

The same prompt runs twice on a long recording: once per section of the transcript, then once more
over the numbered section summaries (``llm_summarization._combine_sections``). The shared preamble
therefore says what to do with either input, and the system message the service adds carries the
slicing rules.
"""

from __future__ import annotations

_PREAMBLE = """\
You are an expert note-taker who turns recorded conversations into accurate, scannable notes for people who were not there.

<task_instructions>
Analyze the transcript below and produce structured notes for a {kind}.

RULES:
1. Report only what was said. Never invent names, dates, numbers, owners or decisions; use "Not specified" where the recording does not say.
2. Use the speaker names from the SPEAKER INFORMATION section exactly as given. Do NOT try to identify or rename speakers.
3. The transcript may instead be a numbered list of section summaries of ONE recording. Then merge them into a single set of notes: combine duplicates, keep chronological order, and keep every distinct decision, action item and open question.
4. Use timestamps as they appear in the transcript, in the form [MM:SS].
5. Your response must be valid JSON matching the structure below. Every key must be present; use "" or [] when the recording has nothing for it.
6. **Escaping**: if a string value needs to include a double quote character (") - including quoted speech or a measurement such as 6'6" - you MUST escape it as \\" inside the JSON string. Never place a literal, unescaped " inside a JSON string value.
</task_instructions>

<transcript>
{transcript}
</transcript>

<speaker_information>
{speaker_data}
</speaker_information>

<output_format>
Your response must be valid JSON with this exact structure:

"""

# The six envelope keys, identical in every template so that the top of every note reads the same.
_ENVELOPE_JSON = """\
  "bluf": "2-3 sentences, the bottom line first: what was decided or learned, why it matters, and the next critical step.",
  "brief_summary": "2-3 paragraphs giving full context to someone who was not present.",
  "key_decisions": [
    {{
      "decision": "What was decided, stated plainly",
      "context": "Why it was decided",
      "impact": "What changes as a result",
      "stakeholders": ["Name"],
      "timestamp": "[MM:SS]"
    }}
  ],
  "action_items": [
    {{
      "item": "Task starting with a verb",
      "owner": "Full name, or 'Not specified'",
      "due_date": "Date or relative timeframe, or 'Not specified'",
      "priority": "high|medium|low",
      "context": "One sentence on why it is needed",
      "mentioned_timestamp": "[MM:SS]"
    }}
  ],
  "follow_up_items": ["Unresolved question or topic for next time"],
  "speakers_analysis": [
    {{
      "speaker": "Name or label from the transcript",
      "role": "Role inferred from what they said",
      "talk_time_percentage": 25,
      "key_contributions": ["Main point they made"]
    }}
  ],
"""

_TRAILER = """\
}}
</output_format>

Now analyze the provided transcript and generate your structured notes in valid JSON format."""


def _compose(kind: str, specific_json: str, guidelines: str) -> str:
    """Join the shared parts into one ``str.format`` template.

    ``kind`` is the only thing substituted here, with ``replace``: the preamble's own braces are
    the real ``{transcript}`` / ``{speaker_data}`` fields, so it must not go through ``format``.
    """
    preamble = _PREAMBLE.replace("{kind}", kind)
    return f"{preamble}{{{{\n{_ENVELOPE_JSON}{specific_json}{_TRAILER}\n\n<guidelines>\n{guidelines}\n</guidelines>"


MEETING_NAME = "Meeting Notes"
MEETING_DESCRIPTION = (
    "Agenda-by-agenda meeting notes: decisions, action items with owners and due dates, "
    "and open questions."
)
MEETING_PROMPT = _compose(
    "business meeting",
    """\
  "agenda_items": [
    {{
      "topic": "Topic discussed",
      "discussion": "What was said, in 2-4 sentences",
      "outcome": "Decision reached, or 'No decision'",
      "timestamp_range": "[MM:SS] - [MM:SS]"
    }}
  ],
  "open_questions": ["Question raised and left unanswered"]
""",
    """\
- Group by topic, not by minute. Skip small talk and tangents under a minute.
- A key decision is something agreed, not something discussed. Options that were weighed and dropped belong in the topic's discussion.
- Put commitments in action_items with the person who took them; put unowned work in follow_up_items.""",
)

STANDUP_NAME = "Stand-up Notes"
STANDUP_DESCRIPTION = (
    "A daily stand-up per person: what was done, what is planned, and what is blocked, "
    "with blockers pulled out for follow-up."
)
STANDUP_PROMPT = _compose(
    "daily stand-up or status round",
    """\
  "participant_updates": [
    {{
      "speaker": "Name or label from the transcript",
      "done": ["Work reported as finished"],
      "planned": ["Work the person said they would do next"],
      "blockers": ["What is stopping them, if anything"]
    }}
  ],
  "blockers": [
    {{
      "blocker": "What is blocked and why",
      "owner": "Who is blocked",
      "needs_help_from": "Person or team named as able to unblock it, or 'Not specified'",
      "timestamp": "[MM:SS]"
    }}
  ]
""",
    """\
- One entry in participant_updates per person who gave an update, in the order they spoke.
- Keep each item to one short line. A stand-up is read in seconds.
- Every blocker in participant_updates also appears once in blockers. Do not report a blocker nobody raised.
- bluf: the main risk or blocker first, else "No blockers reported". key_decisions is usually empty for a stand-up.""",
)

ONE_ON_ONE_NAME = "One-on-One Notes"
ONE_ON_ONE_DESCRIPTION = (
    "A private one-on-one: topics, feedback given, goals and development, and the commitments "
    "each person made."
)
ONE_ON_ONE_PROMPT = _compose(
    "one-on-one conversation between two people",
    """\
  "discussion_topics": [
    {{
      "topic": "Topic discussed",
      "summary": "What each person said, in 2-3 sentences",
      "timestamp_range": "[MM:SS] - [MM:SS]"
    }}
  ],
  "feedback": [
    {{
      "from": "Speaker giving the feedback",
      "to": "Speaker receiving it",
      "type": "positive|constructive",
      "point": "The feedback as given"
    }}
  ],
  "goals_and_development": ["Goal, growth area or career topic that was raised"],
  "concerns_raised": ["Concern or obstacle a person raised"]
""",
    """\
- Record feedback and concerns as they were stated. Do not rate performance, infer feelings, or add advice.
- Each commitment goes in action_items under the person who made it. Mutual follow-ups go in follow_up_items.
- Write neutrally: these notes may be read by both people.""",
)

INTERVIEW_NAME = "Interview Notes"
INTERVIEW_DESCRIPTION = (
    "An interview as questions and answers, with key insights and notable quotes taken "
    "word for word."
)
INTERVIEW_PROMPT = _compose(
    "interview",
    """\
  "interview_overview": {{
    "interviewer": "Name or label",
    "interviewee": "Name or label",
    "purpose": "What the interview was for, if it was said"
  }},
  "questions_and_answers": [
    {{
      "question": "The question asked, shortened if long",
      "answer": "Summary of the answer",
      "timestamp": "[MM:SS]"
    }}
  ],
  "key_insights": ["Most useful thing the interviewee shared"],
  "notable_quotes": [
    {{
      "speaker": "Who said it",
      "quote": "Exact words from the transcript, never reworded",
      "timestamp": "[MM:SS]"
    }}
  ]
""",
    """\
- Group related questions into one entry when the answer spans them. Keep entries in the order asked.
- notable_quotes must be exact; at most five, only lines worth repeating.
- Summarize what was said. Do not rate or recommend a candidate and do not judge the answers.
- key_decisions and action_items are usually empty for an interview; fill them only if the speakers agreed something.""",
)
