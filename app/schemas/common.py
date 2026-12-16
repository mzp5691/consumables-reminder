"""通用 schema：统一分页结果等。"""
from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    """统一分页结构。"""

    total: int = 0
    page: int = 1
    size: int = 20
    items: list[T] = []
