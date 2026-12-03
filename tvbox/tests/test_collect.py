import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import collect  # noqa: E402


class AdultFilteringTests(unittest.TestCase):
    def test_tls_verification_is_enabled(self):
        self.assertTrue(collect.SSL_CTX.check_hostname)
        self.assertEqual(collect.SSL_CTX.verify_mode, collect.ssl.CERT_REQUIRED)

    def test_adult_markers_are_detected_in_english_chinese_and_encoded_urls(self):
        for value in ("adult", "porn", "十八禁", "🔞多仓", "https://example.test/%E6%88%90%E4%BA%BA.json"):
            with self.subTest(value=value):
                self.assertTrue(collect.is_adult_text(value))

    def test_non_adult_18_reference_is_not_automatically_excluded(self):
        self.assertFalse(collect.is_adult_text("仓库TVBOX (1).json"))
        self.assertFalse(collect.is_adult_text("https://example.test/LC18/video.json"))

    def test_classification_keeps_only_video_and_live_types(self):
        self.assertIsNone(collect.classify({"name": "成人影视", "api": "https://example.test/api"}))
        self.assertEqual(collect.classify({"name": "常规影视", "api": "https://example.test/api"}), "video")
        self.assertIsNone(collect.classify({"name": "听书小说", "api": "https://example.test/api"}))

    def test_multirepo_filters_adult_labeled_children(self):
        raw = json.dumps({"urls": [
            {"name": "影视仓", "url": "https://example.test/video.json"},
            {"name": "🔞 adult", "url": "https://example.test/adult.json"},
        ]}, ensure_ascii=False).encode("utf-8")
        self.assertEqual(
            collect.extract_multi(raw),
            [("影视仓", "https://example.test/video.json")],
        )

    def test_adult_duplicate_wins_over_previously_seen_api(self):
        sites, blocked = {}, set()
        api = "https://example.test/api.php"
        collect.add_site_record(sites, blocked, {"name": "Ordinary", "api": api})
        collect.add_site_record(sites, blocked, {"name": "adult mirror", "api": api})
        self.assertNotIn(api, sites)
        self.assertIn(api, blocked)

    def test_output_json_write_is_atomic_and_valid(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path = str(Path(td) / "config.json")
            collect.write_json_atomic(path, {"name": "影视仓", "sites": []})
            self.assertEqual(json.loads(Path(path).read_text(encoding="utf-8"))["sites"], [])
            self.assertFalse(Path(path + ".tmp").exists())


if __name__ == "__main__":
    unittest.main()
