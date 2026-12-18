"""Amazon Bedrock provider, via the Converse / ConverseStream APIs.

Bedrock is the AWS-native way to reach a hosted LLM, and it is the only provider
here that is *not* an HTTP endpoint we POST to: it is a boto3 SDK call. That is
why it lives in its own module rather than as a fourth parser in ``llm_stream``.

**Why Converse and not InvokeModel.** ``InvokeModel`` takes each vendor's native
body shape — Anthropic's Messages format for Claude, a different one for Nova,
another for Llama — so supporting it means a per-vendor adapter and a per-vendor
usage parser. ``Converse`` is a single request/response shape across *every*
Bedrock model, including a single ``usage`` block. One integration reaches Claude,
Nova, Llama and Mistral, and the metering path has one shape to parse. For
Claude-only deployments that need same-day Anthropic API parity (Batches, Files,
fast mode), the Anthropic-operated Mantle client is the alternative — it is not
used here because it would not cover the non-Claude models.

**How it fits the async stream.** ``chat_completion_stream`` is asynchronous (the HTTP
providers stream through ``httpx``). boto3's ``EventStream`` is a synchronous iterator,
so ``LLMService`` drives it one event per hop on chat's thread limiter
(``core.threadpool.iterate_in_chat_thread``) and cancels it via the same
``threading.Event``; no thread is held between events. ``aioboto3`` would remove even
those hops, at the cost of a second AWS SDK.

**Credentials.** A configuration may carry its own AWS key pair (write-only, stored
encrypted, handed in as a ``BedrockConnection``); without one boto3's standard chain
resolves them — instance role, task role, profile, or environment. Every client is
built through ``bedrock_settings.client_kwargs``, the only place credentials reach boto3,
and any error text is scrubbed of the connection's secrets before it is logged or yielded.

**Retries (issue #1049).** Every client is built with botocore's retry config from
``BEDROCK_RETRY_MODE`` / ``BEDROCK_MAX_ATTEMPTS`` (default ``adaptive`` / 8). The
botocore default (``legacy``, 5 attempts) surfaced a short Bedrock capacity blip
as a failed chat turn. Retries cover the ConverseStream *call*; an exception
member arriving mid-stream is not retried, since answer text may already be on
the wire.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from typing import TYPE_CHECKING
from typing import Any

import urllib3
from botocore.exceptions import BotoCoreError
from botocore.exceptions import ClientError

from app.core import llm_defaults
from app.core.config import settings
from app.services.llm import bedrock_settings
from app.services.llm.bedrock_settings import BedrockConnection
from app.services.llm.llm_claude_capabilities import claude_capabilities
from app.services.llm.llm_stream import LLMStreamEvent
from app.services.llm.llm_types import ConnectionCheck

if TYPE_CHECKING:
    from botocore.client import BaseClient

logger = logging.getLogger(__name__)

# Cross-region inference profiles are invoked with a geography-prefixed model ID
# (``us.anthropic.claude-...``) rather than the bare foundation-model ID. The prefix
# lets AWS route to a nearby region when the home region is saturated, which is the
# difference between a throttle and a served request at peak.
GEO_PREFIXES = ("us.", "eu.", "apac.", "jp.", "au.", "global.", "us-gov.")


#: botocore error codes that mean "Bedrock is at capacity, retry shortly" rather
#: than "this request is wrong". The user gets "try again in a moment" for these.
TRANSIENT_ERROR_CODES = frozenset(
    {
        "ThrottlingException",
        "ServiceUnavailableException",
        "ModelNotReadyException",
        "TooManyRequestsException",
    }
)

_RETRY_MODES = ("adaptive", "standard", "legacy")


class BedrockNotConfiguredError(RuntimeError):
    """boto3 is missing, or no region is set. Surfaced as a normal provider error."""


def retry_config() -> dict[str, Any]:
    """The botocore ``retries`` block every Bedrock client is built with.

    An unrecognised mode or a non-positive attempt count falls back to the default
    with a warning rather than failing every call: a typo in an optional tuning knob
    should not take chat down.
    """
    mode = (settings.BEDROCK_RETRY_MODE or "").strip().lower()
    if mode not in _RETRY_MODES:
        logger.warning("Ignoring invalid BEDROCK_RETRY_MODE %r; using adaptive", mode)
        mode = "adaptive"
    attempts = settings.BEDROCK_MAX_ATTEMPTS
    if attempts < 1:
        logger.warning("Ignoring invalid BEDROCK_MAX_ATTEMPTS %r; using 8", attempts)
        attempts = 8
    return {"mode": mode, "max_attempts": attempts}


def is_transient_error(exc: BaseException) -> bool:
    """True when a boto3 exception is a capacity condition, not a request error."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    code = (response.get("Error") or {}).get("Code")
    return code in TRANSIENT_ERROR_CODES


def _client(
    region: str, connection: BedrockConnection | None = None, service: str = "bedrock-runtime"
) -> BaseClient:
    """Build a Bedrock client (``bedrock-runtime`` by default).

    Not cached: botocore clients are not documented as thread-safe for concurrent
    use, and this runs under a threadpool. Construction is cheap relative to an
    LLM call, so a per-call client trades negligible latency for no shared state.
    """
    import boto3
    from botocore.config import Config

    if not region:
        raise BedrockNotConfiguredError("No AWS region configured for Bedrock")
    return boto3.client(
        service,
        **bedrock_settings.client_kwargs(region, connection, config=Config(retries=retry_config())),
    )


def resolve_model_id(model: str, region: str) -> str:
    """Return the model ID to invoke, applying a geo prefix when one is needed.

    A bare foundation-model ID works only where that model is provisioned in the
    calling region; the prefixed inference-profile ID load-balances across the
    geography. We prefix only when the caller has not already done so and has not
    passed a full ARN — AWS rotates model IDs often enough that hardcoding a
    catalog here would rot, so an explicit ID from settings always wins.
    """
    ident = (model or "").strip()
    if not ident:
        raise BedrockNotConfiguredError("No Bedrock model ID configured")
    # A full inference-profile ARN or an already-prefixed ID is used verbatim.
    if ident.startswith("arn:") or ident.startswith(GEO_PREFIXES):
        return ident
    prefix = llm_defaults.BEDROCK_GEO_PREFIX_BY_REGION.get(region.split("-")[0], "")
    return f"{prefix}{ident}" if prefix else ident


def split_system_messages(
    messages: list[dict[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split OpenAI-style messages into Converse ``system`` blocks and turns.

    Converse models system prompts as a **separate top-level field**, and rejects a
    ``system`` role inside ``messages``. It also requires strictly alternating
    user/assistant turns, so consecutive same-role messages are merged rather than
    passed through — the chat history builder can legitimately emit two user turns
    in a row after an edit-and-resubmit.

    Returns:
        ``(system_blocks, converse_messages)``.
    """
    system_blocks: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []

    for message in messages:
        role = message.get("role", "user")
        content = str(message.get("content") or "")
        if not content:
            continue
        if role == "system":
            system_blocks.append({"text": content})
            continue
        role = "assistant" if role == "assistant" else "user"
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"][0]["text"] += "\n\n" + content
            continue
        turns.append({"role": role, "content": [{"text": content}]})

    # A final assistant turn is a prefill, and Converse 400s the whole call when it
    # ends in whitespace ("final assistant content cannot end with trailing
    # whitespace") — a prefill like "EVIDENCE:\n" is natural to write. Stripped to
    # nothing it would be an empty content block, which is rejected too (issue #1043).
    if turns and turns[-1]["role"] == "assistant":
        stripped = turns[-1]["content"][0]["text"].rstrip()
        if stripped:
            turns[-1]["content"][0]["text"] = stripped
        else:
            turns.pop()

    # Converse requires the first turn to be `user`; a leading assistant turn is
    # only reachable through a malformed history, but it would 400 the whole call.
    if turns and turns[0]["role"] == "assistant":
        turns.insert(0, {"role": "user", "content": [{"text": "(continued)"}]})

    return system_blocks, turns


def build_request_metadata(attribution: dict[str, Any] | None) -> dict[str, str]:
    """Stamp tenant attribution onto the request for AWS-side cost allocation.

    ``requestMetadata`` rides into Bedrock's own invocation logs, so our usage
    records can be reconciled against the AWS bill rather than merely trusted.
    AWS caps this at 16 entries with keys and values of 256 characters, and
    rejects the whole request if any entry violates that — so values are coerced
    and truncated here rather than at the call site.
    """
    if not attribution:
        return {}
    metadata: dict[str, str] = {}
    for key, value in list(attribution.items())[:16]:
        if value is None:
            continue
        metadata[str(key)[:256]] = str(value)[:256]
    return metadata


def _usage_event(usage: dict[str, Any]) -> LLMStreamEvent:
    """Build a usage event from a Converse ``usage`` block.

    Cache tokens are reported separately and priced differently from ordinary
    input tokens — reads far below and writes above — so they are carried as
    distinct fields rather than summed into ``prompt_tokens``.
    """
    return LLMStreamEvent(
        type="usage",
        prompt_tokens=usage.get("inputTokens"),
        completion_tokens=usage.get("outputTokens"),
        cache_read_tokens=usage.get("cacheReadInputTokens"),
        cache_write_tokens=usage.get("cacheWriteInputTokens"),
    )


#: Bedrock reports mid-stream failures as exception members of the event stream
#: rather than raising, so they have to be matched by key.
_STREAM_ERROR_KEYS = (
    "internalServerException",
    "modelStreamErrorException",
    "validationException",
    "serviceUnavailableException",
)


def translate_stream_event(
    raw: dict[str, Any], model_id: str
) -> tuple[LLMStreamEvent | None, str | None]:
    """Translate one ConverseStream event into our normalized form.

    Split out from the stream loop so each event shape can be unit-tested against a
    recorded payload without standing up a Bedrock client.

    Returns:
        ``(event, stop_reason)``. ``event`` is None for events that carry no output
        (``messageStart``, ``contentBlockStop``); ``stop_reason`` is set only by
        ``messageStop``.
    """
    if "contentBlockDelta" in raw:
        text = raw["contentBlockDelta"].get("delta", {}).get("text")
        return (LLMStreamEvent(type="delta", text=str(text)) if text else None), None

    if "messageStop" in raw:
        return None, raw["messageStop"].get("stopReason")

    if "metadata" in raw:
        # The metadata event arrives last and is the only place usage is reported
        # on a streamed Converse call.
        usage = raw["metadata"].get("usage") or {}
        return (_usage_event(usage) if usage else None), None

    if "throttlingException" in raw:
        message = raw["throttlingException"].get("message", "throttled")
        logger.warning("Bedrock throttled for %s: %s", model_id, message)
        return (
            LLMStreamEvent(type="error", message=f"Bedrock throttled: {message}", transient=True),
            None,
        )

    for key in _STREAM_ERROR_KEYS:
        if key in raw:
            message = (raw[key] or {}).get("message", key)
            logger.error("Bedrock stream error for %s: %s", model_id, message)
            return (
                LLMStreamEvent(
                    type="error",
                    message=f"Bedrock error: {message}",
                    transient=key == "serviceUnavailableException",
                ),
                None,
            )

    return None, None


class BedrockStreamError(RuntimeError):
    """A `type=="error"` event surfaced mid-stream by :func:`stream_converse`.

    Raised by :func:`converse` rather than swallowed, so the non-streaming caller sees
    the provider's own message instead of a generic "empty content" error.
    """


def converse(
    *,
    model: str,
    region: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    temperature: float | None = None,
    top_p: float | None = None,
    attribution: dict[str, Any] | None = None,
    connection: BedrockConnection | None = None,
    usage_out: dict[str, int] | None = None,
) -> tuple[str, int | None, str | None]:
    """Non-streaming Bedrock completion, built by draining :func:`stream_converse`.

    Bedrock's Converse API has no separate non-streaming call in this module — Converse
    (invoked here) and ConverseStream are two distinct boto3 operations, and adding a
    second one would duplicate the request-building and event-translation logic that
    :func:`stream_converse` already owns. Folding the stream is zero new boto3 surface.

    Args:
        model: Foundation-model ID, inference-profile ID, or profile ARN.
        region: AWS region to call.
        messages: Chat messages in OpenAI format (``system`` role permitted).
        max_tokens: Output ceiling.
        temperature: Sampling temperature, omitted when None.
        top_p: Nucleus sampling, omitted when None.
        attribution: Tenant/user identifiers for ``requestMetadata``.
        connection: The configuration's own AWS credentials, or None for the server chain.
        usage_out: Optional dict filled with the prompt/completion/cache token split.

    Returns:
        ``(content, usage_tokens, finish_reason)`` — the same shape every other
        provider's ``_extract_*_response`` returns.

    Raises:
        BedrockStreamError: The stream reported an error event (client construction
            failure, throttling, a Bedrock-side exception, or an interrupted stream).
    """
    content_parts: list[str] = []
    usage_tokens: int | None = None
    finish_reason: str | None = None

    for event in stream_converse(
        model=model,
        region=region,
        messages=messages,
        max_tokens=max_tokens,
        temperature=temperature,
        top_p=top_p,
        attribution=attribution,
        connection=connection,
    ):
        if event.type == "delta":
            content_parts.append(event.text or "")
        elif event.type == "usage":
            prompt = event.prompt_tokens or 0
            completion = event.completion_tokens or 0
            usage_tokens = prompt + completion
            if usage_out is not None:
                usage_out.update(
                    prompt_tokens=prompt,
                    completion_tokens=completion,
                    cache_read_tokens=event.cache_read_tokens or 0,
                    cache_write_tokens=event.cache_write_tokens or 0,
                )
        elif event.type == "error":
            raise BedrockStreamError(event.message or "Bedrock error")
        elif event.type == "done":
            finish_reason = event.finish_reason

    return "".join(content_parts), usage_tokens, finish_reason


def build_inference_config(
    model_id: str, max_tokens: int, temperature: float | None, top_p: float | None
) -> dict[str, Any]:
    """Build the Converse ``inferenceConfig``, omitting sampling the model would reject.

    Claude Opus 4.7+, Sonnet 5+ and Haiku 5+ 400 on any sampling parameter, on Bedrock
    as on the first-party API (Claude docs, migration guides, "Sampling parameters").
    """
    config: dict[str, Any] = {"maxTokens": max_tokens}
    if claude_capabilities(model_id).accepts_sampling_params:
        if temperature is not None:
            config["temperature"] = temperature
        if top_p is not None:
            config["topP"] = top_p
    return config


def stream_converse(
    *,
    model: str,
    region: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    temperature: float | None = None,
    top_p: float | None = None,
    cancel_event: threading.Event | None = None,
    attribution: dict[str, Any] | None = None,
    connection: BedrockConnection | None = None,
) -> Iterator[LLMStreamEvent]:
    """Stream a completion from Bedrock, yielding normalized events.

    Mirrors the contract of the HTTP stream parsers: text arrives as ``delta``
    events, token counts as exactly one ``usage`` event, and the stream always
    terminates with exactly one ``done`` or ``error``.

    Args:
        model: Foundation-model ID, inference-profile ID, or profile ARN.
        region: AWS region to call.
        messages: Chat messages in OpenAI format (``system`` role permitted).
        max_tokens: Output ceiling.
        temperature: Sampling temperature, omitted when None. Some newer models
            reject non-default sampling parameters, so callers that don't need it
            should leave it unset rather than passing a default.
        top_p: Nucleus sampling, sent as ``topP``. Omitted when None for the same
            reason as temperature.
        cancel_event: Set by the caller on client disconnect or Stop.
        attribution: Tenant/user identifiers for ``requestMetadata``.
        connection: The configuration's own AWS credentials, or None for the server chain.

    Yields:
        :class:`LLMStreamEvent` values.
    """
    try:
        client = _client(region, connection)
        model_id = resolve_model_id(model, region)
    except BedrockNotConfiguredError as exc:
        yield LLMStreamEvent(type="error", message=str(exc))
        return

    system_blocks, turns = split_system_messages(messages)
    if not turns:
        yield LLMStreamEvent(type="error", message="No messages to send to Bedrock")
        return

    inference_config = build_inference_config(model_id, max_tokens, temperature, top_p)

    request: dict[str, Any] = {
        "modelId": model_id,
        "messages": turns,
        "inferenceConfig": inference_config,
    }
    if system_blocks:
        request["system"] = system_blocks
    metadata = build_request_metadata(attribution)
    if metadata:
        request["requestMetadata"] = metadata

    logger.info(
        "Starting Bedrock stream: %s (region=%s, %d turns, %d system blocks)",
        model_id,
        region,
        len(turns),
        len(system_blocks),
    )

    try:
        response = client.converse_stream(**request)
    except (BotoCoreError, ClientError) as exc:  # surfaced in-band like every other provider
        # The scrubbed text is logged on purpose, with no traceback: the raw exception message
        # may carry connection details ``bedrock_settings.scrub`` removes.
        text = bedrock_settings.scrub(str(exc), connection)
        logger.error("Bedrock ConverseStream failed for %s: %s", model_id, text)
        yield LLMStreamEvent(
            type="error", message=f"Bedrock error: {text}", transient=is_transient_error(exc)
        )
        return

    finish_reason: str | None = None
    saw_usage = False
    try:
        for raw in response["stream"]:
            if cancel_event is not None and cancel_event.is_set():
                yield LLMStreamEvent(type="done", finish_reason="cancelled")
                return

            event, stop_reason = translate_stream_event(raw, model_id)
            if stop_reason is not None:
                finish_reason = stop_reason
            if event is None:
                continue
            if event.type == "usage":
                saw_usage = True
            yield event
            if event.type == "error":
                return
    except (BotoCoreError, ClientError, OSError, urllib3.exceptions.HTTPError) as exc:
        text = bedrock_settings.scrub(str(exc), connection)
        logger.error("Bedrock stream interrupted for %s: %s", model_id, text)
        yield LLMStreamEvent(
            type="error",
            message=f"Bedrock stream interrupted: {text}",
            transient=is_transient_error(exc),
        )
        return

    if not saw_usage:
        # Every current Bedrock model emits a metadata event; a miss means an
        # unexpected shape, and metering must be able to tell that apart from a
        # genuinely free call.
        logger.warning("Bedrock stream for %s produced no usage metadata", model_id)

    yield LLMStreamEvent(type="done", finish_reason=finish_reason or "stop")


def _failed(key: str) -> ConnectionCheck:
    """A failed check: the fixed sentence for ``key`` and the class of failure it stands for."""
    return ConnectionCheck(
        False, bedrock_settings.FAILURE_MESSAGES[key], bedrock_settings.FAILURE_REASONS[key]
    )


def check_connection(
    *, model: str, region: str, connection: BedrockConnection | None = None
) -> ConnectionCheck:
    """One minimal ConverseStream call (the operation a chat turn uses), with a FIXED answer.

    This is what "Test connection" runs, with the entered (possibly unsaved) credentials.
    The real first-run failures are told apart: no credentials, rejected credentials,
    access denied, model not enabled for the account, a base model id that needs an
    inference profile, and a region without the service. Exception text is never returned.
    """
    try:
        client = _client(region, connection)
        model_id = resolve_model_id(model, region)
        response = client.converse_stream(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": "Hi"}]}],
            inferenceConfig={"maxTokens": 5},
        )
        answer = ""
        for raw in response["stream"]:
            event, _stop = translate_stream_event(raw, model_id)
            if event is not None and event.type == "delta":
                answer += event.text or ""
            elif event is not None and event.type == "error":
                return _failed("throttled" if event.transient else "failed")
    except BedrockNotConfiguredError:
        return _failed("no_region")
    except (BotoCoreError, ClientError, ValueError) as exc:  # mapped to a fixed sentence
        logger.warning("Bedrock connection test failed: %s", type(exc).__name__)
        return _failed(bedrock_settings.classify_failure(exc))
    if not answer.strip():
        return _failed("failed")
    return ConnectionCheck(True, f"Connection successful - Model responded: '{answer[:50]}'")
