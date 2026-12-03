"""Command-line interface for archiveteam-pixiv-recover."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from . import __version__
from .recover import PixivWaybackRecoverer, RecoveryResult
from .wayback import WaybackClient


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="archiveteam-pixiv-recover",
        description=(
            "Check and recover deleted Pixiv artworks from Archive Team's "
            "archiveteam_pixiv collection via the Wayback Machine CDX API."
        ),
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="One or more Pixiv artwork IDs or URLs (e.g. 85849455 or https://www.pixiv.net/en/artworks/85849462).",
    )
    parser.add_argument(
        "-f",
        "--from-file",
        type=Path,
        help="Read artwork IDs or URLs from a text file (one per line; # comments ignored).",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("recovered"),
        help="Output directory for downloaded files (default: ./recovered).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check availability and inspect archive sources via HEAD without downloading image files.",
    )
    parser.add_argument(
        "--fallback",
        action="store_true",
        help="If the original (img-original) was not archived, fall back to resized variants (regular/small/thumb).",
    )
    parser.add_argument(
        "--only-archiveteam",
        action="store_true",
        help="Accept only captures whose x-archive-src belongs to the archiveteam_pixiv collection.",
    )
    parser.add_argument(
        "--no-live-metadata",
        action="store_true",
        help="Never query live pixiv.net for metadata even if Wayback has no archived page/JSON.",
    )
    parser.add_argument(
        "--check-live",
        action="store_true",
        help="Also check live Pixiv API and i.pximg.net HTTP status to report whether the work is deleted/purged.",
    )
    parser.add_argument(
        "--save-metadata",
        action="store_true",
        help="Save recovered artwork metadata and Wayback provenance as <id>_metadata.json.",
    )
    parser.add_argument(
        "--save-comments",
        action="store_true",
        help="Also recover archived root comments from Wayback and save as <id>_comments.json.",
    )
    parser.add_argument(
        "--upload-time",
        help=(
            "Manual JST upload timestamp (YYYY/MM/DD/HH/MM/SS or YYYY-MM-DD HH:MM:SS) "
            "for artworks whose metadata page was not archived."
        ),
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=1,
        help="Page count hint to use with --upload-time (default: 1).",
    )
    parser.add_argument(
        "--flat",
        action="store_true",
        help="Save files directly into --output instead of creating a per-artwork subdirectory.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing downloaded files.",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Minimum delay in seconds between Wayback requests (default: 1.0).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="HTTP request timeout in seconds (default: 30).",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="Retry attempts for transient 429/5xx/network errors (default: 3).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def _load_targets(cli_targets: Sequence[str], from_file: Optional[Path]) -> List[str]:
    targets: List[str] = list(cli_targets)
    if from_file is not None:
        for line in from_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                targets.append(stripped)
    return targets


def _format_result(res: RecoveryResult) -> str:
    lines: List[str] = []
    header = f"Artwork {res.illust_id} ({res.artwork_url})"
    lines.append(header)
    lines.append("-" * len(header))

    meta = res.metadata
    if meta.title:
        lines.append(f"  Title:   {meta.title}")
    if meta.user_name or meta.user_id:
        author = meta.user_name or ""
        if meta.user_id:
            author = f"{author} (user {meta.user_id})".strip()
        lines.append(f"  Author:  {author}")
    if meta.create_date:
        lines.append(f"  Posted:  {meta.create_date}")
    if meta.tags:
        lines.append(f"  Tags:    {', '.join(meta.tags)}")
    if res.live_api_status is not None:
        status_label = "LIVE" if res.live_api_status == 200 else f"HTTP {res.live_api_status}"
        lines.append(f"  Live API: {status_label}")

    if not res.assets:
        lines.append("  Assets:  none discovered")
    else:
        for asset in res.assets:
            label = f"p{asset.page_index}" if asset.page_index is not None else asset.kind
            if asset.found:
                tag = "archiveteam_pixiv" if asset.is_archiveteam_pixiv else "wayback"
                lines.append(f"  [{label}] FOUND ({asset.variant}, {tag})")
                lines.append(f"       Original: {asset.original_url}")
                lines.append(f"       Wayback:  {asset.wayback_url}")
                if asset.archive_item:
                    lines.append(f"       Item:     {asset.archive_item} ({asset.archive_item_url})")
                if asset.x_archive_src:
                    lines.append(f"       WARC:     {asset.x_archive_src}")
                if asset.live_cdn_status is not None:
                    lines.append(f"       Live CDN: HTTP {asset.live_cdn_status}")
                if asset.saved_path:
                    lines.append(
                        f"       Saved:    {asset.saved_path} "
                        f"({asset.size_bytes} bytes, sha256={asset.sha256})"
                    )
            else:
                lines.append(f"  [{label}] MISSING ({asset.error})")
                lines.append(f"       Original: {asset.original_url}")
                if asset.live_cdn_status is not None:
                    lines.append(f"       Live CDN: HTTP {asset.live_cdn_status}")

    if res.metadata_path:
        lines.append(f"  Metadata saved: {res.metadata_path}")
    if res.comments_path:
        noun = "comment" if res.comments_count == 1 else "comments"
        lines.append(f"  Comments saved: {res.comments_path} ({res.comments_count} {noun})")
    elif res.comments_count == 0:
        lines.append("  Comments: none archived")

    for w in res.warnings:
        lines.append(f"  Warning: {w}")

    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    targets = _load_targets(args.targets, args.from_file)
    if not targets:
        parser.error("Provide at least one Pixiv artwork ID/URL or --from-file.")

    client = WaybackClient(
        delay=args.delay,
        timeout=args.timeout,
        retries=args.retries,
    )
    recoverer = PixivWaybackRecoverer(client)

    results: List[RecoveryResult] = []
    any_missing = False

    for target in targets:
        try:
            res = recoverer.recover(
                target,
                out_dir=args.output,
                download=not args.check,
                allow_fallback_sizes=args.fallback,
                only_archiveteam=args.only_archiveteam,
                allow_live_metadata=not args.no_live_metadata,
                check_live=args.check_live,
                save_metadata=args.save_metadata,
                save_comments=args.save_comments,
                flat=args.flat,
                overwrite=args.overwrite,
                upload_timestamp=args.upload_time,
                page_count_hint=args.pages,
            )
            results.append(res)
            if not res.found_any:
                any_missing = True
        except Exception as exc:
            any_missing = True
            if args.json:
                print(
                    json.dumps({"target": target, "error": str(exc)}, ensure_ascii=False),
                    file=sys.stderr,
                )
            else:
                print(f"Error processing {target}: {exc}", file=sys.stderr)

    if args.json:
        payload = [r.to_dict() for r in results]
        print(json.dumps(payload[0] if len(payload) == 1 else payload, ensure_ascii=False, indent=2))
    else:
        for idx, res in enumerate(results):
            if idx > 0:
                print()
            print(_format_result(res))

    return 1 if any_missing else 0
