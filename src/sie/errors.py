"""Shared exception types and exit-code mapping."""

from __future__ import annotations


class SieError(Exception):
    """Base class for expected SIE errors."""

    exit_code = 1


class BusinessError(SieError):
    """A runtime/business rule failure (exit code 1)."""

    exit_code = 1


class ConfigError(SieError):
    """Invalid arguments or configuration (exit code 2)."""

    exit_code = 2


class MigrationError(BusinessError):
    """A migration failed to apply."""


class BudgetGateError(BusinessError):
    """The model budget gate is closed."""

    def __init__(self, reason: str, message: str | None = None) -> None:
        super().__init__(message or reason)
        self.reason = reason


class AdapterError(BusinessError):
    """A source adapter failed."""

    def __init__(self, message: str, *, code: str = "adapter_error", partial: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.partial = partial


class AdapterUnavailable(AdapterError):
    """The adapter cannot run because of missing configuration."""

    def __init__(self, message: str, *, code: str = "adapter_unavailable") -> None:
        super().__init__(message, code=code)
