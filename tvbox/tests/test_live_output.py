"""Output compatibility checks for the merged Chinese IPTV pipeline."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collect
from live_channels import merge_channels, parse_playlist, render_m3u


class LiveOutputCompatibilityTests(unittest.TestCase):
    playlist_url = 'http://playlist.example.test:8080/lists/current.m3u?token=a'
    stream_url = 'http://media.example.test:8000/live/cctv1.m3u8?key=b'

    def response(self, text):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.geturl.return_value = self.playlist_url
        response.headers = {'Last-Modified': format_datetime(datetime.now(timezone.utc), usegmt=True)}
        response.read.return_value = text.encode()
        return response

    def run_source(self, text, inherited=None, checker=None, provider=None):
        source = {'name': '中国直播', 'url': self.playlist_url}
        source.update(inherited or {})
        payload = {'sites': [provider]} if provider is not None else {'lives': [source]}
        response = self.response(text)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / 'upstreams.json'
            config.write_text(json.dumps({'directs': [{'name': '普通入口', 'url': 'https://root.example.test/config.json'}]}), encoding='utf-8')
            args = ['collect.py', '--config', str(config), '--out', folder, '--workers', '1', '--min-sites', '0']
            check_context = mock.patch.object(collect, 'check_live', side_effect=checker) if checker else contextlib.nullcontext()
            with mock.patch.object(sys, 'argv', args), \
                    mock.patch.object(collect, 'fetch_with_mirrors', return_value=(json.dumps(payload).encode(), 'https://root.example.test/config.json')), \
                    mock.patch.object(collect.urllib.request, 'urlopen', return_value=response) as request, \
                    check_context, contextlib.redirect_stdout(io.StringIO()):
                collect.main()
            manifest = json.loads((root / collect.LIVE_JSON_FILENAME).read_text(encoding='utf-8'))
            m3u = (root / collect.LIVE_M3U_FILENAME).read_text(encoding='utf-8')
            self.last_txt = (root / collect.LIVE_TXT_FILENAME).read_text(encoding='utf-8')
            state = json.loads((root / 'state.json').read_text(encoding='utf-8'))
            return manifest, m3u, state, request

    def test_http_playlist_and_inherited_playback_headers_survive_publication(self):
        body = '#EXTM3U\n#EXTINF:-1 tvg-id="CCTV1",CCTV1\n' + self.stream_url + '\n'
        manifest, m3u, _, request = self.run_source(body, {
            'ua': 'FixturePlayer/1.0', 'headers': {'Referer': 'https://player.example.test/'}})
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[0].full_url, self.playlist_url)
        self.assertEqual(manifest['source_count'], 1)
        self.assertEqual(manifest['sources'][0]['url'], self.playlist_url)
        self.assertEqual(manifest['sources'][0]['final_url'], self.playlist_url)
        channel = manifest['channels'][0]
        self.assertEqual(channel['urls'], [self.stream_url])
        headers = {key.casefold(): value for key, value in channel['url_metadata'][self.stream_url]['headers'].items()}
        self.assertEqual(headers['user-agent'], 'FixturePlayer/1.0')
        self.assertEqual(headers['referer'], 'https://player.example.test/')
        replay = merge_channels(parse_playlist(m3u))
        replay_headers = {key.casefold(): value for key, value in replay[0]['url_metadata'][self.stream_url]['headers'].items()}
        self.assertEqual(replay_headers, headers)
        self.assertTrue(self.last_txt.startswith('📺央视频道,#genre#\n'))
        self.assertIn('CCTV-1,' + self.stream_url + '|', self.last_txt)
        txt_replay = merge_channels(parse_playlist(self.last_txt, collect.LIVE_TXT_URL))
        self.assertEqual(txt_replay[0]['urls'], [self.stream_url])
        txt_headers = {key.casefold(): value for key, value in txt_replay[0]['url_metadata'][self.stream_url]['headers'].items()}
        self.assertEqual(txt_headers, headers)

    def test_probe_uses_actual_time_after_long_scan(self):
        now = datetime.now(timezone.utc)
        response = self.response('CCTV1,' + self.stream_url + '\n')
        with mock.patch.object(collect, 'LIVE_SCAN_NOW', now - timedelta(hours=2)), \
                mock.patch.object(collect, 'LIVE_PLAYLISTS', {}), \
                mock.patch.object(collect, 'LIVE_DIAGNOSTICS', {}), \
                mock.patch.object(collect, 'LIVE_ADULT', set()), \
                mock.patch.object(collect.urllib.request, 'urlopen', return_value=response):
            self.assertEqual(collect.check_live(self.playlist_url), (True, ['CCTV1']))
            recorded = datetime.fromisoformat(collect.LIVE_PLAYLISTS[self.playlist_url]['checked_at'])
            self.assertGreaterEqual(recorded, now)

    def test_source_expiring_during_scan_is_removed_before_publication(self):
        now = datetime.now(timezone.utc)
        proof_time = now - timedelta(seconds=2)
        updated = collect.live_freshness.month_cutoff(now) - timedelta(seconds=1)
        self.assertGreaterEqual(updated, collect.live_freshness.month_cutoff(proof_time))
        def checked_before_expiry(url, timeout):
            collect.LIVE_PLAYLISTS[url] = {
                'channels': [{'name': 'CCTV1', 'url': self.stream_url}],
                'freshness': {'ok': True, 'reason': 'fresh', 'updated_at': updated.isoformat(), 'evidence': 'http-last-modified'},
                'final_url': url, 'parsed_addresses': 1, 'checked_at': proof_time.isoformat()}
            collect.LIVE_DIAGNOSTICS[url] = 'accepted'
            return True, ['CCTV1']
        manifest, m3u, _, _ = self.run_source('', checker=checked_before_expiry)
        self.assertEqual(manifest['channels'], [])
        self.assertEqual(manifest['source_count'], 0)
        self.assertEqual(manifest['rejections'], {'stale-at-publication': 1})
        self.assertEqual(parse_playlist(m3u), [])

    def test_ambiguous_only_source_is_not_counted_as_contributor(self):
        body = '#EXTM3U\n#EXTINF:-1,CCTV1\n' + self.stream_url + '\n#EXTINF:-1,CCTV3\n' + self.stream_url + '\n'
        manifest, m3u, state, _ = self.run_source(body)
        self.assertEqual(manifest['channels'], [])
        self.assertEqual(manifest['source_count'], 0)
        self.assertEqual(manifest['rejections'], {'no-unambiguous-chinese-tv-routes': 1})
        self.assertEqual(manifest['merge_diagnostics']['ambiguous_urls'], 1)
        self.assertEqual(manifest['merge_diagnostics']['ambiguous_routes'], 2)
        self.assertEqual(manifest['unique_address_count'], 0)
        self.assertEqual(state['live_upstreams'], 0)
        self.assertEqual(parse_playlist(m3u), [])

    def test_regional_station_identities_round_trip_without_route_loss(self):
        entries = [
            {'name': '新闻综合', 'tvg_name': city + '新闻综合', 'tvg_id': city + 'News',
             'group': province, 'country': 'CN', 'language': 'zh',
             'url': 'http://media.example.test:8000/' + str(index) + '.m3u8?token=x'}
            for index, (province, city) in enumerate([
                ('福建', '厦门'), ('福建', '福州'), ('广东', '广州'), ('广东', '深圳'),
                ('浙江', '杭州'), ('浙江', '宁波'), ('江苏', '南京'), ('江苏', '苏州')])
        ]
        channels = merge_channels(entries)
        self.assertEqual(len(channels), len(entries))
        actual = merge_channels(parse_playlist(render_m3u(channels)))
        expected_routes = {(item['id'], url) for item in channels for url in item['urls']}
        actual_routes = {(item['id'], url) for item in actual for url in item['urls']}
        self.assertEqual(actual_routes, expected_routes)

    def test_http_provider_api_and_ext_preserve_requests_and_playback_headers(self):
        body = '#EXTM3U\n#EXTINF:-1 tvg-id="CCTV1",CCTV1\n' + self.stream_url + '\n'
        for provider in (
                {'name': '中国直播', 'type': 0, 'api': self.playlist_url},
                {'name': '中国直播', 'type': 3, 'api': 'csp_Live', 'ext': {'url': self.playlist_url}}):
            with self.subTest(provider=provider['api']):
                provider.update({'ua': 'FixtureProvider/1.0', 'headers': {'Referer': 'https://player.example.test/'}})
                manifest, m3u, _, request = self.run_source(body, provider=provider)
                self.assertEqual(request.call_count, 1)
                self.assertEqual(request.call_args.args[0].full_url, self.playlist_url)
                self.assertEqual(manifest['source_count'], 1)
                self.assertEqual(manifest['sources'][0]['url'], self.playlist_url)
                channel = manifest['channels'][0]
                self.assertEqual(channel['urls'], [self.stream_url])
                headers = {key.casefold(): value for key, value in channel['url_metadata'][self.stream_url]['headers'].items()}
                self.assertEqual(headers, {'user-agent': 'FixtureProvider/1.0', 'referer': 'https://player.example.test/'})
                replay = merge_channels(parse_playlist(m3u))[0]
                self.assertEqual(replay['url_metadata'], channel['url_metadata'])

    def test_live_provider_relative_requests_keep_protocol_and_literal_query(self):
        base = 'http://root.example.test:8080/config/main.json'
        ext = {'url': './live.m3u?token=a$def;md5;data', 'code': '../rule.py'}
        api = '../api.m3u?token=x%23y'
        expected = [
            'http://root.example.test:8080/config/live.m3u?token=a$def;md5;data',
            'http://root.example.test:8080/api.m3u?token=x%23y']
        self.assertEqual(collect.live_playlist_urls({'ext': ext, 'api': api}, base), expected)
        sites = {}
        collect.add_site_record(sites, set(), {'name': '中国直播', 'type': 3, 'api': 'csp_Live', 'ext': ext}, source_url=base)
        self.assertEqual(next(iter(sites.values()))['__live_urls'], expected[:1])

    def test_annotation_only_source_keeps_its_final_contribution(self):
        body = '#EXTM3U\n#EXTINF:-1 tvg-id="CCTV1",CCTV1\n' + self.stream_url + '$LR•1•IPV4『线路1』\n'
        manifest, _, state, _ = self.run_source(body)
        self.assertEqual(manifest['source_count'], 1)
        self.assertEqual(manifest['channels'][0]['urls'], [self.stream_url])
        self.assertEqual(manifest['sources'][0]['addresses'], 1)
        self.assertEqual(manifest['sources'][0]['eligible_addresses'], 1)
        self.assertEqual(manifest['rejections'], {})
        self.assertEqual(state['live_upstreams'], 1)


if __name__ == '__main__':
    unittest.main()
