"""Shared search and pagination contract for admin lists."""

from typing import Annotated, Generic, TypeVar

from fastapi import Query
from pydantic import BaseModel

T = TypeVar("T")


class PageParams:
    def __init__(
        self,
        q: Annotated[str, Query(max_length=200)] = "",
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    ):
        self.q = q.strip()
        self.page = page
        self.page_size = page_size


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int
    total_pages: int


def matches(q: str, *values: object) -> bool:
    term = q.strip().casefold()
    return not term or any(
        term in str(value).casefold() for value in values if value is not None
    )


def paginate(items: list[T], params: PageParams) -> dict:
    size = params.page_size
    start = (params.page - 1) * size
    return {
        "items": items[start : start + size],
        "total": len(items),
        "page": params.page,
        "page_size": size,
        "total_pages": (len(items) + size - 1) // size,
    }
