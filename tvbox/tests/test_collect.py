import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from collections import Counter
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import collect  # noqa: E402


def set_fresh_live_headers(response):
    now = datetime.now(timezone.utc)
    collect.LIVE_SCAN_NOW = now
    response.headers = {"Last-Modified": format_datetime(now - timedelta(days=1))}
    return response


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

    def test_adult_and_yellow_markers_share_one_sensitive_category(self):
        for value in ("adult", "porn", "Pornhub", "R18", "18+", "18禁", "NSFW", "🔞多仓",
                      "成人", "情色", "色情", "伦理片", "黄色资源", "福利影视",
                      "https://example.test/%E6%88%90%E4%BA%BA.json", "https://example.test/%E9%BB%84%E8%89%B2.json"):
            with self.subTest(value=value):
                self.assertTrue(collect.is_adult_text(value))

    def test_all_sensitive_markers_are_classified_as_adult(self):
        for value in ("成人福利视频", "黄色资源", "R18影视", "18+专区", "NSFW影视",
                      "情色仓", "色情资源", "伦理片"):
            with self.subTest(value=value):
                self.assertEqual(collect.classify({"name": value, "api": "https://example.test/api"}), "adult")

    def test_sensitive_markers_in_ext_and_jar_are_classified_as_adult(self):
        for field, value in (("ext", "https://example.test/nsfw.json"),
                             ("jar", "https://example.test/r18.jar"),
                             ("ext", "https://example.test/18%2B.json")):
            with self.subTest(field=field, value=value):
                self.assertEqual(collect.classify({"name": "影视接口", "api": "https://example.test/api",
                                                   field: value}), "adult")

    def test_sensitive_nested_categories_and_brand_names(self):
        for metadata in ({"categories": ["国产伦理"]}, {"__jar": "https://example.test/adult.jar"},
                         {"ext": {"rule": {"分类": "日本无码$1"}}},
                         {"ext": {"分类": "国产伦理$1#动作$2"}}, {"pic": "https://example.test/nsfw.jpg"},
                         {"name": "好色™Tv"}, {"name": "七色谷"}, {"name": "女优色库[py]"},
                         {"key": "18AVx"}, {"api": "csp_Eighteen"}, {"key": "csp_大炮色"}):
            with self.subTest(metadata=metadata):
                self.assertEqual(collect.classify({"name": "普通站", "api": "csp_XPath", **metadata}), "adult")

    def test_verified_adult_brands_and_ordinary_av_names(self):
        for name in ("AvTime", "CableAV", "Netflav", "XOJav", "JavDb", "123av", "SupJav", "RedTube", "KISSAV", "NOWAV", "AV解说"):
            with self.subTest(name=name):
                self.assertEqual(collect.classify({"name": name, "api": "csp_" + name}), "adult")
        for name in ("4KAV", "4k-av", "Avengers", "Cable新闻"):
            with self.subTest(name=name):
                self.assertEqual(collect.classify({"name": name, "api": "https://example.test/api"}), "video")

    def test_name_cleanup_cannot_hide_adult_evidence_until_publication(self):
        for name in ("✨Aries|好色™ Tv.py✨", "Av Time.tv", "000NSFW影视", "R 18精选"):
            with self.subTest(name=name):
                self.assertEqual(collect.classify({"name": name, "api": "csp_XPath"}), "adult")
                self.assertEqual(collect.classify({"name": "影视站", "__raw_name": name}), "adult")

    def test_marker_case_encoding_and_normal_key_suffixes(self):
        for marker in ("r18影视", "ｒ１８", "１８＋", "nSfW", "csp_adult", "nsfw影视",
                       "https://example.test/18%252B.json", "ext$18+"):
            with self.subTest(marker=marker):
                self.assertTrue(collect.is_adult_text(marker))
        for marker in ("高中课堂xxx", "豆瓣xxx", "厂长xxx", "LC18", "CH18+新闻", "versionR180"):
            with self.subTest(marker=marker):
                self.assertFalse(collect.is_adult_text(marker))
        self.assertEqual(collect.classify({"name": "普通影视", "ext": "A" * 90 + "NSFW" + "B" * 90}), "video")
        self.assertEqual(collect.classify({"name": "普通影视", "ext": "A" * 90 + "radio" + "B" * 90}), "video")

    def test_api_response_categories_and_sample_rows_mark_adult(self):
        fixtures = [
            {"class": [{"type_name": "伦理片"}], "list": [{"vod_name": "普通标题"}]},
            {"class": [{"type_name": "国产伦理"}], "list": [{"vod_name": "普通标题"}]},
            {"class": [{"type_name": "女優"}], "list": [{"vod_name": "普通标题"}]},
            {"class": [{"type_name": "电影"}], "list": [{"vod_name": "普通标题", "type_name": "日本无码"}]},
            {"list": [{"vod_name": "NSFW精选"}]},
        ]
        for payload in fixtures:
            with self.subTest(payload=payload):
                collect.SITE_ADULT.clear()
                response = mock.MagicMock()
                response.__enter__.return_value = response
                response.status = 200
                response.read.return_value = json.dumps(payload).encode("utf-8")
                site = {"name": "影视", "api": "https://example.test/api"}
                with mock.patch.object(collect.urllib.request, "urlopen", return_value=response):
                    self.assertEqual(collect.probe_http_site(site), (False, "adult-content"))
                self.assertTrue(site["__content_adult"])
                self.assertEqual(collect.classify(site), "adult")
        self.assertFalse(collect.response_is_adult({"class": [{"type_name": "电影"}]}, [{"vod_name": "普通电影"}]))

    def test_adult_class_without_list_is_rejected(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = json.dumps({"class": [{"type_name": "伦理片"}]}).encode("utf-8")
        site = {"name": "普通影视", "api": "https://example.test/api"}
        with mock.patch.object(collect.urllib.request, "urlopen", return_value=response):
            self.assertEqual(collect.probe_http_site(site), (False, "adult-content"))
        self.assertTrue(site["__content_adult"])

    def test_remote_rules_are_read_as_text_and_cached(self):
        for raw in (b'{"class":[{"type_name":"R18"}]}',
                    'var rule = {分类: "国产伦理$1#动作$2"}'.encode("utf-8"),
                    '{"分类":"国产伦理$1"}'.encode("utf-8"),
                    '# NSFW\nraise RuntimeError("must never execute")'.encode("utf-8")):
            with self.subTest(raw=raw):
                collect.RULE_ADULT.clear()
                response = mock.MagicMock()
                response.__enter__.return_value = response
                response.status = 200
                response.read.return_value = raw
                site = {"name": "普通影视", "api": "csp_XPath", "ext": "https://example.test/rule.json"}
                with mock.patch.object(collect.urllib.request, "urlopen", return_value=response) as open_url:
                    collect.inspect_site_rules(site)
                    self.assertTrue(collect.rule_is_adult(site["ext"]))
                    self.assertEqual(open_url.call_count, 1)
                    self.assertIs(open_url.call_args.kwargs["context"], collect.SSL_CTX)
                    response.read.assert_called_once_with(400_000)
                self.assertEqual(collect.classify(site), "adult")
        self.assertFalse(collect.rule_content_is_adult(b'{"categories":["movie","drama"]}'))

    def test_type3_engine_and_ext_are_both_inspected(self):
        site = {"name": "普通影视", "type": 3, "api": "https://example.test/engine.js",
                "ext": {"rule": "https://example.test/rules.py"}}
        with mock.patch.object(collect, "rule_is_adult", side_effect=[False, True]) as inspect:
            collect.inspect_site_rules(site)
        self.assertEqual([call.args[0] for call in inspect.call_args_list],
                         ["https://example.test/rules.py", "https://example.test/engine.js"])
        self.assertEqual(collect.classify(site), "adult")

    def test_normal_video_live_and_audio_categories(self):
        self.assertEqual(collect.classify({"name": "常规影视", "api": "https://example.test/api"}), "video")
        self.assertEqual(collect.classify({"name": "电视直播", "api": "https://example.test/live"}), "live")
        self.assertEqual(collect.classify({"name": "世界听书", "api": "https://example.test/audio"}), "audio")

    def test_live_channel_names_can_mark_sensitive_categories(self):
        live = {"name": "普通直播", "url": "https://example.test/live.m3u"}
        self.assertEqual(collect.classify_live_channels(live, ["成人直播"]), "adult")
        self.assertEqual(collect.classify_live_channels(live, ["黄色频道"]), "adult")
        adult_source = {**live, "__source": "🔞成人仓"}
        self.assertEqual(collect.classify_live_channels(adult_source, ["黄色频道"]), "adult")
        self.assertEqual(collect.classify_live_channels(live, ["CCTV-1"]), "live")

    def test_check_live_rejects_adult_body_and_redirect_url(self):
        source_url = "https://example.test/live.m3u"
        collect.LIVE_ADULT.clear()
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.geturl.return_value = source_url
        response.read.return_value = b"#EXTM3U\n#EXTINF:-1,NSFW\nhttps://example.test/nsfw.m3u\n"
        set_fresh_live_headers(response)
        with mock.patch.object(collect.urllib.request, "urlopen", return_value=response):
            self.assertEqual(collect.check_live(source_url), (False, []))
        self.assertIn(source_url, collect.LIVE_ADULT)

        redirect_url = "https://adult.example/redirect.m3u"
        response.geturl.return_value = redirect_url
        response.read.return_value = ("#EXTM3U\n" + "".join(
            f"#EXTINF:-1,CCTV-{i}\nhttps://example.test/{i}.m3u\n" for i in range(30)
        )).encode()
        with mock.patch.object(collect.urllib.request, "urlopen", return_value=response):
            self.assertEqual(collect.check_live(source_url), (False, []))
        # The candidate URL is the key main uses to suppress this source;
        # final redirect evidence must not allow the original URL to return.
        self.assertIn(source_url, collect.LIVE_ADULT)

    def test_known_mixed_api_domains_are_adult_markers(self):
        for value in ("https://ckzy.me/api.php/provide/vod",
                      "https://155api.com/api.php/provide/vod",
                      "https://api.ddapi.cc/api.php/provide/vod"):
            with self.subTest(value=value):
                self.assertTrue(collect.is_adult_text(value))
                self.assertEqual(collect.classify({"name": "普通接口", "api": value}), "adult")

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

    def test_adult_live_entries_are_removed_and_blocked(self):
        lives, blocked = {}, set()
        url = "https://example.test/live.m3u"
        collect.add_live_record(lives, blocked, {"name": "普通直播", "url": url})
        collect.add_live_record(lives, blocked, {"name": "黄色频道", "url": url})
        self.assertNotIn(url, lives)
        self.assertIn(url, blocked)
        collect.add_live_record(lives, blocked, {"name": "普通直播", "url": url})
        self.assertNotIn(url, lives)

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

    def test_multirepo_filters_adult_and_cloud_children_before_fetch(self):
        raw = json.dumps({"urls": [
            {"name": "影视仓", "url": "https://example.test/video.json"},
            {"name": "🔞成人资源仓", "url": "https://example.test/adult.json"},
            {"name": "黄色福利仓", "url": "https://example.test/yellow.json"},
            {"name": "网盘搜索", "url": "https://example.test/pan.json"},
        ]}, ensure_ascii=False).encode("utf-8")
        excluded = Counter()
        blocked_urls = set()
        self.assertEqual(collect.extract_multi(raw), [
            ("影视仓", "https://example.test/video.json"),
        ])
        self.assertEqual(collect.extract_multi(raw, excluded=excluded, blocked_urls=blocked_urls), [
            ("影视仓", "https://example.test/video.json"),
        ])
        self.assertEqual(excluded.get("adult"), 2)
        self.assertEqual(excluded.get("cloud"), 1)
        self.assertIn("https://example.test/adult.json", blocked_urls)
        self.assertIn("https://example.test/yellow.json", blocked_urls)


class OutputTests(unittest.TestCase):
    def test_adult_duplicate_blocks_and_removes_regular_copy(self):
        sites, blocked = {}, set()
        api = "https://example.test/api.php"
        collect.add_site_record(sites, blocked, {"name": "Ordinary", "api": api})
        collect.add_site_record(sites, blocked, {"name": "影视站", "api": api}, source_context="成人资源仓")
        self.assertNotIn(api, sites)
        self.assertIn(api, blocked)
        # A later ordinary alias cannot resurrect an identity once blocked.
        collect.add_site_record(sites, blocked, {"name": "Ordinary again", "api": api})
        self.assertNotIn(api, sites)

    def test_string_and_numeric_types_share_blocked_adult_identity(self):
        for api in ("csp_XPath", "https://example.test/engine.js"):
            sites, blocked = {}, set()
            collect.add_site_record(sites, blocked,
                                    {"name": "XPath", "type": 3, "api": api,
                                     "ext": "https://example.test/rule.json"},
                                    jar="https://example.test/engine.jar", source_context="普通仓")
            collect.add_site_record(sites, blocked,
                                    {"name": "XPath", "type": "3", "api": api,
                                     "ext": "https://example.test/rule.json"},
                                    jar="https://example.test/engine.jar", source_context="成人资源仓")
            identity = next(iter(blocked))
            self.assertEqual(len(sites), 0)
            self.assertIn(identity, blocked)
            collect.add_site_record(sites, blocked,
                                    {"name": "XPath", "type": 3, "api": api,
                                     "ext": "https://example.test/rule.json"},
                                    jar="https://example.test/engine.jar", source_context="普通仓")
            self.assertEqual(sites, {})

    def test_yellow_parent_context_blocks_neutral_site(self):
        sites, blocked = {}, set()
        api = "https://example.test/yellow.php"
        collect.add_site_record(sites, blocked, {"name": "影视站", "api": api}, source_context="黄色资源仓")
        self.assertNotIn(api, sites)
        self.assertIn(api, blocked)

    def test_parent_live_label_does_not_reclassify_child_sites(self):
        site = {"name": "普通影视站", "api": "https://example.test/api", "__source": "直播合集"}
        self.assertEqual(collect.classify(site), "video")

    def test_adult_emoji_parent_context_survives_name_cleaning(self):
        sites, blocked = {}, set()
        api = "https://example.test/adult-api"
        collect.add_site_record(sites, blocked, {"name": "普通站", "api": api},
                                source_context="🔞", source_url="https://example.test/adult.json")
        self.assertNotIn(api, sites)
        self.assertIn(api, blocked)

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

    def test_adult_name_is_blocked_before_duplicate_name_renaming(self):
        sites, blocked = {}, set()
        collect.add_site_record(sites, blocked, {"name": "Film", "api": "csp_XPath", "ext": "one.json"})
        collect.add_site_record(sites, blocked, {"name": "🔞Film", "api": "csp_XPath", "ext": "two.json"})
        self.assertEqual(len(sites), 1)
        self.assertTrue(blocked)

    def test_site_dedup_ignores_adult_inputs_and_counts_only_ordinary_duplicates(self):
        titles = [f"title-{i}" for i in range(20)]
        alive = {
            "https://example.test/video": {"name": "普通影视", "api": "https://example.test/video"},
            "https://example.test/video-copy": {"name": "普通影视", "api": "https://example.test/video-copy"},
            "https://example.test/yellow": {"name": "黄色影视", "api": "https://example.test/yellow"},
        }
        site_info = {api: titles for api in alive}
        deduplicated, duplicate_names, duplicate_content = collect.deduplicate_site_candidates(alive, site_info)
        self.assertNotIn("https://example.test/yellow", deduplicated)
        self.assertEqual(set(deduplicated), {"https://example.test/video"})
        self.assertEqual(duplicate_names + duplicate_content, 1)

    def test_live_dedup_ignores_adult_inputs_and_counts_ordinary_duplicates(self):
        candidates = [
            {"url": "https://example.test/live", "__category": "live", "_n": ["CCTV-1", "CCTV-2"]},
            {"url": "https://example.test/adult", "__category": "adult", "_n": ["CCTV-1", "CCTV-2"]},
            {"url": "https://example.test/live-copy", "__category": "live", "_n": ["CCTV-1", "CCTV-2"]},
        ]
        kept, duplicates = collect.deduplicate_live_candidates(candidates)
        self.assertEqual({item["__category"] for item in kept}, {"live"})
        self.assertEqual(duplicates, 1)

    def test_nested_multi_repo_filters_adult_child_before_fetch_and_publishes_three_catalogs(self):
        root_url = "https://example.test/root.json"
        mid_url = "https://example.test/mid.json"
        adult_leaf = "https://example.test/adult-leaf.json"
        normal_leaf = "https://example.test/normal-leaf.json"
        configs = {
            root_url: ({"name": "Root", "urls": [{"name": "仓入口", "url": mid_url}]}, root_url),
            mid_url: ({"name": "中间仓", "urls": [
                {"name": "🔞成人资源仓", "url": adult_leaf},
                {"name": "普通影视仓", "url": normal_leaf},
            ]}, mid_url),
            adult_leaf: ({"sites": [{"key": "adult", "name": "Adult", "api": "https://adult.example/api"}]}, adult_leaf),
            normal_leaf: ({"spider": "https://example.test/engine.jar", "sites": [
                {"key": "normal", "name": "普通影视", "api": "https://normal.example/api"},
            ]}, normal_leaf),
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
            argv = ["collect.py", "--config", str(config_path), "--out", str(out_dir), "--min-sites", "1"]
            collect.SITE_INFO.clear()
            with mock.patch.object(collect.sys, "argv", argv), \
                    mock.patch.object(collect, "fetch_with_mirrors", side_effect=fake_fetch) as fetch, \
                    mock.patch.object(collect, "check_site", return_value=(True, "ok", ["title"])), \
                    mock.patch.object(collect, "check_jar", return_value=True):
                collect.main()
            fetched = [call.args[0] for call in fetch.call_args_list]
            self.assertNotIn(adult_leaf, fetched)
            video = json.loads((out_dir / "tvbox-video.json").read_text(encoding="utf-8"))
            fallback = json.loads((out_dir / "tvbox-all.json").read_text(encoding="utf-8"))
            self.assertEqual({site["key"] for site in video["sites"]}, {"normal"})
            self.assertEqual({site["key"] for site in fallback["sites"]}, {"normal"})
            self.assertFalse((out_dir / "tvbox-adult.json").exists())
            self.assertFalse((out_dir / "tvbox-yellow.json").exists())
            for name in ("tvbox-video.json", "tvbox-live.json", "tvbox-audio.json",
                         "tvbox-all.json", "tvbox-multi-repo.json"):
                self.assertTrue((out_dir / name).exists(), name)
            repo = json.loads((out_dir / "tvbox-multi-repo.json").read_text(encoding="utf-8"))
            self.assertEqual(len(repo["urls"]), 3)

    def test_conflicting_entry_labels_disable_config_before_fetch(self):
        root_url = "https://example.test/root.json"
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "upstreams.json"
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            config_path.write_text(json.dumps({"upstreams": [
                {"name": "普通入口", "url": root_url},
                {"name": "🔞成人入口", "url": root_url},
            ], "directs": []}, ensure_ascii=False), encoding="utf-8")
            argv = ["collect.py", "--config", str(config_path), "--out", str(out_dir), "--min-sites", "1"]
            with mock.patch.object(collect.sys, "argv", argv), \
                    mock.patch.object(collect, "fetch_with_mirrors") as fetch:
                with self.assertRaises(SystemExit):
                    collect.main()
            fetch.assert_not_called()

    def test_late_adult_config_name_disables_descendants(self):
        root_url = "https://example.test/root.json"
        child_url = "https://example.test/child.json"
        grandchild_url = "https://example.test/grandchild.json"
        configs = {
            root_url: ({"urls": [{"name": "中性别名", "url": child_url}]}, root_url),
            child_url: ({"name": "黄色资源仓", "urls": [{"name": "普通后代", "url": grandchild_url}]}, child_url),
            grandchild_url: ({"sites": [{"name": "普通站", "api": "https://example.test/api"}]}, grandchild_url),
        }
        def fake_fetch(url, *args, **kwargs):
            config, final_url = configs[url]
            return json.dumps(config, ensure_ascii=False).encode("utf-8"), final_url
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "upstreams.json"
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            config_path.write_text(json.dumps({"upstreams": [{"name": "入口", "url": root_url}]}, ensure_ascii=False), encoding="utf-8")
            argv = ["collect.py", "--config", str(config_path), "--out", str(out_dir), "--min-sites", "1"]
            with mock.patch.object(collect.sys, "argv", argv), \
                    mock.patch.object(collect, "fetch_with_mirrors", side_effect=fake_fetch) as fetch:
                with self.assertRaises(SystemExit):
                    collect.main()
            fetched = [call.args[0] for call in fetch.call_args_list]
            self.assertIn(child_url, fetched)
            self.assertNotIn(grandchild_url, fetched)

    def test_late_adult_alias_taints_expanded_config_and_descendants(self):
        root_url = "https://example.test/root.json"
        expanded_url = "https://example.test/expanded.json"
        parent_url = "https://example.test/parent.json"
        descendant_url = "https://example.test/descendant.json"
        configs = {
            root_url: ({"urls": [{"name": "普通别名", "url": expanded_url},
                                {"name": "普通父仓", "url": parent_url}]}, root_url),
            expanded_url: ({"urls": [{"name": "普通后代", "url": descendant_url}]}, expanded_url),
            parent_url: ({"urls": [{"name": "🔞成人别名", "url": expanded_url}]}, parent_url),
            descendant_url: ({"sites": [{"name": "普通站", "api": "https://example.test/api"}]}, descendant_url),
        }
        def fake_fetch(url, *args, **kwargs):
            config, final_url = configs[url]
            return json.dumps(config, ensure_ascii=False).encode("utf-8"), final_url
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "upstreams.json"
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            config_path.write_text(json.dumps({"upstreams": [{"name": "入口", "url": root_url}]}, ensure_ascii=False), encoding="utf-8")
            argv = ["collect.py", "--config", str(config_path), "--out", str(out_dir), "--min-sites", "1"]
            with mock.patch.object(collect.sys, "argv", argv), \
                    mock.patch.object(collect, "fetch_with_mirrors", side_effect=fake_fetch) as fetch:
                with self.assertRaises(SystemExit):
                    collect.main()
            fetched = [call.args[0] for call in fetch.call_args_list]
            self.assertIn(expanded_url, fetched)
            self.assertIn(parent_url, fetched)
            self.assertNotIn(descendant_url, fetched)

    def test_adult_final_redirect_url_is_rejected_before_parsing_children(self):
        root_url = "https://example.test/root.json"
        redirect_source = "https://example.test/redirect.json"
        adult_final_url = "https://adult.example/final.json"
        descendant_url = "https://example.test/redirect-child.json"
        configs = {
            root_url: ({"urls": [{"name": "普通配置", "url": redirect_source}]}, root_url),
            redirect_source: ({"urls": [{"name": "普通后代", "url": descendant_url}]}, adult_final_url),
        }
        def fake_fetch(url, *args, **kwargs):
            config, final_url = configs[url]
            return json.dumps(config, ensure_ascii=False).encode("utf-8"), final_url
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "upstreams.json"
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            config_path.write_text(json.dumps({"upstreams": [{"name": "入口", "url": root_url}]}, ensure_ascii=False), encoding="utf-8")
            argv = ["collect.py", "--config", str(config_path), "--out", str(out_dir), "--min-sites", "1"]
            with mock.patch.object(collect.sys, "argv", argv), \
                    mock.patch.object(collect, "fetch_with_mirrors", side_effect=fake_fetch) as fetch:
                with self.assertRaises(SystemExit):
                    collect.main()
            fetched = [call.args[0] for call in fetch.call_args_list]
            self.assertNotIn(descendant_url, fetched)

    def test_end_to_end_adult_sites_and_mixed_live_are_not_published(self):
        root_url = "https://example.test/root.json"
        config = {"spider": "https://example.test/engine.jar", "sites": [
            {"key": "ordinary", "name": "普通影视", "type": 3, "api": "csp_XPath", "ext": "./regular.json"},
            {"key": "metadata", "name": "普通影视", "type": 3, "api": "csp_XPath", "ext": {"分类": "R18"}},
            {"key": "rule", "name": "普通影视", "type": 3, "api": "csp_XPath", "ext": "./hidden.py"},
            {"key": "label", "name": "✨Aries|好色™ Tv.py✨", "type": 3, "api": "csp_XPath", "ext": "./brand.py"},
            {"key": "mixed", "name": "普通接口", "type": 1, "api": "https://example.test/api"},
        ], "lives": [{"name": "普通直播", "url": "https://example.test/live.m3u"},
                     {"name": "混合直播", "url": "https://example.test/mixed.m3u"}]}
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = json.dumps({"class": [{"type_name": "伦理片"}],
                                                "list": [{"vod_name": "普通片名"}]}).encode("utf-8")
        def fake_check_live(url, *_args):
            if "mixed" in url:
                return True, ["NSFW"]
            channel = {"name": "CCTV-1综合频道", "url": "https://stream.example.test/cctv1.m3u8",
                       "group": "央视"}
            collect.LIVE_PLAYLISTS[url] = {
                "channels": [channel], "freshness": {"updated_at": collect.LIVE_SCAN_NOW.isoformat(),
                                                       "evidence": "http-last-modified"},
                "final_url": url, "parsed_addresses": 1,
            }
            return True, [channel["name"]]

        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            cfg = out / "upstreams.json"
            cfg.write_text(json.dumps({"upstreams": [{"name": "普通入口", "url": root_url}]}), encoding="utf-8")
            (out / "tvbox-adult.json").write_text('{"sites":[],"lives":[]}', encoding="utf-8")
            (out / "tvbox-yellow.json").write_text('{"name":"old yellow"}', encoding="utf-8")
            argv = ["collect.py", "--config", str(cfg), "--out", str(out), "--min-sites", "1"]
            with mock.patch.object(collect.sys, "argv", argv), \
                    mock.patch.object(collect, "fetch_with_mirrors", return_value=(json.dumps(config).encode(), root_url)), \
                    mock.patch.object(collect, "check_jar", return_value=True), \
                    mock.patch.object(collect.urllib.request, "urlopen", return_value=response), \
                    mock.patch.object(collect, "rule_is_adult", side_effect=lambda u, *args: u.endswith("hidden.py")), \
                    mock.patch.object(collect, "check_live", side_effect=fake_check_live):
                collect.main()
            video = json.loads((out / "tvbox-video.json").read_text(encoding="utf-8"))
            live = json.loads((out / "tvbox-live.json").read_text(encoding="utf-8"))
            fallback = json.loads((out / "tvbox-all.json").read_text(encoding="utf-8"))
            self.assertEqual({s["key"] for s in video["sites"]}, {"ordinary"})
            self.assertEqual([l["url"] for l in live.get("lives", [])], [collect.LIVE_M3U_URL])
            self.assertEqual({s["key"] for s in fallback["sites"]}, {"ordinary"})
            self.assertFalse(any(collect.is_adult_site(s) for s in fallback["sites"]))
            self.assertFalse((out / "tvbox-adult.json").exists())
            self.assertFalse((out / "tvbox-yellow.json").exists())
            repo = json.loads((out / "tvbox-multi-repo.json").read_text(encoding="utf-8"))
            self.assertEqual(len(repo["urls"]), 3)

    def test_isolation_guard_checks_raw_evidence_and_serialized_fields(self):
        for bucket in ("video", "live", "audio", "adult", "all"):
            with self.subTest(bucket=bucket):
                with self.assertRaisesRegex(SystemExit, "adult entries"):
                    collect.validate_adult_isolation(bucket, [{"__content_adult": True}], [], {})
                with self.assertRaises(SystemExit):
                    collect.validate_adult_isolation(bucket, [{"__source": "黄色仓"}], [], {})
                with self.assertRaises(SystemExit):
                    collect.validate_adult_isolation(bucket, [], [{"__category": "adult"}], {})
                with self.assertRaises(SystemExit):
                    collect.validate_adult_isolation(bucket, [], [], {"sites": [{"categories": ["国产伦理"]}]})
                with self.assertRaises(SystemExit):
                    collect.validate_adult_isolation(bucket, [], [], {"lives": [{"name": "NSFW"}]})

    def test_isolation_failure_preserves_every_existing_output(self):
        root_url = "https://example.test/root.json"
        config = {"sites": [{"key": "hidden", "name": "普通影视", "api": "https://example.test/api"}]}
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            cfg = out / "upstreams.json"
            cfg.write_text(json.dumps({"upstreams": [{"name": "入口", "url": root_url}]}), encoding="utf-8")
            filenames = ["tvbox-video.json", "tvbox-live.json", "tvbox-audio.json", "tvbox-adult.json",
                         "tvbox-yellow.json", "tvbox-all.json", "tvbox-multi-repo.json", "state.json", "report.md"]
            old_bytes = {}
            for name in filenames:
                payload = b'{"sites":[],"lives":[]}' if name == "tvbox-adult.json" else b"old output"
                (out / name).write_bytes(payload)
                old_bytes[name] = payload
            argv = ["collect.py", "--config", str(cfg), "--out", str(out), "--min-sites", "1"]
            def inject_late_adult(alive, site_info):
                alive["https://example.test/api"]["__content_adult"] = True
                return alive, 0, 0
            with mock.patch.object(collect.sys, "argv", argv), \
                    mock.patch.object(collect, "fetch_with_mirrors", return_value=(json.dumps(config).encode(), root_url)), \
                    mock.patch.object(collect, "probe_http_site", return_value=(True, "ok")), \
                    mock.patch.object(collect, "inspect_site_rules"), \
                    mock.patch.object(collect, "deduplicate_site_candidates", side_effect=inject_late_adult), \
                    mock.patch.object(collect, "classify", return_value="video"):
                with self.assertRaisesRegex(SystemExit, "Refusing to write adult entries"):
                    collect.main()
            for name in filenames:
                self.assertEqual((out / name).read_bytes(), old_bytes[name], name)

    def test_atomic_json_write_is_valid(self):
        with tempfile.TemporaryDirectory() as td:
            path = str(Path(td) / "config.json")
            collect.write_json_atomic(path, {"name": "影视仓", "sites": []})
            self.assertEqual(json.loads(Path(path).read_text(encoding="utf-8"))["sites"], [])
            self.assertFalse(Path(path + ".tmp").exists())


if __name__ == "__main__":
    unittest.main()
