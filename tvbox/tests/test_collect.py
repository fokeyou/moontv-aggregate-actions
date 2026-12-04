import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import collect  # noqa: E402


class ClassificationTests(unittest.TestCase):
    def test_tls_verification_is_enabled(self):
        self.assertTrue(collect.SSL_CTX.check_hostname)
        self.assertEqual(collect.SSL_CTX.verify_mode, collect.ssl.CERT_REQUIRED)

    def test_jar_probe_strips_md5_annotation_but_keeps_tls_verification(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = b"PKjar"
        with mock.patch.object(collect.urllib.request, "urlopen", return_value=response) as open_url:
            self.assertTrue(collect.check_jar("https://example.test/engine.jar;md5;ABCDEF"))
        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.test/engine.jar")
        self.assertIs(open_url.call_args.kwargs["context"], collect.SSL_CTX)

    def test_fetch_preserves_percent_encoded_chinese_path(self):
        self.assertEqual(collect.normalize_url("https://example.test/影视.json"),
                         "https://example.test/%E5%BD%B1%E8%A7%86.json")
        self.assertEqual(collect.normalize_url("https://[2001:db8::1]:443/live.m3u"),
                         "https://[2001:db8::1]:443/live.m3u")
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = "https://example.test/%E5%BD%B1%E8%A7%86.json"
        response.read.return_value = b"{}"
        encoded = "https://example.test/%E5%BD%B1%E8%A7%86.json"
        with mock.patch.object(collect.urllib.request, "urlopen", return_value=response) as open_url:
            _raw, final_url = collect.fetch_with_mirrors(encoded)
        self.assertEqual(open_url.call_args.args[0].full_url, encoded)
        self.assertEqual(final_url, encoded)

    def test_explicit_adult_and_yellow_markers_are_separate(self):
        for value in ("adult", "porn", "Pornhub", "十八禁", "🔞多仓", "https://example.test/%E6%88%90%E4%BA%BA.json"):
            with self.subTest(value=value):
                self.assertTrue(collect.is_adult_text(value))
        for value in ("黄色资源", "福利影视", "情色仓", "https://example.test/%E9%BB%84%E8%89%B2.json"):
            with self.subTest(value=value):
                self.assertTrue(collect.is_yellow_text(value))
                self.assertFalse(collect.is_adult_text(value))

    def test_explicit_adult_marker_takes_priority_over_yellow(self):
        self.assertEqual(collect.classify({"name": "成人福利视频", "api": "https://example.test/api"}), "adult")
        self.assertEqual(collect.classify({"name": "黄色资源", "api": "https://example.test/api"}), "yellow")

    def test_normal_video_live_and_audio_categories(self):
        self.assertEqual(collect.classify({"name": "常规影视", "api": "https://example.test/api"}), "video")
        self.assertEqual(collect.classify({"name": "电视直播", "api": "https://example.test/live"}), "live")
        self.assertEqual(collect.classify({"name": "世界听书", "api": "https://example.test/audio"}), "audio")

    def test_live_channel_names_can_mark_sensitive_categories(self):
        live = {"name": "普通直播", "url": "https://example.test/live.m3u"}
        self.assertEqual(collect.classify_live_channels(live, ["成人直播"]), "adult")
        self.assertEqual(collect.classify_live_channels(live, ["黄色频道"]), "yellow")
        adult_source = {**live, "__source": "🔞成人仓"}
        self.assertEqual(collect.classify_live_channels(adult_source, ["黄色频道"]), "adult")
        self.assertEqual(collect.classify_live_channels(live, ["CCTV-1"]), "live")

    def test_non_adult_18_reference_is_not_classified_as_adult(self):
        self.assertFalse(collect.is_adult_text("仓库TVBOX (1).json"))
        self.assertFalse(collect.is_adult_text("https://example.test/LC18/video.json"))


class CloudDriveFilteringTests(unittest.TestCase):
    def test_explicit_cloud_terms_and_known_hosts_are_detected(self):
        for value in ("网盘搜索", "云盘播放", "csp_PanShare", "PikPak", "https://pan.quark.cn/s/abc"):
            with self.subTest(value=value):
                self.assertTrue(collect.is_cloud_text(value) or collect.is_cloud_url(value))

    def test_cloud_providers_and_percent_encoded_nested_urls_are_detected(self):
        for label in ("盤搜", "盤搜索"):
            with self.subTest(label=label):
                self.assertTrue(collect.is_cloud_text(label))
        for api in ("csp_Quark", "csp_Ali", "csp_PanSou", "csp_PanSearch", "csp_UpYun",
                    "csp_AList", "csp_WebDav"):
            with self.subTest(api=api):
                self.assertTrue(collect.is_cloud_site({"api": api}))
        encoded = "https://example.test/proxy?url=https%3A%2F%2Fpan.quark.cn%2Fs%2Fabc"
        self.assertTrue(collect.is_cloud_site({"api": "csp_XPath", "ext": encoded}))
        protocol_relative = '{"url":"//pan.quark.cn/s/abc"}'
        self.assertTrue(collect.is_cloud_site({"api": "csp_XPath", "ext": protocol_relative}))

    def test_generic_sharing_and_tvbox_types_are_not_cloud_drive_signals(self):
        self.assertFalse(collect.is_cloud_site({"key": "spider_42", "name": "分享热播", "type": 4,
                                                "api": "https://example.test/api/tvbox/source/42"}))
        self.assertFalse(collect.is_cloud_site({"key": "csp_xml_ckzy", "name": "ckzy", "type": 1,
                                                "api": "https://example.test/api.php/provide/vod"}))

    def test_cloud_urls_in_csp_ext_and_live_picture_are_detected(self):
        self.assertTrue(collect.is_cloud_site({"api": "csp_XPath", "ext": "https://pan.quark.cn/s/abc"}))
        self.assertTrue(collect.is_cloud_live({"url": "https://example.test/live.m3u",
                                              "pic": "https://1drv.ms/u/s!abc"}))

    def test_live_playlist_and_metadata_paths_resolve_against_source_url(self):
        lives, blocked = {}, set()
        collect.add_live_record(lives, blocked,
                                {"name": "TV", "url": "./playlist.m3u", "epg": "./epg.xml",
                                 "logo": "../logo.png"},
                                source_url="https://cdn.example.test/repo/config/index.json")
        item = next(iter(lives.values()))
        self.assertEqual(item["url"], "https://cdn.example.test/repo/config/playlist.m3u")
        self.assertEqual(item["epg"], "https://cdn.example.test/repo/config/epg.xml")
        self.assertEqual(item["logo"], "https://cdn.example.test/repo/logo.png")

    def test_cloud_entries_are_removed_and_blocked(self):
        sites, blocked = {}, set()
        api = "https://example.test/api.php"
        collect.add_site_record(sites, blocked, {"name": "影视站", "api": api})
        collect.add_site_record(sites, blocked, {"name": "百度网盘搜索", "api": api})
        self.assertNotIn(api, sites)
        self.assertIn(api, blocked)

    def test_cloud_csp_variant_does_not_remove_safe_variants(self):
        sites, blocked = {}, set()
        collect.add_site_record(sites, blocked, {"name": "XPath", "api": "csp_XPath", "ext": "safe.json"})
        collect.add_site_record(sites, blocked, {"name": "XPath", "api": "csp_XPath",
                                                  "ext": "https://pan.quark.cn/s/abc"})
        self.assertEqual(len(sites), 1)
        self.assertEqual(next(iter(sites.values()))["ext"], "safe.json")
        self.assertNotIn("csp_XPath", blocked)

    def test_multirepo_resolves_relative_child_urls_against_redirect_url(self):
        raw = json.dumps({"urls": [{"name": "Child", "url": "./child.json"}]}).encode("utf-8")
        self.assertEqual(collect.extract_multi(raw, "https://cdn.example.test/repo/index.json"),
                         [("Child", "https://cdn.example.test/repo/child.json")])

    def test_multirepo_keeps_category_children_and_drops_cloud_children(self):
        raw = json.dumps({"urls": [
            {"name": "影视仓", "url": "https://example.test/video.json"},
            {"name": "🔞成人资源仓", "url": "https://example.test/adult.json"},
            {"name": "网盘搜索", "url": "https://example.test/pan.json"},
        ]}, ensure_ascii=False).encode("utf-8")
        self.assertEqual(collect.extract_multi(raw), [
            ("影视仓", "https://example.test/video.json"),
            ("🔞成人资源仓", "https://example.test/adult.json"),
        ])


class OutputTests(unittest.TestCase):
    def test_adult_duplicate_is_kept_and_wins_over_regular_copy(self):
        sites, blocked = {}, set()
        api = "https://example.test/api.php"
        collect.add_site_record(sites, blocked, {"name": "Ordinary", "api": api})
        collect.add_site_record(sites, blocked, {"name": "影视站", "api": api}, source_context="成人资源仓")
        self.assertEqual(collect.classify(sites[api]), "adult")
        self.assertNotIn(api, blocked)

    def test_yellow_parent_context_is_preserved_for_neutral_site(self):
        sites, blocked = {}, set()
        api = "https://example.test/yellow.php"
        collect.add_site_record(sites, blocked, {"name": "影视站", "api": api}, source_context="黄色资源仓")
        self.assertEqual(collect.classify(sites[api]), "yellow")

    def test_parent_live_label_does_not_reclassify_child_sites(self):
        site = {"name": "普通影视站", "api": "https://example.test/api", "__source": "直播合集"}
        self.assertEqual(collect.classify(site), "video")

    def test_adult_emoji_parent_context_survives_name_cleaning(self):
        sites, blocked = {}, set()
        api = "https://example.test/adult-api"
        collect.add_site_record(sites, blocked, {"name": "普通站", "api": api},
                                source_context="🔞", source_url="https://example.test/adult.json")
        self.assertEqual(collect.classify(sites[api]), "adult")

    def test_csp_sites_keep_distinct_ext_and_resolved_site_jars(self):
        sites, blocked = {}, set()
        source_url = "https://example.test/repo/config.json"
        for ext, jar in (("assets/one.json", "../one.jar"), ("assets/two.json", "../two.jar")):
            collect.add_site_record(sites, blocked,
                                    {"name": "XPath", "type": 3, "api": "csp_XPath", "ext": ext, "jar": jar},
                                    source_url=source_url)
        self.assertEqual(len(sites), 2)
        emitted = sorted(sites.values(), key=lambda item: item["ext"])
        self.assertEqual(emitted[0]["ext"], "https://example.test/repo/assets/one.json")
        self.assertEqual(emitted[0]["jar"], "https://example.test/one.jar")
        self.assertEqual(emitted[1]["ext"], "https://example.test/repo/assets/two.json")

    def test_relative_type3_api_and_nested_ext_paths_use_config_url(self):
        sites, blocked = {}, set()
        source_url = "https://example.test/config/index.json"
        collect.add_site_record(
            sites, blocked,
            {"name": "drpy_js_豆瓣", "type": 3, "api": "./lib/drpy2.min.js",
             "ext": {"filter": "./json/wogg.json", "engines": ["./json/bili.json", "plain"]}},
            source_url=source_url,
        )
        item = next(iter(sites.values()))
        self.assertEqual(item["api"], "https://example.test/config/lib/drpy2.min.js")
        self.assertEqual(item["ext"]["filter"], "https://example.test/config/json/wogg.json")
        self.assertEqual(item["ext"]["engines"], ["https://example.test/config/json/bili.json", "plain"])

    def test_shared_type3_http_engine_keeps_distinct_ext_rules(self):
        sites, blocked = {}, set()
        source_url = "https://example.test/config/index.json"
        for name, ext in (("Rule one", "./js/one.js"), ("Rule two", "./js/two.js")):
            collect.add_site_record(
                sites, blocked,
                {"name": name, "type": 3, "api": "./lib/drpy2.min.js", "ext": ext},
                source_url=source_url,
            )
        self.assertEqual(len(sites), 2)
        self.assertEqual({item["ext"] for item in sites.values()}, {
            "https://example.test/config/js/one.js", "https://example.test/config/js/two.js"})

    def test_type3_http_api_uses_resource_probe(self):
        site = {"type": 3, "api": "https://example.test/lib/drpy2.min.js"}
        with mock.patch.object(collect, "check_resource", return_value=(True, "ok-resource")) as resource, \
                mock.patch.object(collect, "check_site") as json_probe:
            self.assertEqual(collect.probe_http_site(site, 8), (True, "ok-resource"))
        resource.assert_called_once_with(site["api"], 8)
        json_probe.assert_not_called()

    def test_tvbox_flags_are_json_integers(self):
        self.assertIs(type(collect.tvbox_flag(True)), int)
        self.assertEqual(collect.tvbox_flag(True), 1)
        self.assertEqual(collect.tvbox_flag(False), 0)
        self.assertEqual(collect.tvbox_flag("false"), 0)

    def test_duplicate_name_renaming_keeps_raw_adult_marker_for_classification(self):
        sites, blocked = {}, set()
        collect.add_site_record(sites, blocked, {"name": "Film", "api": "csp_XPath", "ext": "one.json"})
        collect.add_site_record(sites, blocked, {"name": "🔞Film", "api": "csp_XPath", "ext": "two.json"})
        adult = next(site for site in sites.values() if site["__raw_name"] == "🔞Film")
        adult["name"] = collect.clean_name(adult["name"]) + "a1b2"
        self.assertEqual(collect.classify(adult), "adult")

    def test_site_dedup_keeps_matching_content_in_separate_categories(self):
        titles = [f"title-{i}" for i in range(20)]
        alive = {
            "https://example.test/video": {"name": "普通影视", "api": "https://example.test/video"},
            "https://example.test/yellow": {"name": "黄色影视", "api": "https://example.test/yellow"},
        }
        deduplicated, duplicate_names, duplicate_content = collect.deduplicate_site_candidates(
            alive, {api: titles for api in alive})
        self.assertEqual(set(deduplicated), set(alive))
        self.assertEqual(duplicate_names, 0)
        self.assertEqual(duplicate_content, 0)
        self.assertEqual({collect.classify(site) for site in deduplicated.values()}, {"video", "yellow"})

    def test_live_dedup_keeps_matching_lists_in_separate_categories(self):
        candidates = [
            {"url": "https://example.test/live", "__category": "live", "_n": ["CCTV-1", "CCTV-2"]},
            {"url": "https://example.test/adult", "__category": "adult", "_n": ["CCTV-1", "CCTV-2"]},
            {"url": "https://example.test/live-copy", "__category": "live", "_n": ["CCTV-1", "CCTV-2"]},
        ]
        kept, duplicates = collect.deduplicate_live_candidates(candidates)
        self.assertEqual({item["__category"] for item in kept}, {"live", "adult"})
        self.assertEqual(duplicates, 1)

    def test_nested_multi_repo_exports_adult_csp_variants_and_site_jars(self):
        root_url = "https://example.test/root.json"
        mid_url = "https://example.test/mid.json"
        mid_final_url = "https://cdn.example.test/repo/index/mid.json"
        leaf_url = "https://cdn.example.test/repo/index/leaf.json"
        leaf_final_url = "https://cdn.example.test/repo/deep/leaf.json"
        configs = {
            root_url: ({"name": "Root", "urls": [{"name": "仓入口", "url": mid_url}]},
                       "https://cdn.example.test/root.json"),
            mid_url: ({"name": "中间仓", "urls": [{"name": "🔞成人资源仓", "url": "./leaf.json"}]},
                      mid_final_url),
            leaf_url: ({
                "name": "Leaf",
                "spider": "../engine-default.jar;md5;DEFAULT",
                "sites": [
                    {"key": "xpath-one", "name": "XPath One", "type": 3, "api": "csp_XPath",
                     "ext": "./one.json", "searchable": True, "quickSearch": False},
                    {"key": "xpath-two", "name": "XPath Two", "type": 3, "api": "csp_XPath",
                     "ext": "./two.json", "jar": "../engine-two.jar;md5;TWO", "searchable": True},
                ],
            }, leaf_final_url),
        }

        def fake_fetch(url, *args, **kwargs):
            config, final_url = configs[url]
            return json.dumps(config, ensure_ascii=False).encode("utf-8"), final_url

        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "upstreams.json"
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            config_path.write_text(json.dumps({"upstreams": [{"name": "影视源", "url": root_url}],
                                               "directs": []}), encoding="utf-8")
            argv = ["collect.py", "--config", str(config_path), "--out", str(out_dir), "--min-sites", "2"]
            collect.SITE_INFO.clear()
            with mock.patch.object(collect.sys, "argv", argv), \
                    mock.patch.object(collect, "fetch_with_mirrors", side_effect=fake_fetch), \
                    mock.patch.object(collect, "check_jar", return_value=True):
                collect.main()
            adult = json.loads((out_dir / "tvbox-adult.json").read_text(encoding="utf-8"))
            video = json.loads((out_dir / "tvbox-video.json").read_text(encoding="utf-8"))
            fallback = json.loads((out_dir / "tvbox-all.json").read_text(encoding="utf-8"))
            self.assertEqual(len(adult["sites"]), 2)
            self.assertEqual(video["sites"], [])
            self.assertEqual(len(fallback["sites"]), 2)
            sites = {site["key"]: site for site in adult["sites"]}
            self.assertEqual(sites["xpath-one"]["ext"], "https://cdn.example.test/repo/deep/one.json")
            self.assertEqual(sites["xpath-one"]["jar"],
                             "https://cdn.example.test/repo/engine-default.jar;md5;DEFAULT")
            self.assertEqual(sites["xpath-two"]["ext"], "https://cdn.example.test/repo/deep/two.json")
            self.assertEqual(sites["xpath-two"]["jar"],
                             "https://cdn.example.test/repo/engine-two.jar;md5;TWO")
            self.assertIs(type(sites["xpath-one"]["searchable"]), int)
            self.assertIs(type(sites["xpath-one"]["quickSearch"]), int)

            fallback_path = out_dir / "tvbox-all.json"
            fallback_path.write_text('{"name":"keep existing"}', encoding="utf-8")
            argv[-1] = "3"
            collect.SITE_INFO.clear()
            with mock.patch.object(collect.sys, "argv", argv), \
                    mock.patch.object(collect, "fetch_with_mirrors", side_effect=fake_fetch), \
                    mock.patch.object(collect, "check_jar", return_value=True):
                with self.assertRaises(SystemExit):
                    collect.main()
            self.assertEqual(fallback_path.read_text(encoding="utf-8"), '{"name":"keep existing"}')

    def test_config_cap_prioritizes_adult_and_yellow_children(self):
        root_url = "https://example.test/root.json"
        adult_url = "https://example.test/adult.json"
        yellow_url = "https://example.test/yellow.json"
        normal_url = "https://example.test/normal.json"
        configs = {
            root_url: ({"urls": [
                {"name": "普通影视仓", "url": normal_url},
                {"name": "黄色资源仓", "url": yellow_url},
                {"name": "🔞成人资源仓", "url": adult_url},
            ]}, root_url),
            adult_url: ({"sites": [{"key": "adult-site", "name": "Adult Site",
                                     "api": "https://adult.example/api"}]}, adult_url),
            yellow_url: ({"sites": [{"key": "yellow-site", "name": "Yellow Site",
                                      "api": "https://yellow.example/api"}]}, yellow_url),
            normal_url: ({"sites": [{"key": "normal-site", "name": "Normal Site",
                                      "api": "https://normal.example/api"}]}, normal_url),
        }

        def fake_fetch(url, *args, **kwargs):
            config, final_url = configs[url]
            return json.dumps(config, ensure_ascii=False).encode("utf-8"), final_url

        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "upstreams.json"
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            config_path.write_text(json.dumps({"upstreams": [{"name": "入口", "url": root_url}],
                                               "directs": []}), encoding="utf-8")
            argv = ["collect.py", "--config", str(config_path), "--out", str(out_dir),
                    "--min-sites", "2", "--max-configs", "3"]
            collect.SITE_INFO.clear()
            with mock.patch.object(collect.sys, "argv", argv), \
                    mock.patch.object(collect, "fetch_with_mirrors", side_effect=fake_fetch), \
                    mock.patch.object(collect, "check_site", return_value=(True, "ok", ["title"])):
                collect.main()
            adult = json.loads((out_dir / "tvbox-adult.json").read_text(encoding="utf-8"))
            yellow = json.loads((out_dir / "tvbox-yellow.json").read_text(encoding="utf-8"))
            video = json.loads((out_dir / "tvbox-video.json").read_text(encoding="utf-8"))
            self.assertEqual([site["key"] for site in adult["sites"]], ["adult-site"])
            self.assertEqual([site["key"] for site in yellow["sites"]], ["yellow-site"])
            self.assertEqual(video["sites"], [])
            self.assertIn("跳过 1 个候选", (out_dir / "report.md").read_text(encoding="utf-8"))

    def test_atomic_json_write_is_valid(self):
        with tempfile.TemporaryDirectory() as td:
            path = str(Path(td) / "config.json")
            collect.write_json_atomic(path, {"name": "影视仓", "sites": []})
            self.assertEqual(json.loads(Path(path).read_text(encoding="utf-8"))["sites"], [])
            self.assertFalse(Path(path + ".tmp").exists())


if __name__ == "__main__":
    unittest.main()
