"""scraper_toolkit: Polite Python web scraping, pagination, deduplication, and export toolkit."""
from scraper_toolkit.browser import DynamicFetcher, PlaywrightUnavailableError, is_playwright_available
from scraper_toolkit.dedup import deduplicate_rows, filter_new_rows, merge_incremental
from scraper_toolkit.exporters import ExportResult, export_csv, export_excel, export_google_sheets, to_csv_bytes
from scraper_toolkit.http_client import Disallowed, FetchError, FileCache, MemoryCache, PoliteClient
from scraper_toolkit.pagination import paginate_cursor, paginate_next_link, paginate_page_number

__all__ = [
    "Disallowed",
    "DynamicFetcher",
    "ExportResult",
    "FetchError",
    "FileCache",
    "MemoryCache",
    "PlaywrightUnavailableError",
    "PoliteClient",
    "deduplicate_rows",
    "export_csv",
    "export_excel",
    "export_google_sheets",
    "filter_new_rows",
    "is_playwright_available",
    "merge_incremental",
    "paginate_cursor",
    "paginate_next_link",
    "paginate_page_number",
    "to_csv_bytes",
]
