"""Unit tests for archiveteam-pixiv-recover (offline, mocked HTTP)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from pixiv_wayback.pixiv import (
    build_pages_from_upload_timestamp,
    derive_ugoira_zip_urls,
    extract_preload_data,
    extract_pximg_candidates_from_html,
    is_valid_binary_asset,
    parse_artwork_id,
    parse_upload_timestamp,
    synthesize_pages_from_p0,
)
from pixiv_wayback.recover import PixivWaybackRecoverer
from pixiv_wayback.wayback import CdxRecord, WaybackResponse

FAKE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32
FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
FAKE_ZIP = b"PK\x03\x04" + b"\x00" * 32


class FakeWaybackClient:
    """In-memory mock of WaybackClient for deterministic unit tests."""

    def __init__(
        self,
        cdx_map: Dict[str, List[CdxRecord]],
        replay_map: Dict[Tuple[str, str], WaybackResponse],
        live_map: Optional[Dict[str, WaybackResponse]] = None,
    ) -> None:
        self.cdx_map = cdx_map
        self.replay_map = replay_map
        self.live_map = live_map or {}

    def cdx_search(self, url: str, **kwargs) -> List[CdxRecord]:
        rows = list(self.cdx_map.get(url, []))
        filters = kwargs.get("filters") or []
        if "statuscode:200" in filters:
            rows = [r for r in rows if r.statuscode == "200"]
        return rows

    def head_capture(self, timestamp: str, original_url: str) -> WaybackResponse:
        resp = self.replay_map.get((timestamp, original_url))
        if not resp:
            return WaybackResponse(status=404, url=original_url)
        return WaybackResponse(
            status=resp.status, url=resp.url, headers=dict(resp.headers), body=b""
        )

    def fetch_capture(self, timestamp: str, original_url: str) -> WaybackResponse:
        return self.replay_map.get(
            (timestamp, original_url), WaybackResponse(status=404, url=original_url)
        )

    def head_live(self, url: str, **kwargs) -> WaybackResponse:
        resp = self.live_map.get(url)
        if not resp:
            return WaybackResponse(status=404, url=url)
        return WaybackResponse(status=resp.status, url=url, headers=dict(resp.headers))

    def fetch_live(self, url: str, **kwargs) -> WaybackResponse:
        return self.live_map.get(url, WaybackResponse(status=404, url=url))


class TestPixivParsing(unittest.TestCase):
    def test_parse_artwork_id_variants(self) -> None:
        self.assertEqual(parse_artwork_id("85849462"), "85849462")
        self.assertEqual(
            parse_artwork_id("https://www.pixiv.net/en/artworks/85849462"), "85849462"
        )
        self.assertEqual(
            parse_artwork_id("https://www.pixiv.net/artworks/85849455#big_0"), "85849455"
        )
        self.assertEqual(
            parse_artwork_id("https://www.pixiv.net/member_illust.php?mode=medium&illust_id=12345"),
            "12345",
        )
        self.assertEqual(
            parse_artwork_id("https://i.pximg.net/img-original/img/2020/11/23/09/00/31/85849462_p0.jpg"),
            "85849462",
        )
        with self.assertRaises(ValueError):
            parse_artwork_id("https://example.com/not-pixiv")

    def test_parse_upload_timestamp(self) -> None:
        self.assertEqual(parse_upload_timestamp("2020/11/23/09/00/31"), "2020/11/23/09/00/31")
        self.assertEqual(parse_upload_timestamp("2020-11-23 09:00:31"), "2020/11/23/09/00/31")
        self.assertEqual(parse_upload_timestamp("2020-11-23T09:00:31"), "2020/11/23/09/00/31")
        with self.assertRaises(ValueError):
            parse_upload_timestamp("2020-11-23")

    def test_extract_preload_data(self) -> None:
        preload = {
            "illust": {
                "85849462": {
                    "id": "85849462",
                    "title": "Test Artwork",
                    "userId": "43874146",
                    "userName": "Artist",
                    "pageCount": 1,
                    "urls": {
                        "original": "https://i.pximg.net/img-original/img/2020/11/23/09/00/31/85849462_p0.jpg"
                    },
                }
            }
        }
        html = f"<html><head><meta name=\"preload-data\" id=\"meta-preload-data\" content='{json.dumps(preload)}'></head></html>"
        extracted = extract_preload_data(html, "85849462")
        self.assertIsNotNone(extracted)
        assert extracted is not None
        self.assertEqual(extracted["title"], "Test Artwork")

    def test_synthesize_pages_from_p0(self) -> None:
        pages = synthesize_pages_from_p0(
            "https://i.pximg.net/img-original/img/2020/11/23/09/00/31/85849462_p0.jpg", 3
        )
        self.assertEqual(len(pages), 3)
        self.assertEqual(
            pages[2].urls["original"],
            "https://i.pximg.net/img-original/img/2020/11/23/09/00/31/85849462_p2.jpg",
        )
        self.assertIn(
            "https://i.pximg.net/img-original/img/2020/11/23/09/00/31/85849462_p2.png",
            pages[2].candidate_originals,
        )

    def test_extract_pximg_candidates_from_legacy_html(self) -> None:
        html = (
            '<img src="https://i.pximg.net/img-master/img/2018/05/01/12/34/56/68500001_p0_master1200.jpg">'
        )
        pages = extract_pximg_candidates_from_html(html, "68500001")
        self.assertEqual(len(pages), 1)
        self.assertIn(
            "https://i.pximg.net/img-original/img/2018/05/01/12/34/56/68500001_p0.jpg",
            pages[0].candidate_originals,
        )

    def test_is_valid_binary_asset(self) -> None:
        self.assertTrue(is_valid_binary_asset(FAKE_JPEG, "image"))
        self.assertTrue(is_valid_binary_asset(FAKE_PNG, "image"))
        self.assertFalse(is_valid_binary_asset(b"<html>404 Not Found</html>", "image"))
        self.assertTrue(is_valid_binary_asset(FAKE_ZIP, "zip"))
        self.assertFalse(is_valid_binary_asset(FAKE_JPEG, "zip"))


class TestRecoveryFlow(unittest.TestCase):
    def test_recover_deleted_artwork_from_archiveteam_pixiv(self) -> None:
        pages_url = "https://www.pixiv.net/ajax/illust/85849455/pages?lang=en"
        html_url = "https://www.pixiv.net/en/artworks/85849455"
        orig_url = "https://i.pximg.net/img-original/img/2020/11/23/09/00/01/85849455_p0.jpg"

        pages_payload = {
            "error": False,
            "message": "",
            "body": [
                {
                    "urls": {
                        "original": orig_url,
                        "regular": "https://i.pximg.net/img-master/img/2020/11/23/09/00/01/85849455_p0_master1200.jpg",
                    },
                    "width": 1000,
                    "height": 1200,
                }
            ],
        }
        preload = {
            "illust": {
                "85849455": {
                    "id": "85849455",
                    "title": "Deleted Work",
                    "userId": "999",
                    "userName": "ExampleArtist",
                    "createDate": "2020-11-23T00:00:01+00:00",
                    "pageCount": 1,
                    "illustType": 0,
                    "tags": {"tags": [{"tag": "original"}]},
                    "urls": {"original": orig_url},
                }
            }
        }
        html_doc = f"<meta name=\"preload-data\" id=\"meta-preload-data\" content='{json.dumps(preload)}'>"

        cdx_map = {
            "pixiv.net/ajax/illust/85849455/pages?lang=en": [
                CdxRecord("k", "20221211025516", pages_url, "application/json", "200", "D1", 500)
            ],
            "pixiv.net/en/artworks/85849455": [
                CdxRecord("k", "20221211025512", html_url, "text/html", "200", "D2", 10000)
            ],
            orig_url: [
                CdxRecord("k", "20221215045904", orig_url, "image/jpeg", "200", "D3", len(FAKE_JPEG))
            ],
        }
        replay_map = {
            ("20221211025516", pages_url): WaybackResponse(
                status=200,
                url=pages_url,
                headers={"x-archive-src": "archiveteam_pixiv_20221211031239_d809f490/x.warc.zst"},
                body=json.dumps(pages_payload).encode("utf-8"),
            ),
            ("20221211025512", html_url): WaybackResponse(
                status=200,
                url=html_url,
                headers={"x-archive-src": "archiveteam_pixiv_20221211031239_d809f490/x.warc.zst"},
                body=html_doc.encode("utf-8"),
            ),
            ("20221215045904", orig_url): WaybackResponse(
                status=200,
                url=orig_url,
                headers={
                    "content-type": "image/jpeg",
                    "x-archive-src": "archiveteam_pixiv_20221215050115_75d3d1ed/pixiv.megawarc.warc.zst",
                },
                body=FAKE_JPEG,
            ),
        }

        client = FakeWaybackClient(cdx_map, replay_map)
        recoverer = PixivWaybackRecoverer(client)  # type: ignore[arg-type]

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            result = recoverer.recover(
                "https://www.pixiv.net/en/artworks/85849455",
                out_dir=out_dir,
                download=True,
                save_metadata=True,
                check_live=True,
            )
            self.assertTrue(result.found_all_originals)
            self.assertTrue(result.any_archiveteam_pixiv)
            self.assertEqual(result.live_api_status, 404)
            self.assertEqual(result.metadata.title, "Deleted Work")
            self.assertEqual(len(result.assets), 1)
            asset = result.assets[0]
            self.assertEqual(asset.archive_item, "archiveteam_pixiv_20221215050115_75d3d1ed")
            self.assertEqual(asset.live_cdn_status, 404)
            self.assertIsNotNone(asset.saved_path)
            assert asset.saved_path is not None
            self.assertEqual(Path(asset.saved_path).read_bytes(), FAKE_JPEG)
            self.assertIsNotNone(result.metadata_path)
            assert result.metadata_path is not None
            self.assertTrue(Path(result.metadata_path).exists())

    def test_only_archiveteam_filter(self) -> None:
        orig_url = "https://i.pximg.net/img-original/img/2020/11/23/09/00/01/777_p0.jpg"
        cdx_map = {
            orig_url: [
                CdxRecord("k", "20230101000000", orig_url, "image/jpeg", "200", "D1", len(FAKE_JPEG))
            ],
        }
        replay_map = {
            ("20230101000000", orig_url): WaybackResponse(
                status=200,
                url=orig_url,
                headers={"content-type": "image/jpeg", "x-archive-src": "spn2-20230101/foo.warc.gz"},
                body=FAKE_JPEG,
            ),
        }
        client = FakeWaybackClient(cdx_map, replay_map)
        recoverer = PixivWaybackRecoverer(client)  # type: ignore[arg-type]

        res = recoverer.recover(
            "777",
            download=False,
            only_archiveteam=True,
            allow_live_metadata=False,
            upload_timestamp="2020/11/23/09/00/01",
        )
        self.assertFalse(res.found_any)

    def test_build_pages_from_upload_timestamp(self) -> None:
        pages = build_pages_from_upload_timestamp("12345", "2020-11-23 09:00:31", page_count=2)
        self.assertEqual(len(pages), 2)
        self.assertEqual(
            pages[1].candidate_originals[0],
            "https://i.pximg.net/img-original/img/2020/11/23/09/00/31/12345_p1.jpg",
        )

    def test_derive_ugoira_zip_urls(self) -> None:
        orig_zip, sample_zip = derive_ugoira_zip_urls(
            "https://i.pximg.net/img-original/img/2021/11/23/16/50/32/94322241_ugoira0.jpg"
        )
        self.assertEqual(
            orig_zip,
            "https://i.pximg.net/img-zip-ugoira/img/2021/11/23/16/50/32/94322241_ugoira1920x1080.zip",
        )
        self.assertEqual(
            sample_zip,
            "https://i.pximg.net/img-zip-ugoira/img/2021/11/23/16/50/32/94322241_ugoira600x600.zip",
        )

    def test_r18_multipage_from_preload_data_without_pages_json(self) -> None:
        html_url = "https://www.pixiv.net/en/artworks/85849467"
        p0_url = "https://i.pximg.net/img-original/img/2020/11/23/09/00/53/85849467_p0.jpg"
        p1_url = "https://i.pximg.net/img-original/img/2020/11/23/09/00/53/85849467_p1.jpg"
        preload = {
            "illust": {
                "85849467": {
                    "id": "85849467",
                    "title": "R-18 Multi",
                    "userId": "20375188",
                    "userName": "Artist",
                    "xRestrict": 1,
                    "pageCount": 2,
                    "illustType": 0,
                    "urls": {"original": p0_url},
                }
            }
        }
        html_doc = f"<meta name=\"preload-data\" id=\"meta-preload-data\" content='{json.dumps(preload)}'>"
        cdx_map = {
            "pixiv.net/en/artworks/85849467": [
                CdxRecord("k", "20201123000100", html_url, "text/html", "302", "D0", 200),
                CdxRecord("k", "20221210201010", html_url, "text/html", "200", "D1", 10000),
            ],
            p0_url: [CdxRecord("k", "20221216012411", p0_url, "image/jpeg", "200", "D2", len(FAKE_JPEG))],
            p1_url: [CdxRecord("k", "20221216012414", p1_url, "image/jpeg", "200", "D3", len(FAKE_JPEG))],
        }
        replay_map = {
            ("20221210201010", html_url): WaybackResponse(
                status=200,
                url=html_url,
                headers={"x-archive-src": "archiveteam_pixiv_20221210201827_c40a10ea/x.warc.zst"},
                body=html_doc.encode("utf-8"),
            ),
            ("20221216012411", p0_url): WaybackResponse(
                status=200,
                url=p0_url,
                headers={"content-type": "image/jpeg", "x-archive-src": "archiveteam_pixiv_20221216012641_ff11180e/x.warc.zst"},
                body=FAKE_JPEG,
            ),
            ("20221216012414", p1_url): WaybackResponse(
                status=200,
                url=p1_url,
                headers={"content-type": "image/jpeg", "x-archive-src": "archiveteam_pixiv_20221216012641_ff11180e/x.warc.zst"},
                body=FAKE_JPEG,
            ),
        }
        client = FakeWaybackClient(cdx_map, replay_map)
        recoverer = PixivWaybackRecoverer(client)  # type: ignore[arg-type]
        res = recoverer.recover("85849467", download=False, allow_live_metadata=False)
        self.assertTrue(res.found_all_originals)
        self.assertEqual(len(res.assets), 2)
        self.assertTrue(all(a.is_archiveteam_pixiv for a in res.assets))

    def test_ugoira_zip_derived_from_preload_data(self) -> None:
        html_url = "https://www.pixiv.net/en/artworks/94322241"
        u0_url = "https://i.pximg.net/img-original/img/2021/11/23/16/50/32/94322241_ugoira0.jpg"
        zip_url = "https://i.pximg.net/img-zip-ugoira/img/2021/11/23/16/50/32/94322241_ugoira1920x1080.zip"
        preload = {
            "illust": {
                "94322241": {
                    "id": "94322241",
                    "title": "Ugoira Test",
                    "pageCount": 1,
                    "illustType": 2,
                    "urls": {"original": u0_url},
                }
            }
        }
        html_doc = f"<meta name=\"preload-data\" id=\"meta-preload-data\" content='{json.dumps(preload)}'>"
        cdx_map = {
            "pixiv.net/en/artworks/94322241": [
                CdxRecord("k", "20221210182251", html_url, "text/html", "200", "D1", 10000)
            ],
            zip_url: [
                CdxRecord("k", "20221211000000", zip_url, "application/zip", "200", "D2", len(FAKE_ZIP))
            ],
        }
        replay_map = {
            ("20221210182251", html_url): WaybackResponse(
                status=200, url=html_url, body=html_doc.encode("utf-8")
            ),
            ("20221211000000", zip_url): WaybackResponse(
                status=200,
                url=zip_url,
                headers={"content-type": "application/zip", "x-archive-src": "spn2-20221211/x.warc.gz"},
                body=FAKE_ZIP,
            ),
        }
        client = FakeWaybackClient(cdx_map, replay_map)
        recoverer = PixivWaybackRecoverer(client)  # type: ignore[arg-type]
        with tempfile.TemporaryDirectory() as tmp:
            res = recoverer.recover("94322241", out_dir=Path(tmp), download=True, allow_live_metadata=False)
            zips = [a for a in res.assets if a.kind == "ugoira_zip"]
            self.assertEqual(len(zips), 1)
            self.assertTrue(zips[0].found)
            assert zips[0].saved_path is not None
            self.assertEqual(Path(zips[0].saved_path).read_bytes(), FAKE_ZIP)


if __name__ == "__main__":
    unittest.main()
