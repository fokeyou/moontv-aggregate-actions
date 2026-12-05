import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import collect  # noqa: E402


NOW = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)
ROOT_URL = "https://configs.example.test/root.json"


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz is not None else NOW.replace(tzinfo=None)


def playlist_response(url, body, modified=NOW - timedelta(days=1), final_url=None):
    response = mock.MagicMock()
    response.__enter__.return_value = response
    response.status = 200
    response.geturl.return_value = final_url or url
    response.headers = {} if modified is None else {"Last-Modified": format_datetime(modified)}
    response.read.return_value = body.encode("utf-8") if isinstance(body, str) else body
    return response


def run_main(test, outdir, lives, responses, min_sites=0):
    config_path = outdir / "upstreams.json"
    config_path.write_text(json.dumps({"directs": [{"name": "普通直播目录", "url": ROOT_URL}]}),
                           encoding="utf-8")
    args = ["collect.py", "--config", str(config_path), "--out", str(outdir),
            "--workers", "1", "--min-sites", str(min_sites)]
    payload = {"name": "正常目录", "lives": lives}

    def fake_urlopen(request, *args, **kwargs):
        url = request.full_url
        if url not in responses:
            raise AssertionError(f"unexpected URL request: {url}")
        result = responses[url]
        if isinstance(result, BaseException):
            raise result
        return result

    with mock.patch.object(sys, "argv", args), \
            mock.patch.object(collect, "datetime", FixedDateTime), \
            mock.patch.object(collect, "fetch_with_mirrors",
                              return_value=(json.dumps(payload, ensure_ascii=False).encode("utf-8"), ROOT_URL)), \
            mock.patch.object(collect, "inspect_site_rules"), \
            mock.patch.object(collect.urllib.request, "urlopen", side_effect=fake_urlopen):
        collect.main()


class LiveCollectionIntegrationTests(unittest.TestCase):
    def test_main_filters_nonfresh_nonchinese_and_adult_sources_and_merges_routes(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            source_a = "https://lists.example.test/a.m3u"
            source_b = "https://lists.example.test/b.m3u"
            stale = "https://lists.example.test/stale.m3u"
            unknown = "https://lists.example.test/unknown.m3u"
            foreign = "https://lists.example.test/foreign.m3u"
            adult = "https://lists.example.test/adult.m3u"
            lives = [{"name": "普通直播列表", "url": url}
                     for url in (source_a, source_b, stale, unknown, foreign, adult)]
            body_a = (
                "#EXTM3U\n"
                '#EXTINF:-1 group-title="央视",CCTV4国际中文HD\nhttps://media.example.test/a-cctv4.m3u8\n'
                '#EXTINF:-1 group-title="央视",CCTV5体育赛事HD\nhttps://media.example.test/a-cctv5.m3u8\n'
            )
            body_b = (
                "#EXTM3U\n"
                '#EXTINF:-1 group-title="央视",CCTV-4国际中文\nhttps://media.example.test/b-cctv4.m3u8\n'
                '#EXTINF:-1 group-title="央视",CCTV4K超高清\nhttps://media.example.test/b-cctv4k.m3u8\n'
                '#EXTINF:-1 group-title="央视",CCTV5+体育赛事HD\nhttps://media.example.test/b-cctv5plus.m3u8\n'
            )
            foreign_body = "#EXTM3U\n#EXTINF:-1 group-title=\"US\",BBC News\nhttps://media.example.test/bbc.m3u8\n"
            adult_body = json.dumps({"group": "成人频道", "channels": [
                {"name": "CCTV-1综合频道", "url": "https://media.example.test/hidden.m3u8"}
            ]}, ensure_ascii=False)
            responses = {
                source_a: playlist_response(source_a, body_a),
                source_b: playlist_response(source_b, body_b),
                stale: playlist_response(stale, body_a, modified=NOW - timedelta(days=45)),
                unknown: playlist_response(unknown, body_a, modified=None),
                foreign: playlist_response(foreign, foreign_body),
                adult: playlist_response(adult, adult_body),
            }

            run_main(self, out, lives, responses)

            live_catalog = json.loads((out / "tvbox-live.json").read_text(encoding="utf-8"))
            fallback = json.loads((out / "tvbox-all.json").read_text(encoding="utf-8"))
            manifest = json.loads((out / collect.LIVE_JSON_FILENAME).read_text(encoding="utf-8"))
            m3u = (out / collect.LIVE_M3U_FILENAME).read_text(encoding="utf-8")
            expected_owned = collect.LIVE_TXT_URL
            grouped_txt = (out / collect.LIVE_TXT_FILENAME).read_text(encoding="utf-8")
            self.assertIn("📺央视频道,#genre#", grouped_txt)
            self.assertIn("CCTV-4,https://media.example.test/a-cctv4.m3u8", grouped_txt)
            self.assertEqual([item["url"] for item in live_catalog.get("lives", [])], [expected_owned])
            self.assertEqual([item["url"] for item in fallback.get("lives", [])], [expected_owned])
            self.assertEqual(manifest["source_count"], 2)
            self.assertEqual(manifest["channel_count"], 4)
            channels = {channel["name"]: channel for channel in manifest["channels"]}
            self.assertEqual(set(channels), {"CCTV-4", "CCTV-4K", "CCTV-5", "CCTV-5+"})
            self.assertCountEqual(channels["CCTV-4"]["urls"], [
                "https://media.example.test/a-cctv4.m3u8", "https://media.example.test/b-cctv4.m3u8"])
            self.assertEqual(channels["CCTV-4K"]["urls"], ["https://media.example.test/b-cctv4k.m3u8"])
            self.assertEqual(channels["CCTV-5"]["urls"], ["https://media.example.test/a-cctv5.m3u8"])
            self.assertEqual(channels["CCTV-5+"]["urls"], ["https://media.example.test/b-cctv5plus.m3u8"])
            self.assertIn("CCTV-4K", m3u)
            self.assertIn("CCTV-5+", m3u)
            for filename in ("tvbox-video.json", "tvbox-live.json", "tvbox-audio.json", "tvbox-all.json"):
                data = json.loads((out / filename).read_text(encoding="utf-8"))
                self.assertTrue(all(live["url"] == expected_owned for live in data.get("lives", [])), filename)
                for original_url in (source_a, source_b, stale, unknown, foreign, adult):
                    self.assertNotIn(original_url, json.dumps(data), filename)
            denylist = collect.load_adult_denylist(out)
            self.assertIn(collect.url_fingerprint(adult, "live"), denylist["lives"])
            self.assertEqual(responses[stale].read.call_count, 0)
            self.assertEqual(responses[unknown].read.call_count, 0)

    def test_empty_fresh_live_set_replaces_stale_owned_artifacts(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            stale = "https://lists.example.test/stale.m3u"
            unknown = "https://lists.example.test/unknown.m3u"
            foreign = "https://lists.example.test/foreign.m3u"
            lives = [{"name": "普通直播列表", "url": url} for url in (stale, unknown, foreign)]
            valid_body = "#EXTM3U\n#EXTINF:-1 group-title=\"央视\",CCTV-1综合频道\nhttps://media.example.test/old.m3u8\n"
            old_files = {
                "tvbox-live.json": b'{"name":"stale live catalog","lives":[{"url":"https://old.test/live"}]}',
                "tvbox-all.json": b'{"name":"old fallback","lives":[{"url":"https://old.test/live"}]}',
                collect.LIVE_JSON_FILENAME: b'{"channel_count":99}',
                collect.LIVE_M3U_FILENAME: b"#EXTM3U\nhttps://old.test/live\n",
                collect.LIVE_TXT_FILENAME: b"old grouped playlist",
            }
            for name, content in old_files.items():
                (out / name).write_bytes(content)
            responses = {
                stale: playlist_response(stale, valid_body, modified=NOW - timedelta(days=45)),
                unknown: playlist_response(unknown, valid_body, modified=None),
                foreign: playlist_response(foreign,
                    "#EXTM3U\n#EXTINF:-1 group-title=\"USA\",BBC News\nhttps://media.example.test/bbc.m3u8\n"),
            }

            run_main(self, out, lives, responses)

            live_catalog = json.loads((out / "tvbox-live.json").read_text(encoding="utf-8"))
            fallback = json.loads((out / "tvbox-all.json").read_text(encoding="utf-8"))
            manifest = json.loads((out / collect.LIVE_JSON_FILENAME).read_text(encoding="utf-8"))
            self.assertFalse(live_catalog.get("lives"))
            self.assertFalse(fallback.get("lives"))
            self.assertEqual(manifest["channel_count"], 0)
            self.assertEqual(manifest["source_count"], 0)
            m3u = (out / collect.LIVE_M3U_FILENAME).read_text(encoding="utf-8")
            self.assertTrue(m3u.startswith("#EXTM3U"))
            self.assertNotIn("old.test", m3u)
            self.assertNotIn("old.m3u8", m3u)
            grouped_txt = (out / collect.LIVE_TXT_FILENAME).read_text(encoding="utf-8")
            self.assertEqual(grouped_txt, "")

    def test_verification_failure_does_not_replace_any_existing_output(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            live_url = "https://lists.example.test/unreachable.m3u"
            lives = [{"name": "普通直播列表", "url": live_url}]
            old_files = {
                "tvbox-video.json": b"old video",
                "tvbox-live.json": b"old live catalog",
                "tvbox-audio.json": b"old audio",
                "tvbox-all.json": b"old fallback",
                "tvbox-multi-repo.json": b"old repos",
                collect.DENYLIST_FILENAME: b'{"version":1,"sites":[],"lives":[],"configs":[]}',
                collect.LIVE_JSON_FILENAME: b"old live manifest",
                collect.LIVE_M3U_FILENAME: b"old merged playlist",
                collect.LIVE_TXT_FILENAME: b"old grouped playlist",
                "state.json": b"old state",
                "report.md": b"old report",
                "tvbox-adult.json": b'{"sites":[],"lives":[]}',
                "tvbox-yellow.json": b"old yellow catalog",
            }
            for name, content in old_files.items():
                (out / name).write_bytes(content)
            failing = RuntimeError("mocked offline verification failure")

            with self.assertRaisesRegex(SystemExit, "only 0 verified sites"):
                run_main(self, out, lives, {live_url: failing}, min_sites=1)

            for name, content in old_files.items():
                self.assertEqual((out / name).read_bytes(), content, name)
            self.assertFalse((out / (collect.LIVE_M3U_FILENAME + ".tmp")).exists())


if __name__ == "__main__":
    unittest.main()
