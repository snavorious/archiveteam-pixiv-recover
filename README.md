# archiveteam-pixiv-recover

A zero-dependency Python CLI and library to check and recover deleted Pixiv artworks (including purged originals) from Archive Team's [`archiveteam_pixiv`](https://archive.org/details/archiveteam_pixiv) collection via the Internet Archive Wayback Machine CDX API.

## Why this exists

Direct downloads of the `.megawarc.warc.zst` items in `archiveteam_pixiv` are restricted on `archive.org`, and live-CDN timestamp-guessing tools stop working once Pixiv purges deleted files from `i.pximg.net`.

However, `archiveteam_pixiv` WARCs are indexed in the Wayback Machine. During the late-2022/2023 crawl (`ArchiveTeam/pixiv-2-grab`), Archive Team saved:

1. Artwork HTML (`/en/artworks/<id>` and `/artworks/<id>`) containing `<meta name="preload-data">`
2. Page listings (`/ajax/illust/<id>/pages?lang=en` and `ja`)
3. Root comments (`/ajax/illusts/comments/roots?illust_id=<id>&...`)
4. Full-resolution original images (`https://i.pximg.net/img-original/img/.../<id>_p<n>.<ext>`)

This tool automates the full lookup and download pipeline:

1. Queries the Wayback CDX API for archived artwork metadata (`/ajax/illust/<id>/pages`, `/en/artworks/<id>`, `/artworks/<id>`, `/ajax/illust/<id>`, legacy `member_illust.php`, and `/ugoira_meta` for ugoira).
2. Extracts the exact `i.pximg.net/img-original/...` URL for every page (with optional fallback to `regular`/`small`/`thumb` variants, or manual `--upload-time` if the metadata page was not archived).
3. Looks up each image in the Wayback CDX index and fetches it via raw `id_` replay (`https://web.archive.org/web/<timestamp>id_/<url>`), inspecting `x-archive-src` to verify whether it came from `archiveteam_pixiv`.
4. Validates image/zip magic bytes and computes SHA-256 digests on downloaded files.

## Requirements

- Python 3.9+
- Standard library only (no third-party packages required)

## Installation

```bash
git clone https://github.com/kanuvutiq/archiveteam-pixiv-recover.git
cd archiveteam-pixiv-recover
pip install .
```

Or run directly from the checkout without installing:

```bash
PYTHONPATH=src python3 -m pixiv_wayback --help
```

## Usage

### Check if `archiveteam_pixiv` has an artwork's original(s) (no download)

```bash
archiveteam-pixiv-recover https://www.pixiv.net/en/artworks/85849462 --check
```

### Recover a deleted artwork (original resolution + metadata + comments)

```bash
archiveteam-pixiv-recover 85849455 -o recovered --save-metadata --save-comments
```

### Check whether an artwork is purged on Pixiv/CDN while archived on Wayback

```bash
archiveteam-pixiv-recover 85849455 --check --check-live
```

### Batch recovery from a file (one ID or URL per line)

```bash
archiveteam-pixiv-recover --from-file ids.txt -o recovered --fallback --save-metadata
```

### Require captures strictly from `archiveteam_pixiv` + JSON output

```bash
archiveteam-pixiv-recover 85849462 --check --only-archiveteam --json
```

### Manual JST upload timestamp (when the artwork page itself wasn't archived)

If you already know the upload timestamp in JST (for example from Danbooru or SauceNAO):

```bash
archiveteam-pixiv-recover 85849455 --upload-time 2020/11/23/09/00/01 --pages 1
```

## Options

| Flag | Description |
| --- | --- |
| `-f, --from-file FILE` | Read artwork IDs or URLs from a text file (one per line) |
| `-o, --output DIR` | Output directory (default: `./recovered`) |
| `--check` | Check availability and inspect `x-archive-src` via `HEAD` without downloading |
| `--fallback` | Fall back to `regular`/`small`/`thumb` if `img-original` is not archived |
| `--only-archiveteam` | Accept only captures whose `x-archive-src` starts with `archiveteam_pixiv` |
| `--no-live-metadata` | Never query live `pixiv.net` even when Wayback has no archived metadata |
| `--check-live` | Also check HTTP status of live `pixiv.net/ajax/illust/<id>` and `i.pximg.net` |
| `--save-metadata` | Save recovered metadata and provenance as `<id>_metadata.json` |
| `--save-comments` | Recover archived root comments as `<id>_comments.json` |
| `--upload-time TS` | Manual JST timestamp (`YYYY/MM/DD/HH/MM/SS` or `YYYY-MM-DD HH:MM:SS`) |
| `--pages N` | Page count hint when using `--upload-time` (default: `1`) |
| `--flat` | Save files directly in `--output` instead of `<output>/<id>/` |
| `--overwrite` | Overwrite existing files |
| `--delay SEC` | Polite delay between Wayback requests (default: `0.5`) |
| `--timeout SEC` | Per-request timeout (default: `30`) |
| `--retries N` | Retry attempts on 429/5xx/network errors (default: `3`) |
| `--json` | Emit JSON output |

## Limitations

- Only artworks that were public when Archive Team (or another Wayback crawler) captured them can be recovered; works deleted *before* the late-2022 crawl or uploaded *after* `archiveteam_pixiv` ended (September 2023) generally will not be in `archiveteam_pixiv`.
- Login-gated (e.g. R-18) works were generally not captured by unauthenticated crawls unless metadata/images were archived elsewhere.
- The Wayback Machine enforces rate limits; keep `--delay` reasonable for large batches.

## Running Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

MIT
