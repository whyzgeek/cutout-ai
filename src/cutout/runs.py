"""Errors shared by the delegation lifecycle and the proxied tools."""


class RunRefused(RuntimeError):
    """A plugin tool run that didn't happen; the message goes back to the delegate."""


class UsageLimit(RuntimeError):
    """A provider's usage limit (R4.5): reported once with when it resets, never retried."""

    def __init__(self, message: str, resets: str = "unknown") -> None:
        super().__init__(message)
        self.resets = resets
