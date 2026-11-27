"""Small exception hierarchy shared by the core library."""

from __future__ import annotations


class ForumError(Exception):
    """Base class for expected, user-facing errors."""


class ValidationError(ForumError):
    """An external object (event, filter list, address) is malformed."""

    def __init__(self, message: str, code: str = "invalid") -> None:
        super().__init__(message)
        self.code = code


class LockedError(ForumError):
    """The private key is not in memory (locked or timed out)."""


class IdentityExistsError(ForumError):
    """A keystore already exists in this data directory."""


class StorageError(ForumError):
    """A storage-level operation failed."""
