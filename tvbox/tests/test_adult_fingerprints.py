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


def set_fresh_last_modified(response):
    now = datetime.now(timezone.utc)
    collect.LIVE_SCAN_NOW = now
    response.headers = {"Last-Modified": format_datetime(now - timedelta(days=1))}
    return response


CHINESE_TEST_CHANNELS = (
    "CCTV1", "CCTV-4国际中文", "CCTV5+体育赛事HD", "CCTV4K", "CCTV8K", "CETV-1",
    "中国教育电视台一套", "CCTV风云足球", "北京新闻综合", "上海新闻综合", "湖南卫视",
    "深圳卫视", "东方卫视", "金鹰卡通", "廣東珠江", "北京文艺", "江苏城市",
    "鳳凰中文台", "凤凰资讯", "TVB翡翠台",
)


class AdultFingerprintTests(unittest.TestCase):
    def empty_denylist(self):
        return {kind: set() for kind in ("sites", "lives", "configs")}

    def test_http_fingerprint_ignores_labels_keys_and_wrappers(self):
        original = {"name": "旧名称", "key": "old", "type": 1,
                    "api": "https://example.test/api"}
        renamed = {**original, "name": "普通电影", "key": "new", "type": "4",
                   "jar": "https://example.test/new.jar", "ext": {"label": "new"}}
        self.assertEqual(collect.site_fingerprint(original), collect.site_fingerprint(renamed))
        self.assertNotEqual(collect.site_fingerprint(original),
                            collect.site_fingerprint({**original, "api": "https://other.test/api"}))

    def test_csp_fingerprint_ignores_jars_but_preserves_rules(self):
        original = {"api": "csp_Engine", "type": 3, "jar": "https://a.test/old.jar",
                    "ext": {"url": "https://example.test/影视.json", "flags": [1, 2]}}
        renamed = {**original, "name": "电影", "type": "3", "jar": "https://b.test/new.jar",
                   "__jar": "https://b.test/new.jar",
                   "ext": {"flags": [1, 2],
                           "url": "https://example.test/%E5%BD%B1%E8%A7%86.json;md5;ABC"}}
        self.assertEqual(collect.site_fingerprint(original), collect.site_fingerprint(renamed))
        self.assertEqual(collect.site_fingerprint(original),
                         collect.site_fingerprint({**original, "type": 1}))
        self.assertNotEqual(collect.site_fingerprint(original),
                            collect.site_fingerprint({**original, "ext": "different-rule"}))

    def test_url_fingerprints_normalize_unicode_and_separate_kinds(self):
        url = "https://example.test/直播.m3u"
        encoded = "https://example.test/%E7%9B%B4%E6%92%AD.m3u"
        self.assertEqual(collect.url_fingerprint(url), collect.url_fingerprint(encoded))
        self.assertNotEqual(collect.url_fingerprint(url), collect.url_fingerprint(url, "live"))

    def test_no_previous_evidence_loads_empty_sets_without_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(collect.load_adult_denylist(temp), self.empty_denylist())
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_legacy_adult_catalog_is_migrated_without_resource_text(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            old_site = {"name": "普通旧名", "api": "https://example.test/api", "type": 1}
            old_live = {"name": "普通频道", "url": "https://example.test/list.m3u"}
            old = {"sites": [old_site], "lives": [old_live]}
            legacy = out / "tvbox-adult.json"
            legacy.write_text(json.dumps(old), encoding="utf-8")
            evidence = collect.load_adult_denylist(temp)
            self.assertEqual(evidence["sites"], {collect.site_fingerprint(old_site)})
            self.assertEqual(evidence["lives"], {collect.url_fingerprint(old_live["url"], "live")})
            self.assertEqual(evidence["configs"], set())
            self.assertTrue(legacy.exists())
            self.assertFalse((out / collect.DENYLIST_FILENAME).exists())
            self.assertNotIn("example.test", repr(evidence))
            for values in evidence.values():
                for value in values:
                    self.assertRegex(value, r"^[0-9a-f]{64}$")

    def test_previous_hashes_merge_with_legacy_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            previous = {"version": 1, "sites": ["a" * 64], "lives": ["b" * 64],
                        "configs": ["c" * 64]}
            (out / collect.DENYLIST_FILENAME).write_text(json.dumps(previous), encoding="utf-8")
            site = {"api": "csp_Engine", "type": 3, "ext": "https://example.test/rule.json"}
            (out / "tvbox-adult.json").write_text(json.dumps({"sites": [site]}), encoding="utf-8")
            evidence = collect.load_adult_denylist(temp)
            self.assertEqual(evidence["sites"], {"a" * 64, collect.site_fingerprint(site)})
            self.assertEqual(evidence["lives"], {"b" * 64})
            self.assertEqual(evidence["configs"], {"c" * 64})

    def test_invalid_fingerprint_file_is_rejected_without_replacement(self):
        invalid = ["not-json", json.dumps([]), json.dumps({"version": 2}),
                   json.dumps({"version": 1, "sites": [], "lives": []}),
                   json.dumps({"version": 1, "sites": ["https://example.test/api"],
                               "lives": [], "configs": []})]
        for raw in invalid:
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / collect.DENYLIST_FILENAME
                path.write_text(raw, encoding="utf-8")
                with self.assertRaisesRegex(SystemExit, "invalid adult denylist"):
                    collect.load_adult_denylist(temp)
                self.assertEqual(path.read_text(encoding="utf-8"), raw)

    def test_invalid_legacy_file_is_rejected_without_replacement(self):
        for raw in ("not-json", "[]", '{"sites": null}'):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "tvbox-adult.json"
                path.write_text(raw, encoding="utf-8")
                with self.assertRaisesRegex(SystemExit, "invalid legacy adult catalog"):
                    collect.load_adult_denylist(temp)
                self.assertEqual(path.read_text(encoding="utf-8"), raw)

    def test_known_hash_rejects_neutral_site_and_live_before_insertion(self):
        site = {"name": "普通电影", "api": "https://example.test/api", "type": 1}
        live = {"name": "电视直播", "url": "https://example.test/list.m3u"}
        sites, lives, blocked_sites, blocked_lives = {}, {}, set(), set()
        collect.add_site_record(sites, blocked_sites, site,
                                adult_fingerprints={collect.site_fingerprint(site)})
        collect.add_live_record(lives, blocked_lives, live,
                                adult_fingerprints={collect.url_fingerprint(live["url"], "live")})
        self.assertEqual(sites, {})
        self.assertEqual(lives, {})
        self.assertIn(collect.site_identity(site["api"], site), blocked_sites)
        self.assertIn(live["url"], blocked_lives)

    def test_guards_reject_hashes_in_raw_and_serialized_catalogs(self):
        site = {"name": "普通电影", "api": "https://example.test/api", "type": 1}
        live = {"name": "电视直播", "url": "https://example.test/list.m3u"}
        evidence = self.empty_denylist()
        evidence["sites"].add(collect.site_fingerprint(site))
        evidence["lives"].add(collect.url_fingerprint(live["url"], "live"))
        for bucket in ("video", "live", "audio", "all", "adult"):
            for sites, lives, data in (([site], [], {}), ([], [live], {}),
                                       ([], [], {"sites": [site]}), ([], [], {"lives": [live]})):
                with self.subTest(bucket=bucket, data=data, sites=sites, lives=lives):
                    with self.assertRaisesRegex(SystemExit, "blocked fingerprint"):
                        collect.validate_adult_isolation(bucket, sites, lives, data, evidence)

    def run_fixture(self, config, out, payload, fetch=None):
        args = ["collect.py", "--config", str(config), "--out", str(out), "--workers", "1",
                "--min-sites", "1"]
        names = ["CCTV-1综合频道"]

        def checked_live(url, *_args, **_kwargs):
            channel = {"name": names[0], "url": f"https://streams.example.test/{len(collect.LIVE_PLAYLISTS) + 1}.m3u8",
                       "group": "央视"}
            collect.LIVE_PLAYLISTS[url] = {
                "channels": [channel], "freshness": {"updated_at": "2026-12-04T00:00:00+00:00",
                                                       "evidence": "http-last-modified"},
                "final_url": url, "parsed_addresses": 1,
            }
            return True, names

        with mock.patch.object(sys, "argv", args), \
                mock.patch.object(collect, "fetch_with_mirrors", side_effect=fetch,
                                  return_value=(json.dumps(payload).encode("utf-8"), "https://example.test/root.json")), \
                mock.patch.object(collect, "inspect_site_rules"), \
                mock.patch.object(collect, "probe_http_site", return_value=(True, "ok")) as probe, \
                mock.patch.object(collect, "check_jar", return_value=True) as jar, \
                mock.patch.object(collect, "check_live", side_effect=checked_live) as live:
            collect.main()
        return probe, jar, live

    def test_legacy_hashes_block_renamed_sources_across_later_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            config = out / "upstreams.json"
            config.write_text(json.dumps({"directs": [{"name": "普通入口",
                               "url": "https://example.test/root.json"}]}), encoding="utf-8")
            csp = {"name": "普通规则", "api": "csp_Engine", "type": 3,
                   "ext": "https://example.test/rule.json", "jar": "https://example.test/old.jar"}
            old_live = {"name": "电视列表", "url": "https://example.test/old.m3u"}
            (out / "tvbox-adult.json").write_text(json.dumps({"sites": [csp], "lives": [old_live]}),
                                                   encoding="utf-8")
            safe = {"name": "正常电影源", "api": "https://safe.test/api", "type": 1}
            safe_live = {"name": "普通电视直播", "url": "https://safe.test/tv.m3u"}
            payload = {"sites": [safe, {**csp, "name": "另一个普通名", "type": "3",
                                      "jar": "https://new.test/different.jar"}],
                       "lives": [safe_live, {**old_live, "name": "全国电视"}]}
            for run in range(2):
                with self.subTest(run=run):
                    probe, jar, live = self.run_fixture(config, out, payload)
                    self.assertEqual([call.args[0]["api"] for call in probe.call_args_list], [safe["api"]])
                    jar.assert_not_called()
                    self.assertEqual([call.args[0] for call in live.call_args_list], [safe_live["url"]])
                    exported = json.loads((out / "tvbox-all.json").read_text(encoding="utf-8"))
                    self.assertEqual([item["api"] for item in exported["sites"]], [safe["api"]])
                    self.assertEqual([item["url"] for item in exported["lives"]], [collect.LIVE_TXT_URL])
                    self.assertFalse((out / "tvbox-adult.json").exists())
                    raw = (out / collect.DENYLIST_FILENAME).read_text(encoding="utf-8")
                    evidence = json.loads(raw)
                    self.assertEqual(evidence["sites"], [collect.site_fingerprint(csp)])
                    self.assertNotIn("https://", raw)
                    self.assertNotIn("普通规则", raw)

    def test_late_adult_jar_variant_removes_earlier_wrapper_before_probe(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            config = out / "upstreams.json"
            config.write_text(json.dumps({"directs": [{"name": "普通入口",
                               "url": "https://example.test/root.json"}]}), encoding="utf-8")
            csp = {"name": "普通规则", "api": "csp_Engine", "type": 3,
                   "ext": "https://example.test/rule.json", "jar": "https://example.test/one.jar"}
            safe = {"name": "正常电影源", "api": "https://safe.test/api", "type": 1}
            payload = {"sites": [csp, {**csp, "name": "成人资源", "jar": "https://example.test/two.jar"},
                                 safe]}
            probe, jar, live = self.run_fixture(config, out, payload)
            jar.assert_not_called()
            live.assert_not_called()
            self.assertEqual([call.args[0]["api"] for call in probe.call_args_list], [safe["api"]])
            evidence = collect.load_adult_denylist(temp)
            self.assertIn(collect.site_fingerprint(csp), evidence["sites"])

    def test_known_config_hash_is_never_fetched_and_failure_preserves_outputs(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            url = "https://example.test/root.json"
            config = out / "upstreams.json"
            config.write_text(json.dumps({"directs": [{"name": "普通入口", "url": url}]}), encoding="utf-8")
            evidence = {"version": 1, "sites": [], "lives": [], "configs": [collect.url_fingerprint(url)]}
            deny_path = out / collect.DENYLIST_FILENAME
            deny_path.write_text(json.dumps(evidence), encoding="utf-8")
            old_path = out / "tvbox-video.json"
            old_path.write_text('{"name":"keep-old"}', encoding="utf-8")
            before = {path: path.read_bytes() for path in (deny_path, old_path)}
            args = ["collect.py", "--config", str(config), "--out", str(out), "--min-sites", "1"]
            with mock.patch.object(sys, "argv", args), \
                    mock.patch.object(collect, "fetch_with_mirrors") as fetch:
                with self.assertRaisesRegex(SystemExit, "only 0 verified sites"):
                    collect.main()
            fetch.assert_not_called()
            for path, raw in before.items():
                self.assertEqual(path.read_bytes(), raw)

    def test_unicode_escaped_json_groups_and_stream_urls_reject_entire_playlist(self):
        rows = [{"name": name, "url": f"https://example.test/{i}.m3u8"}
                for i, name in enumerate(CHINESE_TEST_CHANNELS)]
        payloads = [
            [{**rows[0], "group": "成人频道"}] + rows[1:],
            [{**rows[0], "url": "https://example.test/成人/stream.m3u8"}] + rows[1:],
            {"data": rows, "group": "成人分组"},
        ]
        url = "https://example.test/channels.json"
        for payload in payloads:
            with self.subTest(payload=payload):
                raw = json.dumps(payload).encode("utf-8")
                self.assertFalse(collect.is_adult_text(raw.decode("utf-8")))
                response = mock.MagicMock()
                response.__enter__.return_value = response
                response.status = 200
                response.geturl.return_value = url
                response.read.return_value = raw
                set_fresh_last_modified(response)
                collect.LIVE_ADULT.clear()
                with mock.patch.object(collect.urllib.request, "urlopen", return_value=response):
                    self.assertEqual(collect.check_live(url), (False, []))
                self.assertIn(url, collect.LIVE_ADULT)
                response.read.assert_called_once_with(2_000_000)

    def test_ordinary_unicode_escaped_json_playlist_remains_accepted(self):
        rows = [{"name": name, "url": f"https://example.test/{i}.m3u8"}
                for i, name in enumerate(CHINESE_TEST_CHANNELS)]
        url = "https://example.test/channels.json"
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.geturl.return_value = url
        response.read.return_value = json.dumps({"list": rows, "group": "普通电影"}).encode("utf-8")
        set_fresh_last_modified(response)
        collect.LIVE_ADULT.clear()
        with mock.patch.object(collect.urllib.request, "urlopen", return_value=response):
            self.assertEqual(collect.check_live(url), (True, [row["name"] for row in rows]))
        self.assertNotIn(url, collect.LIVE_ADULT)

    def test_known_adult_http_api_cannot_return_as_type3(self):
        original = {"name": "旧记录", "api": "https://example.test/api", "type": 1}
        evidence = self.empty_denylist()
        evidence["sites"].add(collect.site_fingerprint(original))
        for new_type in (3, "3"):
            with self.subTest(new_type=new_type):
                disguised = {**original, "name": "普通规则", "type": new_type,
                             "ext": "https://example.test/ordinary.json"}
                self.assertNotEqual(collect.site_fingerprint(original), collect.site_fingerprint(disguised))
                sites, blocked = {}, set()
                collect.add_site_record(sites, blocked, disguised, adult_fingerprints=evidence["sites"])
                self.assertEqual(sites, {})
                for raw, exported in (([disguised], {}), ([], {"sites": [disguised]})):
                    with self.assertRaisesRegex(SystemExit, "blocked fingerprint"):
                        collect.validate_adult_isolation("all", raw, [], exported, evidence)

    def test_late_http_api_evidence_removes_earlier_type3_disguise_before_probe(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            config = out / "upstreams.json"
            config.write_text(json.dumps({"directs": [{"name": "普通入口",
                               "url": "https://example.test/root.json"}]}), encoding="utf-8")
            api = "https://example.test/api"
            safe = {"name": "正常电影源", "api": "https://safe.test/api", "type": 1}
            payload = {"sites": [{"name": "普通规则", "api": api, "type": 3},
                                 {"name": "成人电影", "api": api, "type": 1}, safe]}
            probe, jar, live = self.run_fixture(config, out, payload)
            self.assertEqual([call.args[0]["api"] for call in probe.call_args_list], [safe["api"]])
            jar.assert_not_called()
            live.assert_not_called()

    def test_self_named_adult_config_taints_previously_fetched_child_alias(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            config = out / "upstreams.json"
            shared, parent, safe_url = (f"https://example.test/{name}.json"
                                        for name in ("shared", "parent", "safe"))
            config.write_text(json.dumps({"directs": [{"name": "普通入口", "url": url}
                                                       for url in (shared, parent, safe_url)]}),
                              encoding="utf-8")
            rejected = {"name": "普通副本", "api": "https://example.test/api", "type": 1}
            safe = {"name": "正常电影源", "api": "https://safe.test/api", "type": 1}
            payloads = {shared: {"sites": [rejected]},
                        parent: {"name": "成人资源", "urls": [{"name": "普通子仓", "url": shared}]},
                        safe_url: {"sites": [safe]}}
            fetched = []

            def fetch(url, **_kwargs):
                fetched.append(url)
                return json.dumps(payloads[url]).encode("utf-8"), url

            probe, jar, live = self.run_fixture(config, out, {}, fetch)
            self.assertCountEqual(fetched, [shared, parent, safe_url])
            self.assertEqual([call.args[0]["api"] for call in probe.call_args_list], [safe["api"]])
            jar.assert_not_called()
            live.assert_not_called()
            evidence = collect.load_adult_denylist(temp)
            self.assertIn(collect.site_fingerprint(rejected), evidence["sites"])
            self.assertTrue({collect.url_fingerprint(url) for url in (shared, parent)} <= evidence["configs"])


if __name__ == "__main__":
    unittest.main()
