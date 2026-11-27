"""Exceptions shared by the provider facade and the backends (no imports beyond stdlib)."""

from __future__ import annotations


class AiError(Exception):
    """Base class for AI-layer errors."""


class ProviderDisabled(AiError):
    """The configured backend is ``null`` (or ``ai.enabled`` is false): no provider may be called."""


class DocumentTextBlocked(AiError):
    """Document page text would leave the environment while ``ai.allow_document_text`` is false."""


class BackendConfigError(AiError):
    """A backend is mis-configured (missing model id, endpoint, replay directory...)."""


class BackendError(AiError):
    """The backend failed to return a usable response (refusal, truncation, transport error)."""


class ReplayMissing(BackendError):
    """``file_replay`` has no recorded response for this request hash."""


class ProposalRejected(AiError):
    """The response is not a single JSON object valid against the request's schema (E.3)."""




class ModelCallForbidden(AiError):
    """A model call was attempted where none is allowed (batch runs, quarterly and valuation reruns; 5a)."""


class AiCallRefused(AiError):
    """The AI call is blocked by a once-only rule (V-AI-02 extract).

    ``existing`` is the stored reviewed extract / approved mapping to use instead.
    """

    rule_code: str = ""

    def __init__(self, message: str, *, existing: object = None) -> None:
        super().__init__(f"{self.rule_code}: {message}")
        self.existing = existing


class ExtractAlreadyExists(AiCallRefused):
    """V-AI-02: the file sha256 already has an extract, or the loan's reviewed extract needs --force --reason."""

    rule_code = "V-AI-02"


__all__ = [
    "AiCallRefused",
    "AiError",
    "ExtractAlreadyExists",
    "ModelCallForbidden",
    "BackendConfigError",
    "BackendError",
    "DocumentTextBlocked",
    "ProposalRejected",
    "ProviderDisabled",
    "ReplayMissing",
]
