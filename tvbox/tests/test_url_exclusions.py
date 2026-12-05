import contextlib
import io
import json
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import collect  # noqa: E402


class ResourceURLTests(unittest.TestCase):
    def test_fragment_is_not_resource_identity_but_query_and_encoded_hash_are(self):
        base = "https://example.test/api?key=one"
        self.assertEqual(collect.canonical_resource_url(base + "#backup"), base)
        self.assertNotEqual(collect.canonical_resource_url(base),
                            collect.canonical_resource_url("https://example.test/api?key=two"))
        encoded = "https://example.test/a%23b.json?key=%23value"
        self.assertEqual(collect.canonical_resource_url(encoded + "#backup"), encoded)
        self.assertEqual(collect.canonical_resource_url("https://example.test/api/#backup"),
                         collect.canonical_resource_url("https://example.test/api/"))

    def test_site_and_playlist_and_config_fingerprints_ignore_fragments(self):
        url = "https://example.test/resource?key=one"
        for kind in ("config", "live"):
            with self.subTest(kind=kind):
                self.assertEqual(collect.url_fingerprint(url, kind),
                                 collect.url_fingerprint(url + "#backup", kind))
                self.assertNotEqual(collect.url_fingerprint(url, kind),
                                    collect.url_fingerprint(url + "&other=1", kind))
        site = {"api": url, "type": 1}
        self.assertEqual(collect.site_fingerprint(site),
                         collect.site_fingerprint({**site, "api": url + "#backup"}))
        self.assertTrue(collect.site_has_blocked_fingerprint(
            {**site, "type": 3, "api": url + "#backup"},
            {collect.site_fingerprint(site)}))

    def test_type3_fragment_aliases_keep_separate_ext_rule_identities(self):
        site = {"api": "https://example.test/engine.js", "type": 3,
                "ext": {"url": "https://example.test/one.json?mode=one"}}
        alias = {**site, "api": site["api"] + "#backup",
                 "ext": {"url": site["ext"]["url"] + "#another"}}
        other = {**site, "ext": {"url": "https://example.test/two.json"}}
        self.assertEqual(collect.site_fingerprint(site), collect.site_fingerprint(alias))
        self.assertEqual(collect.site_identity(site["api"], site),
                         collect.site_identity(alias["api"], alias))
        blocked = {collect.site_fingerprint(site)}
        self.assertTrue(collect.site_has_blocked_fingerprint(alias, blocked))
        self.assertFalse(collect.site_has_blocked_fingerprint(other, blocked))
        self.assertNotEqual(collect.site_identity(site["api"], site),
                            collect.site_identity(other["api"], other))

    def test_api_fragment_evidence_blocks_all_aliases_in_either_order(self):
        url = "https://example.test/api"
        ordinary = {"name": "普通电影", "type": 1, "api": url + "#backup"}
        marked = {**ordinary, "api": url + "#adult"}
        for records in ((ordinary, marked, ordinary), (marked, ordinary)):
            with self.subTest(records=records):
                sites, blocked, hashes = {}, set(), set()
                for site in records:
                    collect.add_site_record(sites, blocked, site, adult_fingerprints=hashes)
                self.assertEqual(sites, {})
                self.assertIn(url, blocked)
                self.assertIn(collect.site_fingerprint(ordinary), hashes)

    def test_live_fragment_evidence_blocks_all_aliases_in_either_order(self):
        url = "https://example.test/list.m3u"
        ordinary = {"name": "普通电视", "url": url + "#backup"}
        marked = {**ordinary, "url": url + "#adult"}
        for records in ((ordinary, marked, ordinary), (marked, ordinary)):
            with self.subTest(records=records):
                lives, blocked, hashes = {}, set(), set()
                for live in records:
                    collect.add_live_record(lives, blocked, live, adult_fingerprints=hashes)
                self.assertEqual(lives, {})
                self.assertIn(url, blocked)
                self.assertIn(collect.url_fingerprint(url, "live"), hashes)

    def test_ordinary_resources_are_probed_without_fragments_and_keep_queries(self):
        sites, lives = {}, {}
        api = "https://example.test/api?key=one"
        playlist = "https://example.test/list.m3u?key=one"
        collect.add_site_record(sites, set(), {"name": "电影", "api": api + "#backup"})
        collect.add_live_record(lives, set(), {"name": "电视", "url": playlist + "#backup"})
        self.assertEqual(set(sites), {api})
        self.assertEqual(sites[api]["api"], api)
        self.assertEqual(set(lives), {playlist})
        self.assertEqual(lives[playlist]["url"], playlist)

    def test_child_fragment_marker_rejects_ordinary_alias_before_fetch(self):
        url = "https://example.test/child.json?key=one"
        items = [{"name": "电影仓", "url": url + "#backup"},
                 {"name": "另一个仓", "url": url + "#adult"},
                 {"name": "普通其他仓", "url": url + "&other=1#backup"}]
        for ordered in (items, list(reversed(items))):
            excluded, blocked = Counter(), set()
            result = collect.extract_multi(json.dumps({"urls": ordered}).encode("utf-8"),
                                           excluded=excluded, blocked_urls=blocked)
            self.assertEqual(result, [("普通其他仓", url + "&other=1")])
            self.assertEqual(blocked, {url})
            self.assertEqual(excluded["adult"], 2)

    def test_final_guard_blocks_fragment_aliases_in_raw_and_exported_records(self):
        site = {"name": "普通电影", "api": "https://example.test/api", "type": 1}
        live = {"name": "电视", "url": "https://example.test/list.m3u"}
        denied = {"sites": {collect.site_fingerprint(site)},
                  "lives": {collect.url_fingerprint(live["url"], "live")}, "configs": set()}
        alias_site = {**site, "api": site["api"] + "#backup", "type": 3}
        alias_live = {**live, "url": live["url"] + "#backup"}
        for bucket in ("video", "live", "audio", "all"):
            for sites, lives, data in (([alias_site], [], {}), ([], [alias_live], {}),
                                       ([], [], {"sites": [alias_site]}),
                                       ([], [], {"lives": [alias_live]})):
                with self.subTest(bucket=bucket, sites=sites, lives=lives, data=data):
                    with self.assertRaisesRegex(SystemExit, "blocked fingerprint"):
                        collect.validate_adult_isolation(bucket, sites, lives, data, denied)


class ConfigAliasTests(unittest.TestCase):
    def run_fixture(self, roots, configs):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            inputs = out / "upstreams.json"
            inputs.write_text(json.dumps({"directs": roots}), encoding="utf-8")
            args = ["collect.py", "--config", str(inputs), "--out", str(out),
                    "--workers", "1", "--min-sites", "1"]

            def fake_fetch(url, *args, **kwargs):
                body, final_url = configs[url]
                return json.dumps(body).encode("utf-8"), final_url

            def fake_live(url, *_args, **_kwargs):
                channel = {"name": "CCTV-1综合频道", "url": "https://streams.example.test/cctv1.m3u8",
                           "group": "央视"}
                collect.LIVE_PLAYLISTS[url] = {
                    "channels": [channel],
                    "freshness": {"updated_at": collect.LIVE_SCAN_NOW.isoformat(),
                                  "evidence": "http-last-modified"},
                    "final_url": url, "parsed_addresses": 1,
                }
                return True, [channel["name"]]

            with mock.patch.object(sys, "argv", args), \
                    mock.patch.object(collect, "fetch_with_mirrors", side_effect=fake_fetch) as fetch, \
                    mock.patch.object(collect, "inspect_site_rules"), \
                    mock.patch.object(collect, "probe_http_site", return_value=(True, "ok")) as probe, \
                    mock.patch.object(collect, "check_live", side_effect=fake_live) as live, \
                    mock.patch.object(collect.urllib.request, "urlopen", side_effect=AssertionError("Unexpected network")), \
                    contextlib.redirect_stdout(io.StringIO()):
                collect.main()
            catalogs = {kind: json.loads((out / f"tvbox-{kind}.json").read_text(encoding="utf-8"))
                        for kind in ("video", "live", "audio", "all")}
            return (catalogs, collect.load_adult_denylist(temp),
                    [call.args[0] for call in fetch.call_args_list],
                    [call.args[0]["api"] for call in probe.call_args_list],
                    [call.args[0] for call in live.call_args_list])

    def safe_config(self):
        return {"sites": [{"name": "正常电影源", "api": "https://safe.test/api", "type": 1}]}

    def assert_only_safe_site(self, catalogs):
        self.assertEqual([item["api"] for item in catalogs["all"]["sites"]], ["https://safe.test/api"])
        for data in catalogs.values():
            self.assertTrue(all(item["api"] == "https://safe.test/api" for item in data["sites"]))
            self.assertFalse(data.get("lives"))

    def test_root_fragment_marker_prevents_fetching_same_resource(self):
        root, safe = "https://example.test/root.json", "https://example.test/safe.json"
        aliases = [{"name": "电影仓", "url": root + "#backup"},
                   {"name": "另一个入口", "url": root + "#adult"}]
        for ordered in (aliases, list(reversed(aliases))):
            with self.subTest(ordered=ordered):
                result = self.run_fixture(ordered + [{"name": "正常仓", "url": safe}],
                                          {safe: (self.safe_config(), safe)})
                catalogs, denied, fetched, probed, lives = result
                self.assert_only_safe_site(catalogs)
                self.assertEqual(fetched, [safe])
                self.assertEqual(probed, ["https://safe.test/api"])
                self.assertIn(collect.url_fingerprint(root), denied["configs"])

    def test_late_child_fragment_marker_rejects_already_fetched_root_alias(self):
        leaf, index, safe = ("https://example.test/leaf.json", "https://example.test/index.json",
                             "https://example.test/safe.json")
        hidden_api, hidden_live = "https://example.test/hidden-api", "https://example.test/hidden.m3u"
        roots = [{"name": "电影仓", "url": leaf + "#backup"},
                 {"name": "目录仓", "url": index}, {"name": "正常仓", "url": safe}]
        configs = {leaf: ({"sites": [{"name": "普通电影", "api": hidden_api}],
                           "lives": [{"name": "普通电视", "url": hidden_live}]}, leaf),
                   index: ({"urls": [{"name": "另一个入口", "url": leaf + "#adult"}]}, index),
                   safe: (self.safe_config(), safe)}
        catalogs, denied, fetched, probed, lives = self.run_fixture(roots, configs)
        self.assert_only_safe_site(catalogs)
        self.assertEqual(set(fetched), {leaf, index, safe})
        self.assertEqual(probed, ["https://safe.test/api"])
        self.assertEqual(lives, [])
        self.assertIn(collect.site_fingerprint({"api": hidden_api}), denied["sites"])
        self.assertIn(collect.url_fingerprint(hidden_live, "live"), denied["lives"])

    def test_skipped_fetched_redirect_alias_blocks_target_and_visible_descendants(self):
        blocker, alias, target, descendant, safe = [f"https://example.test/{name}.json"
                                                   for name in ("blocker", "alias", "target", "child", "safe")]
        hidden_api = "https://example.test/hidden-api"
        target_body = {"urls": [{"name": "子仓", "url": "./child.json#backup"}]}
        roots = [{"name": "目录仓", "url": blocker}, {"name": "入口仓", "url": alias},
                 {"name": "目标仓", "url": target + "#backup"}, {"name": "正常仓", "url": safe}]
        configs = {blocker: ({"urls": [{"name": "成人仓", "url": alias}]}, blocker),
                   alias: (target_body, target + "#redirect"), target: (target_body, target),
                   descendant: ({"sites": [{"name": "普通电影", "api": hidden_api}]}, descendant),
                   safe: (self.safe_config(), safe)}
        catalogs, denied, fetched, probed, lives = self.run_fixture(roots, configs)
        self.assert_only_safe_site(catalogs)
        self.assertEqual(set(fetched), {blocker, alias, target, descendant, safe})
        self.assertEqual(probed, ["https://safe.test/api"])
        for url in (alias, target, descendant):
            self.assertIn(collect.url_fingerprint(url), denied["configs"])
        self.assertIn(collect.site_fingerprint({"api": hidden_api}), denied["sites"])

    def test_adult_redirect_fragment_taints_unmarked_target_alias(self):
        alias, target, safe = [f"https://example.test/{name}.json" for name in ("alias", "target", "safe")]
        hidden_api = "https://example.test/hidden-api"
        body = {"sites": [{"name": "普通电影", "api": hidden_api}]}
        roots = [{"name": "入口仓", "url": alias}, {"name": "目标仓", "url": target + "#backup"},
                 {"name": "正常仓", "url": safe}]
        configs = {alias: (body, target + "#adult"), target: (body, target), safe: (self.safe_config(), safe)}
        catalogs, denied, fetched, probed, lives = self.run_fixture(roots, configs)
        self.assert_only_safe_site(catalogs)
        self.assertEqual(probed, ["https://safe.test/api"])
        for url in (alias, target):
            self.assertIn(collect.url_fingerprint(url), denied["configs"])


class PositiveRuleEvidenceTests(unittest.TestCase):
    def test_rule_url_extraction_shares_fragment_identity_and_preserves_queries(self):
        rule = "https://example.test/rule.json?mode=one"
        engine = "https://example.test/engine.js"
        site = {"api": engine + "#backup", "type": "03",
                "ext": {"rules": [rule + "#first", rule + "#second", rule + "&mode=two"]}}
        self.assertEqual(collect.site_rule_urls(site), [rule, rule + "&mode=two", engine])
        self.assertEqual(collect.site_rule_urls({**site, "type": 1}), [rule, rule + "&mode=two"])

    def test_metadata_label_does_not_create_cross_driver_rule_ban(self):
        rule = "https://example.test/rule.json"
        site = {"name": "成人仓", "api": "csp_One", "type": 3, "ext": rule,
                "jar": "https://example.test/engine.jar"}
        hashes = set()
        collect.add_site_record({}, set(), site, adult_fingerprints=hashes)
        self.assertNotIn(collect.url_fingerprint(rule, "rule"), hashes)
        self.assertFalse(collect.site_has_blocked_fingerprint(
            {**site, "name": "普通规则", "api": "csp_Two"}, hashes))
        with mock.patch.object(collect, "rule_is_adult") as inspect:
            collect.inspect_site_rules(site)
        inspect.assert_not_called()
        self.assertNotIn("__adult_rule_urls", site)

    def test_actual_positive_rule_url_persists_across_driver_and_jar_changes(self):
        root, rule = "https://example.test/root.json", "https://example.test/rule.json"
        safe = {"name": "正常电影源", "api": "https://safe.test/api", "type": 1}
        first = {"name": "普通规则一", "api": "csp_One", "type": 3,
                 "ext": rule + "#first", "jar": "https://example.test/one.jar"}
        second = {**first, "name": "普通规则二", "api": "csp_Two",
                  "ext": rule + "#second", "jar": "https://example.test/two.jar"}
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            config = out / "upstreams.json"
            config.write_text(json.dumps({"directs": [{"name": "普通入口", "url": root}]}), encoding="utf-8")
            args = ["collect.py", "--config", str(config), "--out", str(out), "--workers", "1", "--min-sites", "1"]
            for run, source in enumerate((first, second)):
                with self.subTest(run=run):
                    body = json.dumps({"sites": [safe, source]}).encode("utf-8")
                    with mock.patch.object(sys, "argv", args), \
                            mock.patch.object(collect, "fetch_with_mirrors", return_value=(body, root)), \
                            mock.patch.object(collect, "rule_is_adult", return_value=run == 0) as inspect, \
                            mock.patch.object(collect, "probe_http_site", return_value=(True, "ok")) as probe, \
                            mock.patch.object(collect, "check_jar", return_value=True) as jar, \
                            mock.patch.object(collect.urllib.request, "urlopen", side_effect=AssertionError("Unexpected network")), \
                            contextlib.redirect_stdout(io.StringIO()):
                        collect.main()
                    jar.assert_not_called()
                    if run == 0:
                        inspect.assert_called_once_with(rule, 8)
                    else:
                        inspect.assert_not_called()
                    self.assertEqual([call.args[0]["api"] for call in probe.call_args_list], [safe["api"]])
                    denied = collect.load_adult_denylist(temp)
                    self.assertIn(collect.url_fingerprint(rule, "rule"), denied["sites"])
                    exported = json.loads((out / "tvbox-all.json").read_text(encoding="utf-8"))
                    self.assertEqual([item["api"] for item in exported["sites"]], [safe["api"]])
                    for bucket in ("video", "live", "audio", "all"):
                        with self.assertRaisesRegex(SystemExit, "blocked fingerprint"):
                            collect.validate_adult_isolation(bucket, [], [], {"sites": [second]}, denied)

    def test_resource_redirect_rejects_before_body_and_marks_site_rule(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.geturl.return_value = "https://example.test/engine.js#adult"
        response.read.return_value = b"var rule = {};"
        site = {"api": "https://example.test/engine.js", "type": 3}
        with mock.patch.object(collect.urllib.request, "urlopen", return_value=response):
            self.assertEqual(collect.probe_http_site(site), (False, "adult-content"))
        response.read.assert_not_called()
        self.assertTrue(site["__content_adult"])
        self.assertEqual(site["__adult_rule_urls"], [site["api"]])

    def test_jar_redirect_rejects_before_body(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.geturl.return_value = "https://example.test/adult/engine.jar"
        response.read.return_value = b"PKjar"
        with mock.patch.object(collect.urllib.request, "urlopen", return_value=response):
            self.assertFalse(collect.check_jar("https://example.test/engine.jar"))
        response.read.assert_not_called()

    def test_neutral_redirects_keep_resource_and_jar_probes_working(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.geturl.return_value = "https://cdn.example.test/engine.bin"
        with mock.patch.object(collect.urllib.request, "urlopen", return_value=response):
            response.read.return_value = b"var rule = {};"
            self.assertEqual(collect.check_resource("https://example.test/engine.js"), (True, "ok-resource"))
            response.read.return_value = b"PKjar"
            self.assertTrue(collect.check_jar("https://example.test/engine.jar"))


if __name__ == "__main__":
    unittest.main()
