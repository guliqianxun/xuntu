"""Domain errors: library code says what went wrong, main.py turns it into HTTP once.

Background threads and the agent catch `DomainError` instead of FastAPI's HTTPException,
so domain code does not depend on the web framework. `status` is the HTTP status the
single handler in main.py answers with.
"""

from __future__ import annotations


class DomainError(Exception):
    status = 400


class NotFound(DomainError):
    status = 404


class Conflict(DomainError):
    status = 409


class TooLarge(DomainError):
    status = 413


class Invalid(DomainError):
    status = 422


class Unavailable(DomainError):
    status = 503
