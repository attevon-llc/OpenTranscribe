"""SRT, WebVTT and SBV through ``webvtt-py``.

One library reads all three (``WebVTT.from_buffer(..., format=)``): it decodes bytes with
the byte-order mark's encoding (UTF-8 by default), splits on CR, LF and CRLF, and keeps a
literal ``-->`` in SRT/SBV cue text as text. WebVTT itself forbids ``-->`` in cue text, so
the library drops such a cue into ``parse_issues``; we report those as warnings instead of
losing them silently.

Official docs relied on (webvtt-py 0.9.0): https://webvtt-py.readthedocs.io/en/latest/usage.html
(reading, ``from_buffer``, ``Caption.voice``/``voices``/``text``/``raw_text``, ``parse_issues``)
and the WebVTT spec's voice span, ``<v Name>text</v>``
(https://www.w3.org/TR/webvtt1/#webvtt-cue-voice-span).

Speaker handling: ``<v Name>`` spans give the speaker. A cue with several voices becomes one
turn per voice, each sharing the cue's span (the format records no split point). Without a
voice span the speaker is ``hints.default_speaker``, or, only when the caller asked for it,
the ``Name:`` at the start of the first line (heuristic, see :func:`split_name_prefix`). A
named speaker carries forward to unprefixed cues in that mode: in a captioned dialogue a
turn split over several cues names its speaker once. Labels are used verbatim and never go
through ``asr.base.normalize_speaker_label`` (it hashes names away).
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator

import webvtt
from webvtt.errors import WebVTTError

from app.services.transcript_import.model import MeetingDoc
from app.services.transcript_import.parsers.base import ParseHints
from app.services.transcript_import.parsers.base import TranscriptParseError
from app.services.transcript_import.parsers.base import Utterance
from app.services.transcript_import.parsers.base import Warnings
from app.services.transcript_import.parsers.base import assemble

# A label: starts with a letter, at most 5 words, no inner colon. Digits-led text ("10:30
# sharp") and long clauses ("The reason is: ...") are not names.
_NAME_PREFIX = re.compile(r"^(?P<name>[^\W\d_][^:\n]{0,39}?):\s+(?P<rest>\S.*)$", re.DOTALL)
_MAX_NAME_WORDS = 5
_VOICE_START = re.compile(r"<v(?:\.[^\s>]*)?[ \t][^>]*>")


def split_name_prefix(text: str) -> tuple[str | None, str]:
    """Split ``"Alice: hello"`` into ``("Alice", "hello")``; ``(None, text)`` if no label."""
    match = _NAME_PREFIX.match(text.lstrip())
    if match is None or len(match["name"].split()) > _MAX_NAME_WORDS:
        return None, text
    return match["name"].strip(), match["rest"]


def _voice_segments(raw: str) -> Iterator[tuple[str | None, str]]:
    """Split cue text at each ``<v Name>`` start tag into ``(voice, raw text)`` pieces."""
    pos, voice = 0, None
    for tag in _VOICE_START.finditer(raw):
        if tag.start() > pos:
            yield voice, raw[pos : tag.start()]
        voice = _voice_name(tag.group(0))
        pos = tag.end()
    yield voice, raw[pos:]


def _voice_name(tag: str) -> str | None:
    probe = webvtt.Caption(0, 1, f"{tag}x")
    return probe.voice


def _plain(raw: str) -> str:
    """Cue text without tags, character references resolved (the library's own rule)."""
    return webvtt.Caption(0, 1, raw).text


class CaptionParser:
    """One of the three caption formats, selected by ``format``."""

    def __init__(self, fmt: str) -> None:
        """Bind the parser to one of ``srt``, ``vtt`` or ``sbv``."""
        self.format = fmt

    def parse(self, data: bytes, *, hints: ParseHints) -> MeetingDoc:
        """Parse caption bytes into a meeting; see the module docstring for the rules."""
        try:
            captions = webvtt.WebVTT.from_buffer(
                io.BytesIO(data), format=self.format, encoding=hints.encoding
            )
        except UnicodeDecodeError as exc:
            raise TranscriptParseError(
                "The file is not valid text in the expected encoding."
            ) from exc
        except WebVTTError as exc:
            raise TranscriptParseError(
                f"The file is not a valid {self.format.upper()} caption file."
            ) from exc

        warnings = Warnings()
        warnings.add("cues_skipped_invalid", len(captions.parse_issues))
        utterances: list[Utterance] = []
        carried: str | None = None
        for cue in captions.captions:
            start = cue.start_in_milliseconds / 1000
            end = cue.end_in_milliseconds / 1000
            for speaker, text in self._speaker_texts(cue, hints, carried):
                if speaker is not None:
                    carried = speaker
                utterances.append(Utterance(start, end, speaker or hints.default_speaker, text))
        return assemble(utterances, hints=hints, source_format=self.format, warnings=warnings)

    def _speaker_texts(
        self, cue: webvtt.Caption, hints: ParseHints, carried: str | None
    ) -> Iterator[tuple[str | None, str]]:
        """The ``(speaker, text)`` turns of one cue."""
        if cue.voices:
            for voice, raw in _voice_segments(cue.raw_text):
                yield voice, _plain(raw)
            return
        text = cue.text
        if not hints.speaker_prefix_names:
            yield None, text
            return
        name, rest = split_name_prefix(text)
        yield (name, rest) if name else (carried, text)
