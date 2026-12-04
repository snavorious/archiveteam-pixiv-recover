"""Wayback Machine CDX API and raw id_ replay client."""

from __future__ import annotations

import gzip
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

CDX_API_URL = "https://web.archive.org/cdx/search/cdx"
WAYBACK_BASE_URL = "https://web.archive.org/web"
DEFAULT_USER_AGENT = (
    "archiveteam-pixiv-recover/0.1.0 "
    "(+https://github.com/snavorious/archiveteam-pixiv-recover)"
)

RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}


@dataclass(frozen=True)
class CdxRecord:
    """Single row from the Wayback Machine CDX index."""

    urlkey: str
    timestamp: str
    original: str
    mimetype: str
    statuscode: str
    digest: str
    length: int

    @property
    def wayback_id_url(self) -> str:
        """Direct raw replay URL (id_ omits Wayback toolbar and URL rewriting)."""
        return f"{WAYBACK_BASE_URL}/{self.timestamp}id_/{self.original}"

    @property
    def is_ok_or_revisit(self) -> bool:
        return self.statuscode in ("200", "-")

    @classmethod
    def from_row(cls, row: Sequence[str]) -> "CdxRecord":
        try:
            length = int(row[6])
        except (ValueError, IndexError):
            length = 0
        return cls(
            urlkey=row[0],
            timestamp=row[1],
            original=row[2],
            mimetype=row[3],
            statuscode=row[4],
            digest=row[5],
            length=length,
        )


@dataclass
class WaybackResponse:
    """HTTP response from Wayback Machine replay (HEAD or GET)."""

    status: int
    url: str
    headers: Dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def header(self, name: str) -> Optional[str]:
        return self.headers.get(name.lower())

    @property
    def content_type(self) -> Optional[str]:
        return self.header("content-type")

    @property
    def memento_datetime(self) -> Optional[str]:
        return self.header("memento-datetime")

    @property
    def x_archive_src(self) -> Optional[str]:
        return self.header("x-archive-src")

    @property
    def archive_item(self) -> Optional[str]:
        src = self.x_archive_src
        if not src:
            return None
        return src.split("/", 1)[0]

    @property
    def archive_item_url(self) -> Optional[str]:
        item = self.archive_item
        if not item:
            return None
        return f"https://archive.org/details/{item}"

    @property
    def is_archiveteam_pixiv(self) -> bool:
        item = self.archive_item
        return bool(item and item.startswith("archiveteam_pixiv"))


class WaybackClient:
    """Polite stdlib HTTP client for Wayback Machine CDX and replay requests."""

    def __init__(
        self,
        *,
        delay: float = 1.0,
        timeout: float = 30.0,
        retries: int = 3,
        backoff: float = 2.0,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.delay = max(0.0, delay)
        self.timeout = timeout
        self.retries = max(0, retries)
        self.backoff = max(1.0, backoff)
        self.user_agent = user_agent
        self._last_wayback_req: float = 0.0

    def _pace(self, is_wayback: bool) -> None:
        if not is_wayback or self.delay <= 0:
            return
        now = time.monotonic()
        elapsed = now - self._last_wayback_req
        if self._last_wayback_req > 0 and elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_wayback_req = time.monotonic()

    def _request(
        self,
        url: str,
        *,
        method: str = "GET",
        extra_headers: Optional[Dict[str, str]] = None,
        is_wayback: bool = True,
    ) -> WaybackResponse:
        headers = {
            "User-Agent": self.user_agent,
            "Accept-Encoding": "identity",
        }
        if extra_headers:
            headers.update(extra_headers)

        last_exc: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            self._pace(is_wayback)
            req = urllib.request.Request(url, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw_headers = {k.lower(): v for k, v in resp.headers.items()}
                    body = b"" if method == "HEAD" else resp.read()
                    if (
                        body
                        and raw_headers.get("content-encoding", "").lower() == "gzip"
                    ):
                        body = gzip.decompress(body)
                    return WaybackResponse(
                        status=resp.status,
                        url=resp.geturl(),
                        headers=raw_headers,
                        body=body,
                    )
            except urllib.error.HTTPError as e:
                raw_headers = {k.lower(): v for k, v in e.headers.items()} if e.headers else {}
                if e.code in RETRYABLE_HTTP_CODES and attempt < self.retries:
                    sleep_for = self.backoff ** (attempt + 1)
                    if e.code == 429:
                        sleep_for = max(sleep_for, 5.0 * (attempt + 1))
                    retry_after = raw_headers.get("retry-after")
                    if retry_after and retry_after.isdigit():
                        sleep_for = max(sleep_for, float(retry_after))
                    time.sleep(sleep_for)
                    last_exc = e
                    continue
                body = b""
                if method != "HEAD":
                    try:
                        body = e.read()
                    except Exception:
                        body = b""
                return WaybackResponse(
                    status=e.code,
                    url=url,
                    headers=raw_headers,
                    body=body,
                )
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last_exc = e
                if attempt < self.retries:
                    time.sleep(self.backoff ** (attempt + 1))
                    continue
                raise

        assert last_exc is not None
        raise last_exc

    def cdx_search(
        self,
        url: str,
        *,
        match_type: str = "exact",
        limit: Optional[int] = None,
        filters: Optional[Sequence[str]] = None,
        from_ts: Optional[str] = None,
        to_ts: Optional[str] = None,
        collapse: Optional[str] = None,
    ) -> List[CdxRecord]:
        """Query the Wayback CDX index and return parsed CdxRecord entries."""
        params: List[Tuple[str, str]] = [
            ("url", url),
            ("output", "json"),
        ]
        if match_type and match_type != "exact":
            params.append(("matchType", match_type))
        if limit is not None:
            params.append(("limit", str(limit)))
        if from_ts:
            params.append(("from", from_ts))
        if to_ts:
            params.append(("to", to_ts))
        if collapse:
            params.append(("collapse", collapse))
        if filters:
            for flt in filters:
                params.append(("filter", flt))

        query_url = f"{CDX_API_URL}?{urllib.parse.urlencode(params)}"
        resp = self._request(query_url, method="GET", is_wayback=True)
        if resp.status != 200 or not resp.body.strip():
            return []
        try:
            data = json.loads(resp.body.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return []
        if not isinstance(data, list) or len(data) <= 1:
            return []
        return [CdxRecord.from_row(row) for row in data[1:] if len(row) >= 7]

    def head_capture(self, timestamp: str, original_url: str) -> WaybackResponse:
        replay_url = f"{WAYBACK_BASE_URL}/{timestamp}id_/{original_url}"
        return self._request(replay_url, method="HEAD", is_wayback=True)

    def fetch_capture(self, timestamp: str, original_url: str) -> WaybackResponse:
        replay_url = f"{WAYBACK_BASE_URL}/{timestamp}id_/{original_url}"
        return self._request(replay_url, method="GET", is_wayback=True)

    def head_live(self, url: str, *, referer: Optional[str] = None) -> WaybackResponse:
        extra = {"Referer": referer} if referer else None
        return self._request(url, method="HEAD", extra_headers=extra, is_wayback=False)

    def fetch_live(self, url: str, *, referer: Optional[str] = None) -> WaybackResponse:
        extra = {"Referer": referer} if referer else None
        return self._request(url, method="GET", extra_headers=extra, is_wayback=False)
