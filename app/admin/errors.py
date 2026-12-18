from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException, status

from app.db import ConditionFailedError, DatabaseError


class AdminResourceNotFound(Exception):
    """Raised when a requested record does not exist."""


class AdminConflict(Exception):
    """Raised when the current state of a record forbids the operation."""


class AdminInvalidInput(Exception):
    """Raised when a payload breaks a rule spanning several fields."""


@contextmanager
def http_errors() -> Iterator[None]:
    """Translate admin service errors into HTTP responses."""
    try:
        yield
    except AdminResourceNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AdminConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AdminInvalidInput as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except ConditionFailedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="concurrent_change") from exc
    except DatabaseError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="database_unavailable") from exc
