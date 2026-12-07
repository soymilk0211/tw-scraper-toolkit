"""Pagination iterators: page-number, next-link, and cursor strategies."""
from __future__ import annotations

from typing import Callable, Iterator, Optional, Sequence, TypeVar
from urllib.parse import urljoin, urlparse

T = TypeVar("T")
DEFAULT_MAX_PAGES = 1000  # 預設頁數上限，避免遠端無限產生下一頁；明確傳 max_pages=None 才不設限


def paginate_page_number(
    fetch_page: Callable[[int], tuple[Sequence[T], bool]],
    *,
    start_page: int = 1,
    max_pages: Optional[int] = DEFAULT_MAX_PAGES,
) -> Iterator[T]:
    """Iterate items across numbered pages (1, 2, 3, ...).

    Args:
        fetch_page: Callable taking `page: int` and returning `(items, has_more)`.
        start_page: First page index (default 1).
        max_pages: Optional hard cap on total pages fetched.
    """
    page = start_page
    fetched = 0
    while max_pages is None or fetched < max_pages:
        items, has_more = fetch_page(page)
        fetched += 1
        if not items:
            break
        yield from items
        if not has_more:
            break
        page += 1


def paginate_next_link(
    start_url: str,
    fetch_and_parse: Callable[[str], tuple[Sequence[T], Optional[str]]],
    *,
    max_pages: Optional[int] = DEFAULT_MAX_PAGES,
    same_origin: bool = True,
) -> Iterator[T]:
    """Iterate items by following `next_url` links returned from each page.

    Relative `next_url` values are resolved against the current page URL.
    Cycles (revisiting an already seen URL) stop iteration automatically.
    `same_origin=True`（預設）時，next 連結若指向其他網站會拋 ValueError，避免帶著授權標頭被導去第三方。
    """
    url: Optional[str] = start_url
    visited: set[str] = set()
    fetched = 0
    while url and (max_pages is None or fetched < max_pages):
        if url in visited:
            break
        visited.add(url)
        items, next_url = fetch_and_parse(url)
        fetched += 1
        yield from items
        url = urljoin(url, next_url) if next_url else None
        if url and same_origin and urlparse(url)[:2] != urlparse(start_url)[:2]:
            raise ValueError("下一頁連結指向其他網站，已中止；確定要跟隨請傳 same_origin=False。")


def paginate_cursor(
    fetch_page: Callable[[Optional[str]], tuple[Sequence[T], Optional[str]]],
    *,
    initial_cursor: Optional[str] = None,
    max_pages: Optional[int] = DEFAULT_MAX_PAGES,
) -> Iterator[T]:
    """Iterate items across cursor-paginated endpoints.

    Args:
        fetch_page: Callable taking `cursor: Optional[str]` and returning `(items, next_cursor)`.
        initial_cursor: Cursor for the first request (default None).
        max_pages: Optional hard cap on total pages fetched.
    """
    cursor = initial_cursor
    seen_cursors: set[str] = {initial_cursor} if initial_cursor else set()
    fetched = 0
    while max_pages is None or fetched < max_pages:
        items, next_cursor = fetch_page(cursor)
        fetched += 1
        yield from items
        if not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
