"""Independent adversarial review: all upstream/network responses are mocked."""
import io
import json
import tempfile
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
import sys
import unittest
from unittest import mock
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collect
import live_channels
import live_freshness

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
SOURCE = "https://upstream.test/list.m3u"
STREAM = "https://media.test/live/one.m3u8"


class Response:
    def __init__(self, body=b"", url=SOURCE, headers=None):
        self.status = 200
        self.headers = headers if headers is not None else {"Last-Modified": format_datetime(NOW)}
        self.body = body
        self.url = url
        self.reads = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def geturl(self):
        return self.url

    def read(self, count=-1):
        self.reads.append(count)
        return self.body if count < 0 else self.body[:count]


class OfflineReviewCase(unittest.TestCase):
    def setUp(self):
        live_freshness.clear_cache()
        collect.LIVE_PLAYLISTS.clear()
        collect.LIVE_ADULT.clear()
        collect.LIVE_DIAGNOSTICS.clear()
        self.http = self.enterContext(mock.patch.object(
            urllib.request, "urlopen", side_effect=AssertionError("Unexpected network request")))
        self.api = self.enterContext(mock.patch.object(
            live_freshness._API_OPENER, "open", side_effect=AssertionError("Unexpected GitHub request")))
        self.enterContext(mock.patch.object(collect, "LIVE_SCAN_NOW", NOW))
        self.addCleanup(live_freshness.clear_cache)

    def serve(self, body, url=SOURCE, headers=None):
        response = Response(body, url, headers)
        self.http.side_effect = None
        self.http.return_value = response
        return response


class StrictChannelReviewTests(OfflineReviewCase):
    def test_known_tibetan_language_stations_are_not_chinese_language_channels(self):
        for name in ("安多卫视", "康巴卫视"):
            with self.subTest(name=name):
                self.assertFalse(live_channels.is_chinese_channel({"name": name}))

    def test_unknown_channel_needs_evidence_for_both_origin_and_language(self):
        for entry in (
            {"name": "未知中文台", "group": "中文频道"},
            {"name": "Unknown TV", "country": "CN"},
            {"name": "Unknown TV", "language": "Chinese"},
        ):
            with self.subTest(entry=entry):
                self.assertFalse(live_channels.is_chinese_channel(entry))

    def test_generic_display_name_does_not_override_explicit_city_identity(self):
        entries = [
            {"name": "新闻综合", "group": "福建", "tvg_name": "厦门新闻综合",
             "tvg_id": "XiamenNews", "url": "https://media.test/xiamen"},
            {"name": "新闻综合", "group": "福建", "tvg_name": "福州新闻综合",
             "tvg_id": "FuzhouNews", "url": "https://media.test/fuzhou"},
        ]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(len(merged), 2, merged)
        self.assertEqual(len({item["id"] for item in merged}), 2)
        self.assertTrue(all(len(item["urls"]) == 1 for item in merged))

    def test_json_tvg_name_alias_conflicts_cannot_erase_foreign_evidence(self):
        payload = {"name": "CCTV1", "url": STREAM, "tvg-name": "CCTV1", "tvg_name": "BBC News"}
        entries = live_channels.parse_playlist(json.dumps(payload))
        self.assertEqual(live_channels.merge_channels(entries), [])

    def test_route_tvg_name_cannot_erase_parent_foreign_evidence(self):
        payload = {"name": "CCTV1", "tvg_name": "BBC News",
                   "urls": [{"url": STREAM, "tvg_name": "CCTV1"}]}
        entries = live_channels.parse_playlist(json.dumps(payload))
        self.assertEqual(live_channels.merge_channels(entries), [])

    def test_cctv_number_ultra_hd_and_plus_stations_stay_distinct_after_render(self):
        names = ("CCTV4", "CCTV4K", "CCTV5", "CCTV5+", "CCTV8", "CCTV8K")
        entries = [{"name": name, "url": f"https://media.test/{index}"}
                   for index, name in enumerate(names)]
        channels = live_channels.merge_channels(entries)
        again = live_channels.merge_channels(live_channels.parse_playlist(live_channels.render_m3u(channels)))
        self.assertEqual({item["id"] for item in again},
                         {"cctv-4", "cctv-4k", "cctv-5", "cctv-5+", "cctv-8", "cctv-8k"})
        self.assertEqual(again, channels)

    def test_duplicate_route_cannot_silently_discard_compatible_playback_metadata(self):
        entries = [
            {"name": "CCTV1", "url": STREAM, "headers": {"Referer": "https://origin.test"},
             "options": {"network-caching": "1000"}},
            {"name": "CCTV-1", "url": STREAM, "headers": {"User-Agent": "IPTV Player"},
             "options": {"kodi:inputstream.adaptive.manifest_type": "hls"}},
        ]
        merged = live_channels.merge_channels(entries)
        rendered = live_channels.render_m3u(merged)
        parsed = live_channels.parse_playlist(rendered)
        headers = {key: value for entry in parsed for key, value in entry.get("headers", {}).items()}
        options = {key: value for entry in parsed for key, value in entry.get("options", {}).items()}
        self.assertEqual(headers, {"Referer": "https://origin.test", "User-Agent": "IPTV Player"})
        self.assertEqual(options, {"network-caching": "1000", "kodi:inputstream.adaptive.manifest_type": "hls"})

    def test_distinct_route_queries_and_playback_metadata_roundtrip(self):
        entries = [
            {"name": "CCTV1", "url": STREAM + "?token=a", "headers": {"Authorization": "Bearer A"}},
            {"name": "CCTV-1", "url": STREAM + "?token=b", "headers": {"Authorization": "Bearer B"}},
        ]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(live_channels.merge_channels(live_channels.parse_playlist(
            live_channels.render_m3u(merged))), merged)
        self.assertEqual(len(merged[0]["urls"]), 2)


class CollectorBoundaryReviewTests(OfflineReviewCase):
    def test_gb18030_adult_channel_rejects_entire_source_before_chinese_filter(self):
        body = f"CCTV1,{STREAM}\n成人频道,https://media.test/other.m3u8\n".encode("gb18030")
        self.serve(body)
        self.assertEqual(collect.check_live(SOURCE), (False, []))
        self.assertIn(SOURCE, collect.LIVE_ADULT)
        self.assertNotIn(SOURCE, collect.LIVE_PLAYLISTS)

    def test_utf8_adult_channel_rejects_entire_source_before_chinese_filter(self):
        body = f"CCTV1,{STREAM}\n成人频道,https://media.test/other.m3u8\n".encode("utf-8")
        self.serve(body)
        self.assertEqual(collect.check_live(SOURCE), (False, []))
        self.assertIn(SOURCE, collect.LIVE_ADULT)
        self.assertNotIn(SOURCE, collect.LIVE_PLAYLISTS)

    def test_utf8_bom_playlist_preserves_headers_after_redirect(self):
        body = ("#EXTM3U\n#EXTINF:-1,CCTV1\n#EXTVLCOPT:http-user-agent=Player/1\n"
                "../stream/one.m3u8|Referer=https%3A%2F%2Forigin.test\n").encode("utf-8-sig")
        self.serve(body, "https://redirected.test/lists/current/list.m3u")
        self.assertEqual(collect.check_live(SOURCE), (True, ["CCTV1"]))
        entry = collect.LIVE_PLAYLISTS[SOURCE]["channels"][0]
        self.assertEqual(entry["url"], "https://redirected.test/lists/stream/one.m3u8")
        self.assertEqual(entry["headers"], {"User-Agent": "Player/1", "Referer": "https://origin.test"})

    def test_http_redirect_base_keeps_actual_stream_scheme(self):
        body = b"#EXTM3U\n#EXTINF:-1,CCTV1\n../stream/one.m3u8\n"
        self.serve(body, "http://redirected.test/lists/current/list.m3u")
        self.assertEqual(collect.check_live(SOURCE), (True, ["CCTV1"]))
        entry = collect.LIVE_PLAYLISTS[SOURCE]["channels"][0]
        self.assertEqual(entry["url"], "http://redirected.test/lists/stream/one.m3u8")

    def test_generated_body_with_fresh_timestamp_cannot_renew_itself(self):
        body = (f"#EXTM3U\n# Generated-By: {collect.LIVE_GENERATOR}\n"
                f"#EXTINF:-1,CCTV1\n{STREAM}\n").encode()
        self.serve(body)
        self.assertEqual(collect.check_live(SOURCE), (False, []))
        self.assertEqual(collect.LIVE_DIAGNOSTICS[SOURCE], "self-generated-playlist")
        self.assertNotIn(SOURCE, collect.LIVE_PLAYLISTS)

    def test_generated_source_url_is_rejected_without_fetching(self):
        self.assertEqual(collect.check_live(collect.LIVE_M3U_URL), (False, []))
        self.http.assert_not_called()
        self.api.assert_not_called()

    def test_stale_or_unknown_time_never_adds_source_to_playlist_cache(self):
        for headers in ({"Last-Modified": format_datetime(NOW - timedelta(days=60))},
                        {"Date": format_datetime(NOW)}, {}):
            with self.subTest(headers=headers):
                response = self.serve(f"CCTV1,{STREAM}\n".encode(), headers=headers)
                self.assertEqual(collect.check_live(SOURCE), (False, []))
                self.assertNotIn(SOURCE, collect.LIVE_PLAYLISTS)
                self.assertEqual(response.reads, [])


class FingerprintIntegrationReviewTests(OfflineReviewCase):
    def test_historical_live_fingerprint_survives_label_and_fragment_changes(self):
        fingerprints = {collect.url_fingerprint(SOURCE, "live")}
        lives, blocked = {}, set()
        collect.add_live_record(lives, blocked,
                                {"name": "普通频道合集", "url": SOURCE + "#renamed"},
                                adult_fingerprints=fingerprints)
        self.assertEqual(lives, {})
        self.assertIn(collect.canonical_resource_url(SOURCE), blocked)
        self.http.assert_not_called()

    def test_historical_redirect_fingerprint_replaces_old_live_output_with_empty_list(self):
        root_url = "https://config.test/root.json"
        target = "https://redirected.test/list.m3u"
        blocked_digest = collect.url_fingerprint(target, "live")
        source_config = json.dumps({"lives": [{"name": "普通频道合集", "url": SOURCE}]}).encode()
        self.serve(f"CCTV1,{STREAM}\n".encode(), url=target)
        with tempfile.TemporaryDirectory(prefix="iptv-review-") as directory:
            out = Path(directory)
            config_path = out / "input.json"
            config_path.write_text(json.dumps({"upstreams": [{"name": "普通仓", "url": root_url}]}),
                                   encoding="utf-8")
            (out / collect.DENYLIST_FILENAME).write_text(json.dumps({
                "version": 1, "sites": [], "configs": [], "lives": [blocked_digest]}), encoding="utf-8")
            (out / collect.LIVE_M3U_FILENAME).write_text(
                "#EXTM3U\n#EXTINF:-1,CCTV1\nhttps://old.test/old-stream\n", encoding="utf-8")
            (out / "tvbox-live.json").write_text(json.dumps({
                "sites": [], "lives": [{"name": "旧直播", "url": "https://old.test/old-stream"}]}), encoding="utf-8")
            args = ["collect.py", "--config", str(config_path), "--out", directory, "--min-sites", "0"]
            freshness = {"ok": True, "reason": "fresh", "updated_at": NOW.isoformat(),
                         "evidence": "mock-last-modified"}
            with mock.patch.object(sys, "argv", args), \
                    mock.patch.object(collect, "fetch_with_mirrors", return_value=(source_config, root_url)), \
                    mock.patch.object(live_freshness, "assess_source_freshness", return_value=freshness), \
                    mock.patch("sys.stdout", new_callable=io.StringIO):
                collect.main()
            output = (out / collect.LIVE_M3U_FILENAME).read_text(encoding="utf-8")
            manifest = json.loads((out / collect.LIVE_JSON_FILENAME).read_text(encoding="utf-8"))
            catalog = json.loads((out / "tvbox-live.json").read_text(encoding="utf-8"))
            persisted = json.loads((out / collect.DENYLIST_FILENAME).read_text(encoding="utf-8"))
            self.assertEqual(live_channels.parse_playlist(output), [])
            self.assertNotIn("old-stream", output)
            self.assertEqual(manifest["channel_count"], 0)
            self.assertEqual(manifest["source_count"], 0)
            self.assertEqual(catalog.get("lives", []), [])
            self.assertIn(blocked_digest, persisted["lives"])
            self.assertEqual(collect.LIVE_DIAGNOSTICS[SOURCE], "adult-fingerprint")


class FreshnessBoundaryReviewTests(OfflineReviewCase):
    def test_github_cdn_header_cannot_replace_stale_file_commit(self):
        body = json.dumps([{"commit": {"committer": {"date": "2026-10-01T00:00:00Z"},
                                        "author": {"date": "2026-12-04T00:00:00Z"}}}]).encode()
        self.api.side_effect = None
        self.api.return_value = Response(body)
        result = live_freshness.assess_source_freshness(
            "https://cdn.jsdelivr.net/gh/owner/repo@main/list.m3u", now=NOW,
            headers={"Last-Modified": format_datetime(NOW), "Date": format_datetime(NOW)})
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "stale")
        self.assertEqual(result["evidence"], "github-file-commit")
        self.http.assert_not_called()

    def test_http_redirect_to_github_uses_actual_file_history(self):
        self.serve(b"", url="https://raw.githubusercontent.com/owner/repo/main/list.m3u")
        body = json.dumps([{"commit": {"committer": {"date": "2026-11-30T00:00:00Z"}}}]).encode()
        self.api.side_effect = None
        self.api.return_value = Response(body)
        decision = live_freshness.assess_source_freshness(SOURCE, now=NOW)
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["evidence"], "github-file-commit")
        request = self.api.call_args.args[0]
        self.assertIn("path=list.m3u", request.full_url)
        self.assertIn("sha=main", request.full_url)

    def test_cached_timestamp_is_rechecked_against_each_calendar_month_cutoff(self):
        body = json.dumps([{"commit": {"committer": {"date": "2026-11-30T00:00:00Z"}}}]).encode()
        self.api.side_effect = None
        self.api.return_value = Response(body)
        url = "https://raw.githubusercontent.com/owner/repo/main/list.m3u"
        self.assertTrue(live_freshness.assess_source_freshness(url, now=NOW)["ok"])
        self.assertFalse(live_freshness.assess_source_freshness(url, now=NOW + timedelta(days=40))["ok"])
        self.api.assert_called_once()

    def test_token_is_blocked_on_external_and_http_redirects(self):
        handler = live_freshness._GitHubRedirectHandler()
        request = urllib.request.Request("https://api.github.com/repos/owner/repo/commits",
                                         headers={"Authorization": "Bearer review-test-token"})
        for target in ("https://attacker.test/receive", "http://api.github.com/receive",
                       "https://api.github.com.attacker.test/receive"):
            with self.subTest(target=target):
                with self.assertRaises(urllib.error.HTTPError):
                    handler.redirect_request(request, None, 302, "Found", {}, target)


if __name__ == "__main__":
    unittest.main()
