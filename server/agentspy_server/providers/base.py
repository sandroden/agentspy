"""Provider layer: isolates the LLM provider's wire protocol.

agentspy persists and renders an internal "neutral" model that is deliberately
derived from Anthropic's Messages API:

- the reconstructed response is a ``message`` with ``content`` made of typed
  blocks (``text``, ``thinking``, ``tool_use``, ``tool_result``, ``image``);
- the usage in the DB columns uses neutral names (``input_tokens``,
  ``output_tokens``, ``cache_read_tokens``, ``cache_write_tokens``).

An adapter for another provider (e.g. OpenAI Responses API) must TRANSLATE its
own wire format into this model at ingest time: for Anthropic the translation
is (almost) the identity, so the payloads already saved stay valid without a
migration. The raw request body stays persisted exactly as it went over the
wire — it is the educational material — while everything the rest of the system
*interprets* (round trip yes/no, analysis, response blocks, usage) goes through
this interface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class StreamCollector(ABC):
    """Reconstructs the model response from a byte stream (e.g. SSE).

    ``finalize()`` must return a dict in the neutral model:
    ``{"type": ..., "message": {..., "content": [blocks]}, "usage": {...},
    "stop_reason": ..., "events_count": {...}}`` plus an optional ``"error"``.
    ``usage`` may use the provider's wire names: the translation into the
    neutral names happens with ``ProviderAdapter.normalize_usage``.
    """

    @abstractmethod
    def feed(self, chunk: bytes) -> None: ...

    @abstractmethod
    def finalize(self) -> dict: ...


class ProviderAdapter(ABC):
    """Everything agentspy needs to know about a provider's protocol."""

    name: str = "?"

    # Plain substring every response that ran a server-side advisor carries (see
    # ``advisor_summary``): lets the store prefilter stored payloads without
    # parsing them. Empty = the provider has no such tool.
    advisor_hint: str = ""
    def normalize_request(self, body: dict) -> dict:
        """Display/correlation view; the original wire body is retained separately."""
        return body

    def prepare_record(self, record: dict, lookup) -> None:
        """Add interpreted data before correlation; implementations may resolve predecessors."""
        return None

    @abstractmethod
    def is_model_call(self, path: str, body: dict | None) -> bool:
        """True if the request is a real call to the model (round trip).

        The proxy forwards ANY request; only those for which this method
        answers True are correlated and persisted as a round trip (e.g. for
        Anthropic it excludes /v1/messages/count_tokens).
        """

    @abstractmethod
    def analyze_request(self, body: dict) -> dict:
        """Educational summary of the request: model, system, tools, messages."""

    def is_streaming_response(self, path: str, body: dict | None, status: int, content_type: str) -> bool:
        return "text/event-stream" in content_type.lower()

    @abstractmethod
    def stream_collector(self) -> StreamCollector:
        """New collector for a streaming response."""

    @abstractmethod
    def json_response_summary(self, body: dict) -> dict:
        """Extracts usage/stop_reason from a non-streaming JSON response.

        Returns a dict (possibly empty) to be merged into the round trip's
        ``response`` record.
        """

    @abstractmethod
    def normalize_usage(self, usage: dict) -> dict:
        """Translates the wire usage into the neutral names of the DB columns.

        Expected output keys (all optional): ``input_tokens``,
        ``output_tokens``, ``cache_read_tokens``, ``cache_write_tokens`` and —
        for providers exposing the cache TTL — its split
        ``cache_write_5m_tokens`` / ``cache_write_1h_tokens`` (absent or None
        if the tier is unknown: they must not be flattened to 0).
        """

    def advisor_summary(self, response: Any) -> dict | None:
        """Light record of the advisor call made INSIDE this round trip, or None.

        Some providers run server-side tools within one HTTP round trip; the
        advisor is the expensive one: a second model re-reads the whole
        transcript before the answer goes on. Its tokens are in no usage column
        (they describe the main model's context), so the lists would never see
        it. Concrete (returns None) so a provider without the notion can ignore
        the question. Expected keys: ``model``, ``calls``, ``input_tokens``,
        ``cache_read_tokens``, ``output_tokens``, ``result`` — ``"readable"``,
        ``"redacted"`` or None when the result block is missing — and
        ``snippet``, the opening of a readable advice ("" otherwise).
        """
        return None

    def stream_truncated(self, response: Any) -> dict | None:
        """What is known of a streamed response that ENDED before the message
        did, or None for a complete one (and for a non-streamed response).

        HTTP 200 and no error, yet the provider's end-of-message event never
        came: the stream was cut — by the client (Esc, a prompt sent while the
        model wrote), or by the network. Concrete (returns None) so a provider
        without the notion can ignore the question. Expected keys:
        ``closed_by`` (``"client"``, ``"upstream_error"``, or None when the
        proxy did not record who closed it) and ``blocks``, the types of the
        content blocks the stream had started.
        """
        return None
