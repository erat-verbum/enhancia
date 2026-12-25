"""Domain errors mapped to HTTP status codes by the API."""
from __future__ import annotations


class DomainError(Exception):
    pass


class NotFoundError(DomainError):
    pass


class ConflictError(DomainError):
    pass
