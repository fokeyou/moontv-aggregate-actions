import concurrent.futures as cf
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import io
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import live_freshness as freshness  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
FILE_URL = "https://raw.githubusercontent.com/owner/repo/main/live/list.m3u"
HTTP_URL = "https://example.test/live.m3u"


def commit_body(date="2026-12-01T00:00:00Z", author="2026-12-04T00:00:00Z"):
    return json.dumps([{"commit": {"committer": {"date": date}, "author": {"date": author}}}]).encode("utf-8")


def response(body=b"", headers=None, final_url=HTTP_URL, status=200):
    result = mock.MagicMock()
    result.__enter__.return_value = result
    result.status = status
    result.headers = headers if headers is not None else {}
    result.geturl.return_value = final_url
    result.read.return_value = body
    return result


class CutoffAndIdentityTests(unittest.TestCase):
    def test_month_cutoff_clamps_month_ends_and_rolls_back_year(self):
        for current, expected in ((datetime(2024, 3, 31, 1, 2, 3, 4, UTC), datetime(2024, 2, 29, 1, 2, 3, 4, UTC)),
                                  (datetime(2025, 3, 31, tzinfo=UTC), datetime(2025, 2, 28, tzinfo=UTC)),
                                  (datetime(2026, 1, 31, tzinfo=UTC), datetime(2025, 12, 31, tzinfo=UTC)),
                                  (NOW, datetime(2026, 11, 4, 12, 0, tzinfo=UTC))):
            with self.subTest(current=current):
                self.assertEqual(freshness.month_cutoff(current), expected)

    def test_cutoff_uses_utc_and_returns_aware_datetime(self):
        offset = timezone(timedelta(hours=8))
        current = datetime(2026, 3, 31, 1, 30, tzinfo=offset)
        self.assertEqual(freshness.month_cutoff(current), datetime(2026, 2, 28, 17, 30, tzinfo=UTC))
        self.assertEqual(freshness.month_cutoff(NOW.replace(tzinfo=None)), freshness.month_cutoff(NOW))
        self.assertIs(freshness.month_cutoff().tzinfo, UTC)

    def test_common_github_file_links_have_exact_file_identity(self):
        expected = {"owner": "owner", "repo": "repo", "ref": "main", "path": "live/list.m3u"}
        urls = [FILE_URL, "https://github.com/owner/repo/blob/main/live/list.m3u?raw=true#foo",
                "https://github.com/owner/repo/raw/main/live/list.m3u",
                "https://github.com/owner/repo/raw/refs/heads/main/live/list.m3u",
                "https://raw.githubusercontent.com/owner/repo/refs/heads/main/live/list.m3u",
                "https://cdn.jsdelivr.net/gh/owner/repo@main/live/list.m3u",
                "https://fastly.jsdelivr.net/gh/owner/repo@main/live/list.m3u",
                "https://gcore.jsdelivr.net/gh/owner/repo@main/live/list.m3u"]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(freshness.github_file_identity(url), expected)

    def test_refs_paths_and_unversioned_jsdelivr_are_not_guessed(self):
        self.assertEqual(freshness.github_file_identity("https://cdn.jsdelivr.net/gh/a/b/live/list.m3u"),
                         {"owner": "a", "repo": "b", "ref": "HEAD", "path": "live/list.m3u"})
        self.assertEqual(freshness.github_file_identity("https://raw.githubusercontent.com/a/b/release%2Fv1/%E7%94%B5%E8%A7%86/list.m3u"),
                         {"owner": "a", "repo": "b", "ref": "release/v1", "path": "电视/list.m3u"})
        self.assertEqual(freshness.github_file_identity("https://github.com/a/b/raw/refs/tags/v1/list.m3u")["ref"], "v1")

    def test_invalid_or_non_github_urls_do_not_claim_github_identity(self):
        for url in (HTTP_URL, "https://github.com/a/b", "https://github.com/a/b/commits/main/file",
                    "https://raw.githubusercontent.com/a/b/main", "https://cdn.jsdelivr.net/npm/package/file",
                    "https://cdn.jsdelivr.net/gh/a/b@/file", "https://github.com.evil.test/a/b/blob/main/file",
                    "https://cdn.jsdelivr.net.evil.test/gh/a/b@main/file", "file:///a/b/main/list.m3u",
                    "https://raw.githubusercontent.com/a%2Fb/c/main/file", "https://[invalid"):
            with self.subTest(url=url):
                self.assertIsNone(freshness.github_file_identity(url))


class NetworkFreshnessTests(unittest.TestCase):
    def setUp(self):
        freshness.clear_cache()
        self.api_patch = mock.patch.object(freshness._API_OPENER, "open", side_effect=AssertionError("Unexpected GitHub request"))
        self.http_patch = mock.patch.object(freshness.urllib.request, "urlopen", side_effect=AssertionError("Unexpected HTTP request"))
        self.api = self.api_patch.start()
        self.http = self.http_patch.start()
        self.addCleanup(self.api_patch.stop)
        self.addCleanup(self.http_patch.stop)
        self.addCleanup(freshness.clear_cache)

    def api_response(self, body=None, headers=None, status=200):
        result = response(commit_body() if body is None else body, headers=headers, status=status)
        self.api.side_effect = None
        self.api.return_value = result
        return result

    def test_github_requests_official_path_ref_and_only_file_committer_time(self):
        result = self.api_response(commit_body("2026-10-01T00:00:00Z", "2026-12-04T00:00:00Z"))
        url = "https://cdn.jsdelivr.net/gh/owner/repo@release%2Fone/live/%E7%94%B5%E8%A7%86.m3u"
        decision = freshness.assess_source_freshness(url, now=NOW, headers={"Last-Modified": format_datetime(NOW)})
        self.assertFalse(decision["ok"])
        self.assertEqual(decision["reason"], "stale")
        self.assertEqual(decision["updated_at"], "2026-10-01T00:00:00Z")
        self.assertEqual(decision["evidence"], "github-file-commit")
        request = self.api.call_args.args[0]
        parsed = urllib.parse.urlsplit(request.full_url)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "api.github.com")
        self.assertEqual(parsed.path, "/repos/owner/repo/commits")
        self.assertEqual(urllib.parse.parse_qs(parsed.query),
                         {"path": ["live/电视.m3u"], "sha": ["release/one"], "per_page": ["1"]})
        self.assertEqual(self.api.call_args.kwargs["timeout"], 8)
        result.read.assert_called_once_with(200_000)
        self.http.assert_not_called()

    def test_github_committer_date_is_not_replaced_by_author_or_cdn_date(self):
        self.api_response(commit_body("2026-12-01T00:00:00Z", "2020-01-01T00:00:00Z"))
        decision = freshness.assess_source_freshness(FILE_URL, now=NOW,
            final_url="https://other-cdn.test/list.m3u", headers={"Last-Modified": "Fri, 01 Jan 2010 00:00:00 GMT"})
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["updated_at"], "2026-12-01T00:00:00Z")
        self.http.assert_not_called()

    def test_last_modified_boundary_unknown_and_future_dates(self):
        cutoff = freshness.month_cutoff(NOW)
        for updated, expected, reason in ((cutoff, True, "fresh"),
                                           (cutoff - timedelta(seconds=1), False, "stale"),
                                           (NOW + timedelta(minutes=5), True, "fresh"),
                                           (NOW + timedelta(minutes=5, seconds=1), False, "future-update-time")):
            with self.subTest(updated=updated):
                result = freshness.assess_source_freshness(HTTP_URL, headers={"last-modified": format_datetime(updated)}, now=NOW)
                self.assertEqual(result["ok"], expected)
                self.assertEqual(result["reason"], reason)
                self.assertEqual(result["evidence"], "http-last-modified")
        self.api.assert_not_called()
        self.http.assert_not_called()

    def test_no_date_expiry_or_fetch_time_substitutes_for_last_modified(self):
        for headers in ({}, {"Date": format_datetime(NOW)}, {"Expires": format_datetime(NOW)},
                        {"Last-Modified": "garbage"}, {"Last-Modified": "Fri, 04 Dec 2026 12:00:00 -0000"}):
            with self.subTest(headers=headers):
                result = freshness.assess_source_freshness(HTTP_URL, headers=headers, now=NOW)
                self.assertFalse(result["ok"])
                self.assertIsNone(result["updated_at"])
        self.http.assert_not_called()

    def test_http_metadata_head_is_cached_but_expiry_is_recomputed(self):
        source = response(headers={"Last-Modified": format_datetime(NOW - timedelta(days=1))})
        self.http.side_effect = None
        self.http.return_value = source
        self.assertTrue(freshness.assess_source_freshness(HTTP_URL, now=NOW)["ok"])
        self.assertFalse(freshness.assess_source_freshness(HTTP_URL, now=NOW + timedelta(days=40))["ok"])
        self.http.assert_called_once()
        request = self.http.call_args.args[0]
        self.assertEqual(request.get_method(), "HEAD")
        self.assertIs(self.http.call_args.kwargs["context"], freshness.SSL_CTX)
        self.assertIsNone(request.get_header("Authorization"))
        source.read.assert_not_called()
        self.assertTrue(freshness.SSL_CTX.check_hostname)
        self.assertEqual(freshness.SSL_CTX.verify_mode, freshness.ssl.CERT_REQUIRED)

    def test_http_head_failure_or_missing_header_rejects(self):
        self.http.side_effect = TimeoutError("unreachable")
        self.assertEqual(freshness.assess_source_freshness(HTTP_URL, now=NOW)["reason"], "http-metadata-failed")
        freshness.clear_cache()
        self.http.side_effect = None
        self.http.return_value = response(headers={"Date": format_datetime(NOW)})
        result = freshness.assess_source_freshness(HTTP_URL, now=NOW)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "unknown-update-time")

    def test_final_github_redirect_uses_commit_api_not_last_modified(self):
        self.api_response()
        self.http.side_effect = None
        self.http.return_value = response(final_url=FILE_URL, headers={"Last-Modified": format_datetime(NOW)})
        result = freshness.assess_source_freshness(HTTP_URL, now=NOW)
        self.assertTrue(result["ok"])
        self.assertEqual(result["evidence"], "github-file-commit")
        self.api.assert_called_once()

    def test_github_failures_never_fall_back_to_cdn_last_modified(self):
        for body in (b"[]", b'{}', b"not-json", b'[{}]',
                     commit_body("2026-12-01T00:00:00"), commit_body("invalid")):
            with self.subTest(body=body):
                freshness.clear_cache()
                self.api_response(body)
                result = freshness.assess_source_freshness(FILE_URL, headers={"Last-Modified": format_datetime(NOW)}, now=NOW)
                self.assertFalse(result["ok"])
                self.assertIsNone(result["updated_at"])
                self.assertEqual(result["evidence"], "github-file-commit")
        freshness.clear_cache()
        self.api.side_effect = TimeoutError("api unavailable")
        self.assertFalse(freshness.assess_source_freshness(FILE_URL, headers={"Last-Modified": format_datetime(NOW)}, now=NOW)["ok"])
        self.http.assert_not_called()

    def test_unknown_github_file_identity_cannot_use_cdn_date(self):
        result = freshness.assess_source_freshness("https://github.com/owner/repo", headers={"Last-Modified": format_datetime(NOW)}, now=NOW)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "github-identity-unknown")
        self.api.assert_not_called()

    def test_github_future_and_cutoff_boundaries(self):
        cutoff = freshness.month_cutoff(NOW)
        for stamp, ok, reason in ((cutoff, True, "fresh"), (cutoff - timedelta(seconds=1), False, "stale"),
                                  (NOW + timedelta(minutes=5), True, "fresh"),
                                  (NOW + timedelta(minutes=5, seconds=1), False, "future-update-time")):
            with self.subTest(stamp=stamp):
                freshness.clear_cache()
                self.api_response(commit_body(stamp.isoformat()))
                result = freshness.assess_source_freshness(FILE_URL, now=NOW)
                self.assertEqual(result["ok"], ok)
                self.assertEqual(result["reason"], reason)

    def test_github_rate_limit_short_circuits_other_files_until_clear(self):
        self.api.side_effect = urllib.error.HTTPError("https://api.github.com/test", 403, "rate limited",
            {"X-RateLimit-Remaining": "0"}, io.BytesIO(b'{"message":"API rate limit exceeded"}'))
        first = freshness.assess_source_freshness(FILE_URL, now=NOW)
        second = freshness.assess_source_freshness(FILE_URL.replace("list.m3u", "another.m3u"), now=NOW)
        self.assertEqual(first["reason"], "github-rate-limited")
        self.assertEqual(second["reason"], "github-rate-limited")
        self.api.assert_called_once()
        freshness.clear_cache()
        self.api_response()
        self.assertTrue(freshness.assess_source_freshness(FILE_URL, now=NOW)["ok"])

    def test_429_and_secondary_limits_are_explicit_rejections(self):
        for status, headers, body in ((429, {}, b""), (403, {"Retry-After": "10"}, b""),
                                      (403, {}, b'{"message":"secondary rate limit"}')):
            with self.subTest(status=status, headers=headers):
                freshness.clear_cache()
                self.api.side_effect = urllib.error.HTTPError("https://api.github.com/test", status, "limit", headers, io.BytesIO(body))
                self.assertEqual(freshness.assess_source_freshness(FILE_URL, now=NOW)["reason"], "github-rate-limited")

    def test_ordinary_api_denial_is_failure_without_global_limit(self):
        self.api_response(status=403)
        self.assertEqual(freshness.assess_source_freshness(FILE_URL, now=NOW)["reason"], "github-api-failed")
        self.api_response()
        self.assertTrue(freshness.assess_source_freshness(FILE_URL.replace("list.m3u", "another.m3u"), now=NOW)["ok"])

    def test_concurrent_aliases_share_one_github_future(self):
        started, release = threading.Event(), threading.Event()

        def blocking_open(*args, **kwargs):
            started.set()
            if not release.wait(2):
                raise TimeoutError("test synchronization")
            return response(commit_body())

        self.api.side_effect = blocking_open
        urls = [FILE_URL, "https://cdn.jsdelivr.net/gh/owner/repo@main/live/list.m3u"] * 8
        with cf.ThreadPoolExecutor(max_workers=8) as executor:
            pending = [executor.submit(freshness.assess_source_freshness, url, now=NOW) for url in urls]
            self.assertTrue(started.wait(2))
            release.set()
            results = [future.result(timeout=2) for future in pending]
        self.assertTrue(all(item["ok"] for item in results))
        self.api.assert_called_once()

    def test_tokens_only_go_to_official_api_and_never_to_source(self):
        self.api_response()
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "secret-primary", "GH_TOKEN": "secret-secondary"}):
            self.assertTrue(freshness.assess_source_freshness(FILE_URL, now=NOW)["ok"])
            self.http.side_effect = None
            self.http.return_value = response(headers={"Last-Modified": format_datetime(NOW)})
            self.assertTrue(freshness.assess_source_freshness(HTTP_URL, now=NOW)["ok"])
        request = self.api.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-primary")
        self.assertEqual(urllib.parse.urlsplit(request.full_url).hostname, "api.github.com")
        self.assertIsNone(self.http.call_args.args[0].get_header("Authorization"))
        freshness.clear_cache()
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "", "GH_TOKEN": "secret-secondary"}):
            freshness.assess_source_freshness(FILE_URL, now=NOW)
        self.assertEqual(self.api.call_args.args[0].get_header("Authorization"), "Bearer secret-secondary")

    def test_unsupported_sources_reject_even_with_recent_header(self):
        for url in ("file:///local/live.m3u", "ftp://example.test/live.m3u", "", "https://[invalid"):
            with self.subTest(url=url):
                self.assertFalse(freshness.assess_source_freshness(url, headers={"Last-Modified": format_datetime(NOW)}, now=NOW)["ok"])
        self.http.assert_not_called()


class RedirectTokenTests(unittest.TestCase):
    def test_api_redirect_cannot_send_token_outside_api_or_over_http(self):
        request = urllib.request.Request("https://api.github.com/repos/a/b/commits", headers={"Authorization": "Bearer secret"})
        handler = freshness._GitHubRedirectHandler()
        for target in ("https://example.test/receive", "http://api.github.com/receive",
                       "https://api.github.com.evil.test/receive"):
            with self.subTest(target=target):
                with self.assertRaises(urllib.error.HTTPError):
                    handler.redirect_request(request, None, 302, "redirect", {}, target)
        redirect = handler.redirect_request(request, None, 301, "redirect", {}, "https://api.github.com/repos/new/b/commits")
        self.assertEqual(redirect.get_header("Authorization"), "Bearer secret")


if __name__ == "__main__":
    unittest.main()
