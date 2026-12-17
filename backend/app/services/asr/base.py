"""Abstract base class for ASR providers."""

from __future__ import annotations

import hashlib
import re
from abc import ABC
from abc import abstractmethod
from collections.abc import Callable

from .types import ASRConfig
from .types import ASRResult


def normalize_speaker_label(label: str | int | None) -> str | None:
    """Normalize any speaker label format to 0-indexed SPEAKER_XX.

    Module-level so both the ASR and diarization provider hierarchies can share
    one implementation without either needing an instance of the other's ABC.

    Handled formats
    ---------------
    * ``SPEAKER_00``, ``SPEAKER_01`` … (already normalized, pass-through)
    * ``"0"``, ``"1"`` … (0-indexed integer strings, e.g. Deepgram)
    * ``"A"``, ``"B"`` … (0-indexed letter labels, e.g. AssemblyAI)
    * ``"S1"``, ``"S2"`` … (1-indexed "S#" labels, e.g. Speechmatics)
    * ``"speaker 1"``, ``"speaker 2"`` … (1-indexed "speaker N" strings)
    * ``"speaker_0"``, ``"speaker_1"`` … (0-indexed "speaker_N" strings, e.g. Gladia)
    * ``"spk_0"``, ``"spk_1"`` … (0-indexed, AWS Transcribe)
    * ``"Guest-1"``, ``"Guest-2"`` … (1-indexed guest labels, e.g. Azure)
    * Any other string → stable hash into 00-99 range (fallback)

    Google speaker tags (integers 1+) are 1-indexed and must be converted
    *before* calling this function (subtract 1, then pass the resulting
    0-indexed integer or ``"SPEAKER_XX"`` string).  See ``google_provider.py``.

    Args:
        label: Raw provider speaker label, or None.

    Returns:
        Canonical ``SPEAKER_XX`` string, or None when *label* is None.
    """
    if label is None:
        return None
    label_str = str(label).strip()

    # Already SPEAKER_-prefixed. Re-pad the numeric suffix so "SPEAKER_1" and
    # Gladia's "speaker_0" land on the same canonical 2-digit form every other
    # branch emits; leave non-numeric suffixes (e.g. SPEAKER_UNKNOWN) untouched.
    if label_str.upper().startswith("SPEAKER_"):
        suffix = label_str[len("SPEAKER_") :]
        if suffix.isdigit():
            return f"SPEAKER_{int(suffix):02d}"
        return label_str.upper()

    # Pure integer string — treat as 0-indexed (e.g. Deepgram "0", "1").
    try:
        return f"SPEAKER_{int(label_str):02d}"
    except ValueError:
        pass

    # Single letter — 0-indexed (e.g. AssemblyAI "A" → SPEAKER_00, "B" → SPEAKER_01).
    if len(label_str) == 1 and label_str.isalpha():
        return f"SPEAKER_{ord(label_str.upper()) - ord('A'):02d}"

    # Speechmatics "S#" format — 1-indexed (S1 → SPEAKER_00, S2 → SPEAKER_01, …).
    m = re.fullmatch(r"[Ss](\d+)", label_str)
    if m:
        return f"SPEAKER_{max(int(m.group(1)) - 1, 0):02d}"

    # "speaker N" (space-separated) — 1-indexed (e.g. "speaker 1" → SPEAKER_00).
    if label_str.lower().startswith("speaker "):
        try:
            n = int(label_str.split()[-1])
            return f"SPEAKER_{max(n - 1, 0):02d}"
        except (ValueError, IndexError):
            pass

    # "speaker_N" (underscore, lowercase) — 0-indexed (e.g. Gladia "speaker_0").
    if label_str.lower().startswith("speaker_"):
        try:
            return f"SPEAKER_{int(label_str.split('_')[-1]):02d}"
        except (ValueError, IndexError):
            pass

    # "spk_N" — AWS Transcribe 0-indexed format (e.g. "spk_0" → SPEAKER_00).
    m = re.fullmatch(r"spk_(\d+)", label_str, re.IGNORECASE)
    if m:
        return f"SPEAKER_{int(m.group(1)):02d}"

    # "Guest-N" (Azure ConversationTranscriber) — 1-indexed.
    m = re.fullmatch(r"[Gg]uest-(\d+)", label_str)
    if m:
        return f"SPEAKER_{max(int(m.group(1)) - 1, 0):02d}"

    # Fallback: stable hash into 00-99. hashlib, not the builtin hash(), because
    # str hashing is salted per process (PYTHONHASHSEED) — the builtin mapped the
    # same unrecognized label to a different SPEAKER_XX index in every worker.
    digest = hashlib.sha256(label_str.encode("utf-8")).hexdigest()
    return f"SPEAKER_{int(digest, 16) % 100:02d}"


#: Credential shapes scrubbed from provider error text, matched case-insensitively and
#: only at a word start, so "task-force" or "risk-based" are left alone. ``keep`` (the
#: Bearer label or the key prefix) stays in the output so the message still says what
#: kind of value was there.
_CREDENTIAL_PATTERN = re.compile(
    r"(?P<keep>"
    r"\bbearer\s+"  # an Authorization header value
    r"|\b(?:sk-|sk_live_|sk_test_|dg_|aai_|gsk_|xai-)"  # vendor API key prefixes
    r"|\bAKIA(?=[0-9A-Z]{16}\b)"  # an AWS access key id
    r")\S+",
    re.IGNORECASE,
)


def sanitize_provider_error(message: str, api_key: str | None = None) -> str:
    """Strip API keys and credential-like tokens from an error message.

    Module-level twin of :func:`normalize_speaker_label` — shared by the ASR and
    diarization hierarchies so the scrubbing rules cannot drift apart.

    The ONE scrubber for provider error text: the ASR and diarization hierarchies and
    the connection-test endpoint all call it.

    Performs two passes:
    1. Exact replacement of the provided *api_key* value (handles any key format).
    2. ``_CREDENTIAL_PATTERN``: Bearer values and the known key shapes, in any case.

    Args:
        message: Raw error message.
        api_key: The key to redact by exact match, if known.

    Returns:
        The message with credential-like tokens replaced by ``***``.
    """
    if not message:
        return message

    scrubbed = message
    # Pass 1 — exact match of the provided key
    if api_key:
        scrubbed = scrubbed.replace(api_key, "***")
    # Pass 2 — Bearer values, then the known key shapes, keeping the label or prefix
    return _CREDENTIAL_PATTERN.sub(lambda m: f"{m.group('keep')}***", scrubbed)


class ASRProvider(ABC):
    """Abstract base for all ASR provider implementations."""

    @abstractmethod
    def transcribe(
        self,
        audio_path: str,
        config: ASRConfig,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> ASRResult:
        """Transcribe audio file and return normalized result."""
        ...

    @abstractmethod
    def supports_diarization(self) -> bool:
        """Whether this provider can return speaker labels."""
        ...

    @abstractmethod
    def supports_vocabulary(self) -> bool:
        """Whether this provider accepts custom vocabulary hints."""
        ...

    @abstractmethod
    def supports_translation(self) -> bool:
        """Whether this provider can translate to English."""
        ...

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Canonical provider identifier (e.g. 'deepgram')."""
        ...

    @abstractmethod
    def validate_connection(self) -> tuple[bool, str, float]:
        """Test the provider connection. Returns (success, message, response_time_ms)."""
        ...

    # ── Helpers shared by all providers ──────────────────────────────────────

    def _normalize_speaker_label(self, label: str | int | None) -> str | None:
        """Normalize any speaker label format to 0-indexed SPEAKER_XX.

        Thin delegate to :func:`normalize_speaker_label` — see that function for
        the full list of handled formats and their base indices.
        """
        return normalize_speaker_label(label)

    def _sanitize_error(self, message: str, api_key: str | None = None) -> str:
        """Strip API keys and credential-like tokens from error messages.

        Thin delegate to :func:`sanitize_provider_error`.
        """
        return sanitize_provider_error(message, api_key)
