"""Every chat ``warning`` frame is built from ``ChatWarningCode``, not from a string literal.

``test_chat_sse_contract.py`` proves the enum equals the TypeScript union; that proves nothing
about what the service sends unless the service builds its frames through the enum. A literal
``"code": "context_dropped"`` can drift from both and ship unseen (audit L4).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.schemas.chat import ChatWarningCode
from app.services.chat import frames
from app.services.chat import language

pytestmark = pytest.mark.unit

_CHAT_SERVICE_DIR = Path(frames.__file__).parent
_WARNING_VALUES = {member.value for member in ChatWarningCode}


def _literal_warning_codes() -> list[str]:
    """``"code": "<a warning value>"`` dict entries written as string literals."""
    found: list[str] = []
    for path in sorted(_CHAT_SERVICE_DIR.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values, strict=True):
                if (
                    isinstance(key, ast.Constant)
                    and key.value == "code"
                    and isinstance(value, ast.Constant)
                    and value.value in _WARNING_VALUES
                ):
                    found.append(f"{path.name}:{node.lineno} {value.value}")
    return found


def test_no_warning_frame_is_built_from_a_literal_code():
    assert _literal_warning_codes() == []


def test_the_language_warning_payload_carries_the_enum_code():
    payload = language.warning_payload(
        {language.METADATA_KEY: {"unsupported": ["xx"], "unsupported_files": 1}}
    )
    assert payload is not None
    assert payload["code"] is ChatWarningCode.UNSUPPORTED_LANGUAGE
