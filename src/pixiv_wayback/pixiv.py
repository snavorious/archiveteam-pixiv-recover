"""Pixiv URL/ID parsing and metadata extraction helpers."""

from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

ARTWORK_URL_PATTERNS = [
    re.compile(r"^\s*(\d+)\s*$"),
    re.compile(r"pixiv\.net/(?:[a-z]{2}/)?artworks/(\d+)"),
    re.compile(r"pixiv\.net/member_illust\.php\?[^#\s]*\billust_id=(\d+)"),
    re.compile(r"pixiv\.net/i/(\d+)"),
    re.compile(r"pximg\.net/[^#\s]*/(\d+)_(?:p\d+|ugoira\d+|master|square|custom)"),
]

PRELOAD_META_PATTERNS = [
    re.compile(
        r'<meta\s+[^>]*name=["\']preload-data["\'][^>]*content=\'([^\']+)\'',
        re.IGNORECASE,
    ),
    re.compile(
        r'<meta\s+[^>]*name=["\']preload-data["\'][^>]*content="([^"]+)"',
        re.IGNORECASE,
    ),
    re.compile(
        r'<meta\s+[^>]*id=["\']meta-preload-data["\'][^>]*content=\'([^\']+)\'',
        re.IGNORECASE,
    ),
    re.compile(
        r'<meta\s+[^>]*id=["\']meta-preload-data["\'][^>]*content="([^"]+)"',
        re.IGNORECASE,
    ),
]

PXIMG_ORIGINAL_RE = re.compile(
    r"^(https?://i\.pximg\.net/img-original/img/\d{4}/\d{2}/\d{2}/\d{2}/\d{2}/\d{2}/)(\d+)_p(\d+)(\.[a-z0-9]+)$",
    re.IGNORECASE,
)

PXIMG_UGOIRA_ORIGINAL_RE = re.compile(
    r"^https?://i\.pximg\.net/img-original/img/(\d{4}/\d{2}/\d{2}/\d{2}/\d{2}/\d{2})/(\d+)_ugoira(\d+)(\.[a-z0-9]+)$",
    re.IGNORECASE,
)

PXIMG_MASTER_RE = re.compile(
    r"https?://i\.pximg\.net/(?:c/[^/]+/)?(?:img-master|custom-thumb)/img/(\d{4}/\d{2}/\d{2}/\d{2}/\d{2}/\d{2})/(\d+)_p(\d+)_(?:master|square|custom)1200\.jpg",
    re.IGNORECASE,
)

PXIMG_ANY_ILLUST_RE = re.compile(
    r"https?://i\.pximg\.net/[A-Za-z0-9_./-]+",
    re.IGNORECASE,
)

UPLOAD_TIMESTAMP_RE = re.compile(r"^\d{4}/\d{2}/\d{2}/\d{2}/\d{2}/\d{2}$")

SIZE_PRIORITY = ("original", "regular", "small", "thumb", "thumb_mini", "mini")
COMMON_EXTENSIONS = (".jpg", ".png", ".gif", ".webp")


@dataclass
class PageCandidate:
    """Candidate image URLs for a single page of a Pixiv artwork."""

    page_index: int
    urls: Dict[str, str] = field(default_factory=dict)
    width: Optional[int] = None
    height: Optional[int] = None
    candidate_originals: List[str] = field(default_factory=list)

    def ordered_candidates(self, include_fallbacks: bool = False) -> List[Tuple[str, str]]:
        """Return ordered list of (variant_name, url) tuples to try."""
        out: List[Tuple[str, str]] = []
        seen: set[str] = set()

        def add(variant: str, url: Optional[str]) -> None:
            if url and url not in seen:
                seen.add(url)
                out.append((variant, url))

        add("original", self.urls.get("original"))
        for extra_orig in self.candidate_originals:
            add("original", extra_orig)

        if include_fallbacks:
            for key in SIZE_PRIORITY[1:]:
                add(key, self.urls.get(key))
        return out


@dataclass
class ArtworkMetadata:
    """Metadata reconstructed from archived (or live) Pixiv responses."""

    illust_id: str
    title: Optional[str] = None
    description: Optional[str] = None
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    user_account: Optional[str] = None
    create_date: Optional[str] = None
    upload_date: Optional[str] = None
    illust_type: Optional[int] = None  # 0=illust, 1=manga, 2=ugoira
    page_count: Optional[int] = None
    tags: List[str] = field(default_factory=list)
    pages: List[PageCandidate] = field(default_factory=list)
    ugoira_original_src: Optional[str] = None
    ugoira_src: Optional[str] = None
    ugoira_frames: Optional[List[Dict[str, Any]]] = None
    sources: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "illust_id": self.illust_id,
            "title": self.title,
            "description": self.description,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "user_account": self.user_account,
            "create_date": self.create_date,
            "upload_date": self.upload_date,
            "illust_type": self.illust_type,
            "page_count": self.page_count,
            "tags": self.tags,
            "pages": [
                {
                    "page_index": p.page_index,
                    "width": p.width,
                    "height": p.height,
                    "urls": p.urls,
                    "candidate_originals": p.candidate_originals,
                }
                for p in self.pages
            ],
            "ugoira_original_src": self.ugoira_original_src,
            "ugoira_src": self.ugoira_src,
            "ugoira_frames_count": len(self.ugoira_frames) if self.ugoira_frames else None,
            "sources": self.sources,
        }


def parse_artwork_id(value: str) -> str:
    """Extract numeric Pixiv artwork ID from a bare ID or Pixiv/pximg URL."""
    text = value.strip()
    for pat in ARTWORK_URL_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(1)
    raise ValueError(f"Could not extract a Pixiv artwork ID from: {value!r}")


def parse_upload_timestamp(value: str) -> str:
    """Normalize an upload timestamp into 'YYYY/MM/DD/HH/MM/SS'."""
    cleaned = value.strip()
    if UPLOAD_TIMESTAMP_RE.match(cleaned):
        return cleaned
    # Accept ISO-like formats such as 2020-11-23T09:00:31 or 2020-11-23 09:00:31
    m = re.match(
        r"^(\d{4})[-/](\d{2})[-/](\d{2})[T\s](\d{2}):(\d{2}):(\d{2})$",
        cleaned,
    )
    if m:
        return "/".join(m.groups())
    raise ValueError(
        f"Invalid upload timestamp {value!r}. Expected 'YYYY/MM/DD/HH/MM/SS' "
        "or 'YYYY-MM-DD HH:MM:SS' (JST)."
    )


def extract_preload_data(html_text: str, illust_id: str) -> Optional[Dict[str, Any]]:
    """Extract the `illust[illust_id]` dict from Pixiv's meta-preload-data tag."""
    for pat in PRELOAD_META_PATTERNS:
        m = pat.search(html_text)
        if not m:
            continue
        raw = html_lib.unescape(m.group(1))
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        illust_map = payload.get("illust")
        if isinstance(illust_map, dict):
            if str(illust_id) in illust_map and isinstance(illust_map[str(illust_id)], dict):
                return illust_map[str(illust_id)]
            # Fallback to single entry if key differs slightly
            for v in illust_map.values():
                if isinstance(v, dict) and str(v.get("id", "")) == str(illust_id):
                    return v
    return None


def populate_metadata_from_illust_body(
    meta: ArtworkMetadata, body: Dict[str, Any]
) -> None:
    """Populate ArtworkMetadata fields from either preload-data or /ajax/illust/{id} body."""
    meta.title = meta.title or body.get("illustTitle") or body.get("title")
    meta.description = meta.description or body.get("illustComment") or body.get("description")
    if body.get("userId") is not None and meta.user_id is None:
        meta.user_id = str(body["userId"])
    meta.user_name = meta.user_name or body.get("userName")
    meta.user_account = meta.user_account or body.get("userAccount")
    meta.create_date = meta.create_date or body.get("createDate")
    meta.upload_date = meta.upload_date or body.get("uploadDate")
    if body.get("illustType") is not None and meta.illust_type is None:
        try:
            meta.illust_type = int(body["illustType"])
        except (ValueError, TypeError):
            pass
    if body.get("pageCount") is not None and meta.page_count is None:
        try:
            meta.page_count = int(body["pageCount"])
        except (ValueError, TypeError):
            pass

    if not meta.tags:
        tags_obj = body.get("tags")
        if isinstance(tags_obj, dict) and isinstance(tags_obj.get("tags"), list):
            meta.tags = [
                str(t["tag"])
                for t in tags_obj["tags"]
                if isinstance(t, dict) and t.get("tag")
            ]
        elif isinstance(tags_obj, list):
            meta.tags = [str(t) for t in tags_obj if isinstance(t, str)]

    urls = body.get("urls")
    if isinstance(urls, dict) and urls and not meta.pages:
        p0_urls = {k: v for k, v in urls.items() if isinstance(v, str) and v}
        if p0_urls:
            page0 = PageCandidate(
                page_index=0,
                urls=p0_urls,
                width=body.get("width") if isinstance(body.get("width"), int) else None,
                height=body.get("height") if isinstance(body.get("height"), int) else None,
            )
            meta.pages = [page0]
            # If pageCount > 1 and we don't yet have /pages JSON, synthesize remaining pages
            if meta.page_count and meta.page_count > 1 and p0_urls.get("original"):
                meta.pages.extend(
                    synthesize_pages_from_p0(p0_urls["original"], meta.page_count)[1:]
                )
            # For ugoira (illustType == 2), derive img-zip-ugoira URLs from _ugoira0 URL
            if p0_urls.get("original"):
                orig_zip, sample_zip = derive_ugoira_zip_urls(p0_urls["original"])
                if orig_zip and not meta.ugoira_original_src:
                    meta.ugoira_original_src = orig_zip
                if sample_zip and not meta.ugoira_src:
                    meta.ugoira_src = sample_zip


def derive_ugoira_zip_urls(ugoira0_url: str) -> Tuple[Optional[str], Optional[str]]:
    """Derive (original_1920x1080_zip, sample_600x600_zip) from an _ugoira0 URL."""
    m = PXIMG_UGOIRA_ORIGINAL_RE.match(ugoira0_url)
    if not m:
        return None, None
    ts_path, illust_id, _frame, _ext = m.groups()
    base = f"https://i.pximg.net/img-zip-ugoira/img/{ts_path}/{illust_id}"
    return f"{base}_ugoira1920x1080.zip", f"{base}_ugoira600x600.zip"


def populate_pages_from_ajax_pages(
    meta: ArtworkMetadata, payload: Dict[str, Any]
) -> bool:
    """Populate PageCandidates from /ajax/illust/{id}/pages JSON response."""
    body = payload.get("body")
    if payload.get("error") or not isinstance(body, list) or not body:
        return False

    pages: List[PageCandidate] = []
    for idx, entry in enumerate(body):
        if not isinstance(entry, dict):
            continue
        urls = entry.get("urls")
        if not isinstance(urls, dict):
            continue
        clean_urls = {k: v for k, v in urls.items() if isinstance(v, str) and v}
        if not clean_urls:
            continue
        pages.append(
            PageCandidate(
                page_index=idx,
                urls=clean_urls,
                width=entry.get("width") if isinstance(entry.get("width"), int) else None,
                height=entry.get("height") if isinstance(entry.get("height"), int) else None,
            )
        )

    if pages:
        meta.pages = pages
        meta.page_count = len(pages)
        return True
    return False


def synthesize_pages_from_p0(p0_original_url: str, page_count: int) -> List[PageCandidate]:
    """Synthesize page 0..page_count-1 candidates from a p0 img-original URL."""
    m = PXIMG_ORIGINAL_RE.match(p0_original_url)
    if not m:
        return [PageCandidate(page_index=0, urls={"original": p0_original_url})]

    prefix, illust_id, _pnum, ext = m.groups()
    pages: List[PageCandidate] = []
    for idx in range(max(1, page_count)):
        primary = f"{prefix}{illust_id}_p{idx}{ext}"
        alts = [
            f"{prefix}{illust_id}_p{idx}{alt_ext}"
            for alt_ext in COMMON_EXTENSIONS
            if alt_ext.lower() != ext.lower()
        ]
        pages.append(
            PageCandidate(
                page_index=idx,
                urls={"original": primary},
                candidate_originals=alts if idx > 0 else [],
            )
        )
    return pages


def build_pages_from_upload_timestamp(
    illust_id: str, upload_ts: str, page_count: int = 1
) -> List[PageCandidate]:
    """Build candidate original URLs from a known JST upload timestamp."""
    norm_ts = parse_upload_timestamp(upload_ts)
    pages: List[PageCandidate] = []
    for idx in range(max(1, page_count)):
        candidates = [
            f"https://i.pximg.net/img-original/img/{norm_ts}/{illust_id}_p{idx}{ext}"
            for ext in COMMON_EXTENSIONS
        ]
        pages.append(
            PageCandidate(
                page_index=idx,
                urls={
                    "regular": f"https://i.pximg.net/img-master/img/{norm_ts}/{illust_id}_p{idx}_master1200.jpg",
                },
                candidate_originals=candidates,
            )
        )
    return pages


def extract_pximg_candidates_from_html(
    html_text: str, illust_id: str
) -> List[PageCandidate]:
    """Fallback regex extraction of pximg URLs from legacy Pixiv HTML pages."""
    found_urls = PXIMG_ANY_ILLUST_RE.findall(html_text)
    by_page: Dict[int, PageCandidate] = {}

    for raw_url in found_urls:
        url = raw_url.rstrip("\\\"',);]")
        if f"/{illust_id}_" not in url:
            continue

        m_orig = PXIMG_ORIGINAL_RE.match(url)
        if m_orig and m_orig.group(2) == str(illust_id):
            idx = int(m_orig.group(3))
            pc = by_page.setdefault(idx, PageCandidate(page_index=idx))
            pc.urls.setdefault("original", url)
            continue

        m_master = PXIMG_MASTER_RE.search(url)
        if m_master and m_master.group(2) == str(illust_id):
            ts_path, _, p_str = m_master.groups()
            idx = int(p_str)
            pc = by_page.setdefault(idx, PageCandidate(page_index=idx))
            if "/img-master/" in url and "/c/" not in url:
                pc.urls.setdefault("regular", url)
            elif "/c/540x540" in url:
                pc.urls.setdefault("small", url)
            else:
                pc.urls.setdefault("thumb", url)
            for ext in COMMON_EXTENSIONS:
                orig = f"https://i.pximg.net/img-original/img/{ts_path}/{illust_id}_p{idx}{ext}"
                if orig not in pc.candidate_originals:
                    pc.candidate_originals.append(orig)

    return [by_page[k] for k in sorted(by_page)]


def is_valid_binary_asset(data: bytes, expected_kind: str = "image") -> bool:
    """Verify downloaded bytes look like an actual image or zip rather than an HTML error page."""
    if not data or len(data) < 12:
        return False
    if expected_kind == "zip":
        return data.startswith(b"PK\x03\x04")
    # JPEG, PNG, GIF, WebP, BMP
    if data.startswith(b"\xff\xd8\xff"):
        return True
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if data.startswith((b"GIF87a", b"GIF89a")):
        return True
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return True
    if data.startswith(b"BM"):
        return True
    return False
