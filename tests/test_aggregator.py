import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import aggregator


class Base58Tests(unittest.TestCase):
    def test_round_trip_leading_zeroes(self):
        for value in (b"", b"hello", b"\x00\x00hello", b"{\"api_site\":{}}"):
            with self.subTest(value=value):
                self.assertEqual(aggregator.b58decode(aggregator.b58encode(value)), value)

    def test_bad_character_rejected(self):
        with self.assertRaises(ValueError):
            aggregator.b58decode("0OIl")


class ParsingTests(unittest.TestCase):
    def test_accepts_json_and_base58(self):
        document = {"cache_time": 1, "api_site": {}}
        raw = json.dumps(document).encode()
        self.assertEqual(aggregator.parse_subscription(raw, "json"), document)
        self.assertEqual(aggregator.parse_subscription(aggregator.b58encode(raw).encode(), "base58"), document)

    def test_rejects_wrong_schema(self):
        with self.assertRaises(ValueError):
            aggregator.parse_subscription(b'{"sites":[]}', "bad")

    def test_rejects_duplicate_json_keys(self):
        with self.assertRaises(ValueError):
            aggregator.parse_subscription(b'{"api_site":{},"api_site":{}}', "duplicate")


class NormalizeTests(unittest.TestCase):
    def test_only_safe_url_equivalences_collapse(self):
        self.assertEqual(aggregator.normalized_api("HTTPS://EXAMPLE.com:443/api#frag"), "https://example.com/api")
        self.assertNotEqual(aggregator.normalized_api("https://example.com/api"), aggregator.normalized_api("http://example.com/api"))
        self.assertNotEqual(aggregator.normalized_api("https://example.com/api"), aggregator.normalized_api("https://example.com/api/"))
        self.assertNotEqual(aggregator.normalized_api("https://example.com/api?a=1&b=2"), aggregator.normalized_api("https://example.com/api?b=2&a=1"))

    def test_credentials_rejected(self):
        with self.assertRaises(ValueError):
            aggregator.normalized_api("https://user:pass@example.com/api")
        self.assertTrue(aggregator.api_has_sensitive_query("https://example.com/api?token=secret"))
        self.assertFalse(aggregator.api_has_sensitive_query("https://example.com/api?type=vod"))


class AggregateTests(unittest.TestCase):
    def test_filter_deduplicate_and_preserve_first_match(self):
        source_a = {
            "api_site": {
                "safe": {"name": "Film", "api": "https://EXAMPLE.com:443/api#one"},
                "adult": {"name": "成人内容", "api": "https://adult.example/api"},
            }
        }
        source_b = {
            "api_site": {
                "duplicate": {"name": "Second label", "api": "https://example.com/api"},
                "safe2": {"name": "News", "api": "https://example.org/vod"},
            }
        }
        inputs = {"a": json.dumps(source_a).encode(), "b": aggregator.b58encode(json.dumps(source_b).encode()).encode()}
        config = {
            "sources": [{"name": "a", "url": "https://a"}, {"name": "b", "url": "https://b"}],
            "exclude_patterns": ["成人", r"18\s*\+", r"\badult\b", r"\bporn\b", r"\bhentai\b"],
        }
        result, stats = aggregator.aggregate(config, fetcher=lambda url, timeout, max_bytes: inputs[url.rsplit("/", 1)[-1]])
        self.assertEqual(list(result["api_site"]), ["safe", "safe2"])
        self.assertEqual(stats["duplicates"], 1)
        self.assertEqual(stats["excluded_adult"], 1)
        self.assertEqual(stats["included"], 2)

    def test_adult_alias_blocks_earlier_safe_looking_duplicate(self):
        first = {"api_site": {"movie": {"name": "普通片库", "api": "https://example.test/api"}}}
        second = {"api_site": {"adult": {"name": "AV资源", "api": "https://example.test/api"}}}
        inputs = {"a": json.dumps(first).encode(), "b": json.dumps(second).encode()}
        config = {
            "sources": [{"name": "a", "url": "https://a"}, {"name": "b", "url": "https://b"}],
            "exclude_patterns": [r"\bAV", "成人"],
        }
        with self.assertRaisesRegex(RuntimeError, "Only 0 valid API entries"):
            aggregator.aggregate(config, fetcher=lambda url, timeout, max_bytes: inputs[url.rsplit("/", 1)[-1]])

    def test_nfkc_filter_catches_fullwidth_age_label(self):
        document = {"api_site": {"source": {"name": "１８＋资源", "api": "https://example.test/api"}}}
        config = {"sources": [{"name": "a", "url": "https://a"}], "exclude_patterns": [r"18\s*\+"]}
        with self.assertRaisesRegex(RuntimeError, "Only 0 valid API entries"):
            aggregator.aggregate(config, fetcher=lambda *_: json.dumps(document).encode())

    def test_refuses_all_failed_sources(self):
        config = {"sources": [{"name": "bad", "url": "https://bad"}]}
        with self.assertRaises(RuntimeError):
            aggregator.aggregate(config, fetcher=lambda *_: (_ for _ in ()).throw(OSError("offline")))


if __name__ == "__main__":
    unittest.main()
