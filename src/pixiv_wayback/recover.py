"""High-level Pixiv artwork recovery from archiveteam_pixiv / Wayback Machine."""

from __future__ import annotations

import hashlib
import json
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .pixiv import (
    ArtworkMetadata,
    build_pages_from_upload_timestamp,
    extract_preload_data,
    extract_pximg_candidates_from_html,
    is_valid_binary_asset,
    parse_artwork_id,
    populate_metadata_from_illust_body,
    populate_pages_from_ajax_pages,
)
from .wayback import CdxRecord, WaybackClient, WaybackResponse

PIXIV_REFERER = "https://www.pixiv.net/"


@dataclass
class RecoveredAsset:
    """Result for a single image page or ugoira archive."""

    page_index: Optional[int]
    kind: str  # "image" or "ugoira_zip"
    variant: str  # "original", "regular", "small", "thumb", "ugoira_original", etc.
    original_url: str
    found: bool
    timestamp: Optional[str] = None
    wayback_url: Optional[str] = None
    content_type: Optional[str] = None
    x_archive_src: Optional[str] = None
    archive_item: Optional[str] = None
    archive_item_url: Optional[str] = None
    is_archiveteam_pixiv: bool = False
    saved_path: Optional[str] = None
    size_bytes: Optional[int] = None
    sha256: Optional[str] = None
    live_cdn_status: Optional[int] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "page_index": self.page_index,
            "kind": self.kind,
            "variant": self.variant,
            "original_url": self.original_url,
            "found": self.found,
            "timestamp": self.timestamp,
            "wayback_url": self.wayback_url,
            "content_type": self.content_type,
            "x_archive_src": self.x_archive_src,
            "archive_item": self.archive_item,
            "archive_item_url": self.archive_item_url,
            "is_archiveteam_pixiv": self.is_archiveteam_pixiv,
            "saved_path": self.saved_path,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "live_cdn_status": self.live_cdn_status,
            "error": self.error,
        }


@dataclass
class RecoveryResult:
    """Complete check/recovery report for one Pixiv artwork."""

    illust_id: str
    artwork_url: str
    metadata: ArtworkMetadata
    assets: List[RecoveredAsset] = field(default_factory=list)
    live_api_status: Optional[int] = None
    comments_count: Optional[int] = None
    metadata_path: Optional[str] = None
    comments_path: Optional[str] = None
    warnings: List[str] = field(default_factory=list)

    @property
    def found_any(self) -> bool:
        return any(a.found for a in self.assets)

    @property
    def found_all_originals(self) -> bool:
        if not self.assets:
            return False
        return all(
            a.found and a.variant in ("original", "ugoira_original")
            for a in self.assets
        )

    @property
    def any_archiveteam_pixiv(self) -> bool:
        return any(a.found and a.is_archiveteam_pixiv for a in self.assets)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "illust_id": self.illust_id,
            "artwork_url": self.artwork_url,
            "found_any": self.found_any,
            "found_all_originals": self.found_all_originals,
            "any_archiveteam_pixiv": self.any_archiveteam_pixiv,
            "live_api_status": self.live_api_status,
            "metadata": self.metadata.to_dict(),
            "assets": [a.to_dict() for a in self.assets],
            "comments_count": self.comments_count,
            "metadata_path": self.metadata_path,
            "comments_path": self.comments_path,
            "warnings": self.warnings,
        }


def _rank_cdx_records(records: List[CdxRecord], *, prefer_image: bool = False) -> List[CdxRecord]:
    """Sort usable CDX records so the most reliable capture comes first."""
    usable = [r for r in records if r.is_ok_or_revisit]

    def sort_key(r: CdxRecord) -> Tuple[int, int, int, str]:
        is_200 = 1 if r.statuscode == "200" else 0
        is_good_mime = 1
        if prefer_image:
            is_good_mime = 1 if r.mimetype.startswith(("image/", "application/zip")) else 0
        # Prefer captures from the archiveteam_pixiv window (2022-12 through 2023-10)
        in_at_window = 1 if "20221201" <= r.timestamp[:8] <= "20231031" else 0
        return (is_200, is_good_mime, in_at_window, r.timestamp)

    return sorted(usable, key=sort_key, reverse=True)


def _filename_from_url(url: str, fallback: str) -> str:
    parsed = urllib.parse.urlparse(url)
    name = Path(parsed.path).name
    return name if name else fallback


class PixivWaybackRecoverer:
    """Orchestrates metadata discovery and asset recovery from Wayback / archiveteam_pixiv."""

    def __init__(self, client: Optional[WaybackClient] = None) -> None:
        self.client = client or WaybackClient()

    def _cdx_search_usable(self, url: str, *, limit: int = 15) -> List[CdxRecord]:
        """Query exact CDX for HTTP 200 captures first, falling back to unfiltered for revisits."""
        records = self.client.cdx_search(
            url,
            match_type="exact",
            limit=limit,
            filters=["statuscode:200"],
        )
        if records:
            return records
        return self.client.cdx_search(url, match_type="exact", limit=limit)

    def _record_source(
        self, meta: ArtworkMetadata, kind: str, record: CdxRecord, resp: WaybackResponse
    ) -> None:
        meta.sources.append(
            {
                "kind": kind,
                "timestamp": record.timestamp,
                "original": record.original,
                "wayback_url": record.wayback_id_url,
                "x_archive_src": resp.x_archive_src,
                "archive_item": resp.archive_item,
                "is_archiveteam_pixiv": resp.is_archiveteam_pixiv,
            }
        )

    def discover_metadata(
        self,
        illust_id: str,
        *,
        allow_live_metadata: bool = True,
        upload_timestamp: Optional[str] = None,
        page_count_hint: int = 1,
        fetch_html_metadata: bool = True,
    ) -> Tuple[ArtworkMetadata, List[str]]:
        """Reconstruct Pixiv artwork metadata and image URLs from Wayback captures."""
        meta = ArtworkMetadata(illust_id=illust_id)
        warnings: List[str] = []

        # 1. Try archived /ajax/illust/{id}/pages (exact lookups are ~80x faster than prefix on CDX)
        for pages_url in (
            f"pixiv.net/ajax/illust/{illust_id}/pages?lang=en",
            f"pixiv.net/ajax/illust/{illust_id}/pages?lang=ja",
            f"pixiv.net/ajax/illust/{illust_id}/pages",
        ):
            pages_records = self._cdx_search_usable(pages_url, limit=10)
            found_pages = False
            for rec in _rank_cdx_records(pages_records):
                resp = self.client.fetch_capture(rec.timestamp, rec.original)
                if resp.status != 200 or not resp.body:
                    continue
                try:
                    payload = json.loads(resp.body.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(payload, dict) and populate_pages_from_ajax_pages(meta, payload):
                    self._record_source(meta, "wayback_ajax_pages", rec, resp)
                    found_pages = True
                    break
            if found_pages:
                break

        # 2. Try archived HTML pages (/en/artworks/{id}, /artworks/{id}) for rich metadata
        #    (and p0 URLs if /pages wasn't archived, e.g. R-18 works)
        if fetch_html_metadata or not meta.pages:
            for path in (f"pixiv.net/en/artworks/{illust_id}", f"pixiv.net/artworks/{illust_id}"):
                html_records = self._cdx_search_usable(path, limit=15)
                found_html = False
                for rec in _rank_cdx_records(html_records):
                    resp = self.client.fetch_capture(rec.timestamp, rec.original)
                    if resp.status != 200 or not resp.body:
                        continue
                    text = resp.body.decode("utf-8", errors="replace")
                    preload = extract_preload_data(text, illust_id)
                    if preload:
                        populate_metadata_from_illust_body(meta, preload)
                        self._record_source(meta, "wayback_artwork_html", rec, resp)
                        found_html = True
                        break
                    if not meta.pages:
                        legacy_pages = extract_pximg_candidates_from_html(text, illust_id)
                        if legacy_pages:
                            meta.pages = legacy_pages
                            self._record_source(meta, "wayback_artwork_html_regex", rec, resp)
                            found_html = True
                            break
                if found_html:
                    break

        # 3. Try archived /ajax/illust/{id} (exact) if still missing metadata or pages
        if not meta.pages or meta.title is None:
            ajax_records = self._cdx_search_usable(f"pixiv.net/ajax/illust/{illust_id}", limit=10)
            for rec in _rank_cdx_records(ajax_records):
                resp = self.client.fetch_capture(rec.timestamp, rec.original)
                if resp.status != 200 or not resp.body:
                    continue
                try:
                    payload = json.loads(resp.body.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if (
                    isinstance(payload, dict)
                    and not payload.get("error")
                    and isinstance(payload.get("body"), dict)
                ):
                    populate_metadata_from_illust_body(meta, payload["body"])
                    self._record_source(meta, "wayback_ajax_illust", rec, resp)
                    break

        # 4. Legacy pre-2020 member_illust.php fallback if still no pages
        if not meta.pages:
            legacy_records = self._cdx_search_usable(
                f"pixiv.net/member_illust.php?mode=medium&illust_id={illust_id}",
                limit=10,
            )
            for rec in _rank_cdx_records(legacy_records):
                resp = self.client.fetch_capture(rec.timestamp, rec.original)
                if resp.status != 200 or not resp.body:
                    continue
                text = resp.body.decode("utf-8", errors="replace")
                preload = extract_preload_data(text, illust_id)
                if preload:
                    populate_metadata_from_illust_body(meta, preload)
                    self._record_source(meta, "wayback_member_illust", rec, resp)
                    break
                legacy_pages = extract_pximg_candidates_from_html(text, illust_id)
                if legacy_pages:
                    meta.pages = legacy_pages
                    self._record_source(meta, "wayback_member_illust_regex", rec, resp)
                    break

        # 5. If ugoira (illustType == 2), also check archived ugoira_meta (exact lookups)
        if meta.illust_type == 2:
            for ugoira_url in (
                f"pixiv.net/ajax/illust/{illust_id}/ugoira_meta?lang=en",
                f"pixiv.net/ajax/illust/{illust_id}/ugoira_meta?lang=ja",
                f"pixiv.net/ajax/illust/{illust_id}/ugoira_meta",
            ):
                ugoira_records = self._cdx_search_usable(ugoira_url, limit=10)
                found_ugoira = False
                for rec in _rank_cdx_records(ugoira_records):
                    resp = self.client.fetch_capture(rec.timestamp, rec.original)
                    if resp.status != 200 or not resp.body:
                        continue
                    try:
                        payload = json.loads(resp.body.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        continue
                    body = payload.get("body") if isinstance(payload, dict) else None
                    if isinstance(body, dict) and not payload.get("error"):
                        meta.ugoira_original_src = body.get("originalSrc")
                        meta.ugoira_src = body.get("src")
                        if isinstance(body.get("frames"), list):
                            meta.ugoira_frames = body["frames"]
                        self._record_source(meta, "wayback_ugoira_meta", rec, resp)
                        found_ugoira = True
                        break
                if found_ugoira:
                    break

        # 6. Manual upload timestamp fallback (if user supplied JST timestamp)
        if not meta.pages and upload_timestamp:
            meta.pages = build_pages_from_upload_timestamp(
                illust_id, upload_timestamp, page_count=page_count_hint
            )
            meta.sources.append(
                {"kind": "manual_upload_timestamp", "upload_timestamp": upload_timestamp}
            )

        # 7. Optional live Pixiv metadata fallback (only when Wayback had no metadata at all)
        if not meta.pages and allow_live_metadata:
            live_pages = self.client.fetch_live(
                f"https://www.pixiv.net/ajax/illust/{illust_id}/pages",
                referer=PIXIV_REFERER,
            )
            if live_pages.status == 200 and live_pages.body:
                try:
                    payload = json.loads(live_pages.body.decode("utf-8", errors="replace"))
                    if isinstance(payload, dict) and populate_pages_from_ajax_pages(meta, payload):
                        meta.sources.append(
                            {
                                "kind": "live_pixiv_ajax_pages",
                                "original": live_pages.url,
                            }
                        )
                        warnings.append(
                            "No artwork metadata was archived on Wayback; "
                            "resolved image URLs from live Pixiv API."
                        )
                except json.JSONDecodeError:
                    pass

            if not meta.pages:
                live_illust = self.client.fetch_live(
                    f"https://www.pixiv.net/ajax/illust/{illust_id}",
                    referer=PIXIV_REFERER,
                )
                if live_illust.status == 200 and live_illust.body:
                    try:
                        payload = json.loads(live_illust.body.decode("utf-8", errors="replace"))
                        if (
                            isinstance(payload, dict)
                            and not payload.get("error")
                            and isinstance(payload.get("body"), dict)
                        ):
                            populate_metadata_from_illust_body(meta, payload["body"])
                            meta.sources.append(
                                {
                                    "kind": "live_pixiv_ajax_illust",
                                    "original": live_illust.url,
                                }
                            )
                            warnings.append(
                                "No artwork metadata was archived on Wayback; "
                                "resolved image URLs from live Pixiv API."
                            )
                    except json.JSONDecodeError:
                        pass

        if not meta.pages and not meta.ugoira_original_src and not meta.ugoira_src:
            warnings.append(
                f"No archived metadata found for artwork {illust_id}. "
                "If you know the JST upload timestamp (e.g. from Danbooru or SauceNAO), "
                "pass --upload-time YYYY/MM/DD/HH/MM/SS."
            )

        return meta, warnings

    def _resolve_single_asset(
        self,
        candidates: List[Tuple[str, str]],
        *,
        page_index: Optional[int],
        kind: str,
        download: bool,
        target_dir: Optional[Path],
        only_archiveteam: bool,
        overwrite: bool,
        check_live: bool,
    ) -> RecoveredAsset:
        last_variant, last_url = candidates[0]

        for variant, url in candidates:
            records = self._cdx_search_usable(url, limit=20)
            ranked = _rank_cdx_records(records, prefer_image=True)
            if not ranked:
                continue

            for rec in ranked:
                if download:
                    resp = self.client.fetch_capture(rec.timestamp, rec.original)
                else:
                    resp = self.client.head_capture(rec.timestamp, rec.original)

                if resp.status != 200:
                    continue
                if only_archiveteam and not resp.is_archiveteam_pixiv:
                    continue

                if download:
                    expected_kind = "zip" if kind == "ugoira_zip" else "image"
                    if not is_valid_binary_asset(resp.body, expected_kind=expected_kind):
                        continue

                live_cdn_status: Optional[int] = None
                if check_live:
                    live_resp = self.client.head_live(url, referer=PIXIV_REFERER)
                    live_cdn_status = live_resp.status

                saved_path: Optional[str] = None
                size_bytes: Optional[int] = None
                sha256: Optional[str] = None

                if download and target_dir is not None:
                    target_dir.mkdir(parents=True, exist_ok=True)
                    fallback_name = (
                        f"p{page_index}.bin" if page_index is not None else "ugoira.zip"
                    )
                    filename = _filename_from_url(url, fallback_name)
                    out_file = target_dir / filename
                    if overwrite or not out_file.exists():
                        out_file.write_bytes(resp.body)
                    saved_path = str(out_file)
                    size_bytes = len(resp.body)
                    sha256 = hashlib.sha256(resp.body).hexdigest()

                return RecoveredAsset(
                    page_index=page_index,
                    kind=kind,
                    variant=variant,
                    original_url=url,
                    found=True,
                    timestamp=rec.timestamp,
                    wayback_url=rec.wayback_id_url,
                    content_type=resp.content_type or rec.mimetype,
                    x_archive_src=resp.x_archive_src,
                    archive_item=resp.archive_item,
                    archive_item_url=resp.archive_item_url,
                    is_archiveteam_pixiv=resp.is_archiveteam_pixiv,
                    saved_path=saved_path,
                    size_bytes=size_bytes,
                    sha256=sha256,
                    live_cdn_status=live_cdn_status,
                )

        live_cdn_status = None
        if check_live:
            live_resp = self.client.head_live(last_url, referer=PIXIV_REFERER)
            live_cdn_status = live_resp.status

        return RecoveredAsset(
            page_index=page_index,
            kind=kind,
            variant=last_variant,
            original_url=last_url,
            found=False,
            live_cdn_status=live_cdn_status,
            error=(
                "No matching archiveteam_pixiv capture found on Wayback Machine"
                if only_archiveteam
                else "Not archived on Wayback Machine"
            ),
        )

    def fetch_archived_comments(self, illust_id: str, max_pages: int = 20) -> List[Dict[str, Any]]:
        """Recover archived root comments using the exact pagination pattern from pixiv-2-grab."""
        seen_ids: set[str] = set()
        comments: List[Dict[str, Any]] = []

        # pixiv-2-grab starts at offset=0&limit=3 and steps by count with limit=50 while hasNext
        for lang in ("en", "ja"):
            offset = 0
            limit = 3
            page_num = 0
            got_any_for_lang = False

            while page_num < max_pages:
                url = (
                    f"pixiv.net/ajax/illusts/comments/roots"
                    f"?illust_id={illust_id}&offset={offset}&limit={limit}&lang={lang}"
                )
                records = self._cdx_search_usable(url, limit=5)
                ranked = _rank_cdx_records(records)
                if not ranked:
                    break

                body: Optional[Dict[str, Any]] = None
                for rec in ranked:
                    resp = self.client.fetch_capture(rec.timestamp, rec.original)
                    if resp.status != 200 or not resp.body:
                        continue
                    try:
                        payload = json.loads(resp.body.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        continue
                    if (
                        isinstance(payload, dict)
                        and not payload.get("error")
                        and isinstance(payload.get("body"), dict)
                    ):
                        body = payload["body"]
                        break

                if body is None:
                    break

                items = body.get("comments")
                if not isinstance(items, list):
                    break

                got_any_for_lang = True
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    cid = str(item.get("id", ""))
                    if cid and cid in seen_ids:
                        continue
                    if cid:
                        seen_ids.add(cid)
                    comments.append(item)

                if not body.get("hasNext") or not items:
                    break

                offset += len(items)
                limit = 50
                page_num += 1

            if got_any_for_lang:
                break

        return comments

    def recover(
        self,
        target: str,
        *,
        out_dir: Optional[Path] = None,
        download: bool = True,
        allow_fallback_sizes: bool = False,
        only_archiveteam: bool = False,
        allow_live_metadata: bool = True,
        check_live: bool = False,
        save_metadata: bool = False,
        save_comments: bool = False,
        flat: bool = False,
        overwrite: bool = False,
        upload_timestamp: Optional[str] = None,
        page_count_hint: int = 1,
    ) -> RecoveryResult:
        """Check and optionally download archived originals for a Pixiv artwork."""
        illust_id = parse_artwork_id(target)
        artwork_url = f"https://www.pixiv.net/en/artworks/{illust_id}"

        meta, warnings = self.discover_metadata(
            illust_id,
            allow_live_metadata=allow_live_metadata,
            upload_timestamp=upload_timestamp,
            page_count_hint=page_count_hint,
        )

        result = RecoveryResult(
            illust_id=illust_id,
            artwork_url=artwork_url,
            metadata=meta,
            warnings=warnings,
        )

        if check_live:
            live_api = self.client.head_live(
                f"https://www.pixiv.net/ajax/illust/{illust_id}",
                referer=PIXIV_REFERER,
            )
            result.live_api_status = live_api.status

        target_dir: Optional[Path] = None
        if download or save_metadata or save_comments:
            base = out_dir or Path("recovered")
            target_dir = base if flat else (base / illust_id)

        # Recover standard illustration / manga pages
        for page in meta.pages:
            candidates = page.ordered_candidates(include_fallbacks=allow_fallback_sizes)
            if not candidates:
                continue
            asset = self._resolve_single_asset(
                candidates,
                page_index=page.page_index,
                kind="image",
                download=download,
                target_dir=target_dir,
                only_archiveteam=only_archiveteam,
                overwrite=overwrite,
                check_live=check_live,
            )
            result.assets.append(asset)

        # Recover ugoira zip if present
        if meta.ugoira_original_src or meta.ugoira_src:
            ugoira_candidates: List[Tuple[str, str]] = []
            if meta.ugoira_original_src:
                ugoira_candidates.append(("ugoira_original", meta.ugoira_original_src))
            if allow_fallback_sizes and meta.ugoira_src and meta.ugoira_src != meta.ugoira_original_src:
                ugoira_candidates.append(("ugoira_sample", meta.ugoira_src))
            if ugoira_candidates:
                asset = self._resolve_single_asset(
                    ugoira_candidates,
                    page_index=None,
                    kind="ugoira_zip",
                    download=download,
                    target_dir=target_dir,
                    only_archiveteam=only_archiveteam,
                    overwrite=overwrite,
                    check_live=check_live,
                )
                result.assets.append(asset)

        if meta.illust_type == 2 and not result.found_any:
            result.warnings.append(
                "This artwork is an ugoira (illustType=2). ArchiveTeam's pixiv-2-grab "
                "aborted ugoira image items because their URLs use '_ugoira0' rather than '_p0', "
                "so archiveteam_pixiv usually only has the HTML metadata page unless another "
                "Wayback crawl captured the zip/frames."
            )

        if save_comments and target_dir is not None:
            comments = self.fetch_archived_comments(illust_id)
            result.comments_count = len(comments)
            if comments:
                target_dir.mkdir(parents=True, exist_ok=True)
                comments_file = target_dir / f"{illust_id}_comments.json"
                comments_file.write_text(
                    json.dumps(comments, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                result.comments_path = str(comments_file)

        if save_metadata and target_dir is not None:
            target_dir.mkdir(parents=True, exist_ok=True)
            meta_file = target_dir / f"{illust_id}_metadata.json"
            meta_file.write_text(
                json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            result.metadata_path = str(meta_file)

        return result
