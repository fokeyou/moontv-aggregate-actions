import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import live_channels  # noqa: E402


class PlaylistParsingTests(unittest.TestCase):
    def test_m3u_bom_crlf_quoted_metadata_and_relative_references(self):
        raw = ('\ufeff#EXTM3U\r\n'
               '#EXTINF:-1 tvg-id="cctv1.cn" tvg-name="CCTV1" '
               'tvg-logo="../logos/one.png" group-title="央视,综合" '
               'tvg-country="CN" tvg-language="Mandarin",CCTV-1综合HD\r\n'
               '../streams/one.m3u8?token=a%2Bb&quality=1#player\r\n')
        entries = live_channels.parse_playlist(raw, 'https://EXAMPLE.test/lists/live/main.m3u')
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0], {
            'name': 'CCTV-1综合HD', 'url': 'https://example.test/lists/streams/one.m3u8?token=a%2Bb&quality=1',
            'tvg_id': 'cctv1.cn', 'tvg_name': 'CCTV1', 'logo': 'https://example.test/lists/logos/one.png',
            'group': '央视,综合', 'country': 'CN', 'language': 'Mandarin',
        })

    def test_m3u_tvg_name_fallback_single_quotes_and_extgrp(self):
        raw = ("#EXTM3U\n#EXTINF:-1 tvg-name='CCTV1' tvg-country=CN,\n"
               "#EXTGRP:中央频道\n//media.test/one\n")
        self.assertEqual(live_channels.parse_playlist(raw, 'https://lists.test/live.m3u')[0], {
            'name': 'CCTV1', 'url': 'https://media.test/one', 'tvg_name': 'CCTV1',
            'group': '中央频道', 'country': 'CN',
        })

    def test_m3u_player_options_and_pipe_headers_are_preserved(self):
        raw = ('#EXTM3U\n#EXTINF:-1,CCTV1\n'
               '#EXTVLCOPT:http-user-agent=IPTV Player/1.0\n'
               '#EXTVLCOPT:http-referrer=https://origin.test/watch\n'
               '#KODIPROP:inputstream.adaptive.manifest_type=hls\n'
               'https://media.test/one|Origin=https%3A%2F%2Forigin.test&X-Test=route\n')
        entry = live_channels.parse_playlist(raw)[0]
        self.assertEqual(entry['url'], 'https://media.test/one')
        self.assertEqual(entry['headers']['User-Agent'], 'IPTV Player/1.0')
        self.assertEqual(entry['headers']['Referer'], 'https://origin.test/watch')
        self.assertEqual(entry['headers']['Origin'], 'https://origin.test')
        self.assertEqual(entry['headers']['X-Test'], 'route')
        self.assertEqual(entry['options']['kodi:inputstream.adaptive.manifest_type'], 'hls')

    def test_m3u_requires_extinf_and_does_not_fetch_playlist_links(self):
        raw = ('#EXTM3U url-tvg="https://lists.test/epg.xml"\n'
               'https://media.test/orphan\n#EXTINF:-1,CCTV1\n'
               'https://lists.test/config.json\n#EXTINF:-1,CCTV2\n'
               'https://media.test/two.m3u8\n')
        self.assertEqual([entry['name'] for entry in live_channels.parse_playlist(raw)], ['CCTV2'])

    def test_txt_genres_multiroute_separator_and_fragments(self):
        raw = ('\ufeff央视频道,#genre#\r\n'
               'CCTV1,http://media.test:8000/one?a=1#http://backup.test/one?a=1#player\r\n'
               '地方频道,#genre#\r\n'
               '深圳卫视,../live/sz.ts?token=a,b#cache\r\n')
        entries = live_channels.parse_playlist(raw, 'https://lists.test/iptv/all.txt')
        self.assertEqual([entry['url'] for entry in entries], [
            'http://media.test:8000/one?a=1', 'http://backup.test/one?a=1',
            'https://lists.test/live/sz.ts?token=a,b',
        ])
        self.assertEqual([entry['group'] for entry in entries], ['央视频道', '央视频道', '地方频道'])

    def test_txt_ignores_empty_and_invalid_rows(self):
        raw = ('# comment\n// comment\n不含逗号\n组,#genre#\n'
               ',https://media.test/no-name\nCCTV1,\n'
               'CCTV1,javascript:alert(1)\nCCTV2,http://media.test/two\n')
        self.assertEqual([entry['name'] for entry in live_channels.parse_playlist(raw)], ['CCTV2'])

    def test_json_direct_channel_array_and_multiline_routes(self):
        raw = json.dumps([
            {'name': 'CCTV1', 'tvg-id': 'cctv1.cn', 'tvg-logo': '/one.png', 'country': 'CN',
             'language': ['Mandarin', 'Cantonese'], 'urls': [
                 'https://media.test/one#cache',
                 {'name': '备用线路', 'url': '//backup.test/one', 'headers': {'User-Agent': 'player'}},
             ]},
            {'name': 'CCTV2', 'url': 'https://media.test/two#http://backup.test/two'},
        ])
        entries = live_channels.parse_playlist(raw, 'https://lists.test/main.json')
        self.assertEqual([entry['name'] for entry in entries], ['CCTV1', 'CCTV1', 'CCTV2', 'CCTV2'])
        self.assertEqual(entries[0]['logo'], 'https://lists.test/one.png')
        self.assertEqual(entries[0]['tvg_id'], 'cctv1.cn')
        self.assertEqual(entries[0]['language'], 'Mandarin/Cantonese')
        self.assertEqual(entries[1]['headers'], {'User-Agent': 'player'})

    def test_json_nested_groups_lives_channels_inherit_metadata(self):
        payload = {'data': {'lives': [{'name': '中国', 'country': 'CN', 'groups': [
            {'name': '北京', 'language': 'Chinese', 'channels': [
                {'name': '新闻综合', 'urls': {'主线路': '../bj.m3u8', '备用': 'https://backup.test/bj'}},
            ]},
        ]}]}}
        entries = live_channels.parse_playlist(payload, 'https://lists.test/iptv/main.json')
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]['group'], '中国 / 北京')
        self.assertEqual(entries[0]['country'], 'CN')
        self.assertEqual(entries[0]['language'], 'Chinese')
        self.assertEqual(entries[0]['url'], 'https://lists.test/bj.m3u8')
        self.assertEqual(live_channels.merge_channels(entries)[0]['name'], '北京新闻综合')

    def test_json_does_not_visit_config_api_or_html_as_channels(self):
        payload = {
            'spider': 'https://lists.test/engine.jar',
            'sites': [{'name': 'CCTV1', 'api': 'https://lists.test/api'}],
            'lives': [
                {'name': 'CCTV1', 'url': 'https://lists.test/config.json'},
                {'name': 'CCTV2', 'url': 'https://lists.test/channel.html'},
                {'name': 'CCTV3', 'url': 'https://lists.test/all.m3u'},
                {'name': 'CCTV4', 'url': 'https://lists.test/all.txt'},
                {'name': 'CCTV5', 'api': 'https://media.test/five'},
            ],
        }
        self.assertEqual(live_channels.parse_playlist(json.dumps(payload)), [])
        self.assertEqual(live_channels.parse_playlist('<html>CCTV1,https://media.test/one</html>'), [])
        self.assertEqual(live_channels.parse_playlist('var rule = {channels: []};'), [])

    def test_bytes_strict_utf8_and_gb18030(self):
        text = '央视频道,#genre#\nCCTV1,https://media.test/one\n'
        for encoding in ('utf-8', 'utf-8-sig', 'gb18030'):
            with self.subTest(encoding=encoding):
                body = text.encode(encoding)
                self.assertEqual(live_channels.decode_playlist(body), text)
                self.assertEqual(live_channels.parse_playlist(body)[0]['group'], '央视频道')
        self.assertEqual(live_channels.parse_playlist(text.encode('utf-16')), [])

    def test_invalid_json_and_non_text_inputs_are_empty(self):
        for raw in ('', '  ', '{broken', '[]', '{}', None, 1, b'\xff'):
            with self.subTest(raw=raw):
                self.assertEqual(live_channels.parse_playlist(raw), [])

    def test_relative_urls_require_a_valid_http_base(self):
        raw = '#EXTM3U\n#EXTINF:-1,CCTV1\n../one.m3u8\n'
        for base in ('', 'file:///lists/a.m3u', 'javascript:bad', 'https:///missing-host'):
            with self.subTest(base=base):
                self.assertEqual(live_channels.parse_playlist(raw, base), [])

    def test_supported_protocols_and_explicit_multicast_validation(self):
        valid = ['http://media.test/one', 'https://media.test:8443/one', 'rtmp://media.test/live/one',
                 'rtmps://media.test/live/one', 'rtsp://media.test/live/one', 'udp://@239.1.1.1:1234',
                 'rtp://239.1.1.2:5004', 'udp://@[ff15::1]:1234']
        for address in valid:
            with self.subTest(address=address):
                self.assertEqual(live_channels.parse_playlist([{'name': 'CCTV1', 'url': address}])[0]['url'], address)
        invalid = ['javascript:alert(1)', 'file:///live.ts', 'data:video/mp2t;base64,AAAA',
                   'ftp://media.test/one', 'http:///missing', 'http://media.test:70000/one',
                   'http://media.test:0/one', 'udp://media.test:1234', 'udp://239.1.1.1',
                   'rtp://user:pass@239.1.1.1:1234', 'http://[bad-ipv6]/one']
        for address in invalid:
            with self.subTest(address=address):
                self.assertEqual(live_channels.parse_playlist([{'name': 'CCTV1', 'url': address}]), [])

    def test_json_newline_names_urls_and_encoded_controls_cannot_inject_m3u(self):
        records = [
            {'name': 'CCTV1\n#EXTINF:-1,BBC', 'url': 'https://media.test/one'},
            {'name': 'CCTV1', 'url': 'https://media.test/one\nhttps://evil.test/stream'},
            {'name': 'CCTV1', 'url': 'https://media.test/one%0d%0a#EXTINF'},
            {'name': 'CCTV1', 'url': 'https://media.test/one%250a'},
            {'name': 'CCTV1', 'url': 'https://media.test/one\u2028#EXTINF'},
        ]
        self.assertEqual(live_channels.parse_playlist(json.dumps(records)), [])

    def test_conflicting_m3u_country_language_attributes_keep_rejection_evidence(self):
        raw = ('#EXTM3U\n#EXTINF:-1 tvg-country="US" tvg-country="CN",CCTV1\n'
               'https://media.test/one\n#EXTINF:-1 tvg-language="English" tvg-language="Chinese",CCTV2\n'
               'https://media.test/two\n')
        self.assertEqual(len(live_channels.parse_playlist(raw)), 2)
        self.assertEqual(live_channels.merge_channels(live_channels.parse_playlist(raw)), [])


class ChineseChannelPolicyTests(unittest.TestCase):
    def test_known_mainland_and_hong_kong_macau_taiwan_channels(self):
        names = ['CCTV1', 'CCTV-4国际中文', 'CCTV5+体育赛事HD', 'CCTV4K', 'CCTV8K', 'CETV-1',
                 '中国教育电视台一套', 'CCTV风云足球', '北京新闻综合', '上海新闻综合', '湖南卫视',
                 '深圳卫视', '东方卫视', '金鹰卡通', '廣東珠江', '北京文艺', '江苏城市', '鳳凰中文台',
                 '凤凰资讯', 'TVB翡翠台', '翡翠台', 'ViuTV', 'HOYTV', '港台电视31', 'RTHK32',
                 '澳視澳門', '澳门莲花', '台視', '中視新聞', '公視', '民视', '三立新闻', 'TVBS新闻', '东森新闻']
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(live_channels.is_chinese_channel({'name': name}))

    def test_explicit_chinese_country_and_language_or_known_regional_genre(self):
        entries = [
            {'name': '新闻综合', 'country': 'CN', 'language': 'Chinese'},
            {'name': '地方频道', 'country': ['HK', 'MO', 'TW'], 'language': 'Chinese'},
            {'name': '地方频道', 'country': '中国香港', 'language': '粤语'},
            {'name': '地方频道', 'country': 'Hong Kong, China', 'language': 'zh-Hant'},
            {'name': 'Local One', 'country': 'CN', 'language': 'Chinese'},
            {'name': 'Local One', 'country': 'CN', 'language': 'zh-CN'},
            {'name': 'Local One', 'country': 'CN', 'language': 'Mandarin/Cantonese'},
            {'name': 'Local One', 'country': 'HK', 'language': '粵語'},
            {'name': '新闻综合', 'group': '河北 / 保定'}, {'name': '综合', 'group': '香港频道'},
        ]
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertTrue(live_channels.is_chinese_channel(entry))

    def test_server_location_does_not_override_cctv_identity(self):
        for address in ('https://198.51.100.12/cctv1', 'https://us-server.example/cctv1',
                        'https://japan-cdn.example:8443/cctv1?region=US'):
            with self.subTest(address=address):
                channels = live_channels.merge_channels([{'name': 'CCTV1', 'url': address}])
                self.assertEqual(channels[0]['urls'], [address])

    def test_foreign_brands_regions_and_foreign_groups_are_rejected(self):
        names = ['BBC中文', 'CNN', 'NHK総合', 'KBS中文', 'FOX高清', 'FOXSPORTS2', 'CGTN', 'CGTN纪录',
                 '法国24台', '美国中文新闻', '新加坡8频道', '加拿大中文电视', '凤凰美洲台', 'NHKBS1']
        for name in names:
            with self.subTest(name=name):
                self.assertFalse(live_channels.is_chinese_channel({'name': name, 'country': 'CN', 'language': 'Chinese'}))
        for group in ('美国', 'USA', 'US Channels', 'UK', '日本频道', '新加坡', '日韩', '国外频道'):
            with self.subTest(group=group):
                self.assertFalse(live_channels.is_chinese_channel({'name': 'CCTV1', 'group': group}))

    def test_explicit_foreign_country_and_non_chinese_language_win_over_brand(self):
        for field, values in (
            ('country', ['US', 'SG', 'Japan', ['CN', 'US'], 'CN/FR']),
            ('language', ['English', 'en', 'Japanese', 'zh,en', ['Mandarin', 'French']]),
        ):
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assertFalse(live_channels.is_chinese_channel({'name': 'CCTV1', field: value}))

    def test_marked_foreign_language_and_known_english_channels_are_rejected(self):
        for name in ('CCTV1英语', 'CCTV4 English', 'CCTV-4 EN', 'CCTV9法语', '新疆维吾尔语',
                     '西藏藏语', 'TVB明珠台', 'ViuTVsix', 'RTHK34', '澳视葡文'):
            with self.subTest(name=name):
                self.assertFalse(live_channels.is_chinese_channel({'name': name, 'country': 'CN'}))

    def test_hanzi_alone_and_unknown_affiliation_are_not_sufficient(self):
        for name in ('新闻综合', '未知中文频道', '华语影视', '中文新闻', '未知卫视', 'Channel One', '8频道'):
            with self.subTest(name=name):
                self.assertFalse(live_channels.is_chinese_channel({'name': name}))
        self.assertFalse(live_channels.is_chinese_channel({'name': '新闻综合', 'group': '新闻'}))
        self.assertFalse(live_channels.is_chinese_channel({'name': '新闻综合', 'group': '高清频道'}))
        self.assertFalse(live_channels.is_chinese_channel(None))

    def test_foreign_tvg_name_is_not_hidden_by_domestic_display_name(self):
        self.assertFalse(live_channels.is_chinese_channel({'name': 'CCTV1', 'tvg_name': 'BBC News'}))
        self.assertFalse(live_channels.is_chinese_channel({'name': 'CCTV1', 'group-title': 'Japan'}))


class StationMergingTests(unittest.TestCase):
    def test_cctv_aliases_merge_routes_without_losing_queries_or_ports(self):
        entries = [
            {'name': 'CCTV1', 'url': 'https://MEDIA.test:8000/one?token=a#one'},
            {'name': 'CCTV-1', 'url': 'https://media.test:8000/one?token=a#two'},
            {'name': '🔥CCTV1综合HD📺', 'url': 'https://media.test:8000/one?token=b'},
            {'name': 'CCTV1高清', 'url': 'https://media.test:8001/one?token=a'},
            {'name': 'CCTV-1综合', 'url': 'http://backup.test/one'},
            {'name': 'BBC中文', 'url': 'https://media.test/bbc'},
            {'name': '未知中文台', 'url': 'https://media.test/unknown'},
        ]
        channels = live_channels.merge_channels(entries)
        self.assertEqual(len(channels), 1)
        self.assertEqual(channels[0]['id'], 'cctv-1')
        self.assertEqual(channels[0]['name'], 'CCTV-1')
        self.assertEqual(channels[0]['urls'], [
            'http://backup.test/one', 'https://media.test:8000/one?token=a',
            'https://media.test:8000/one?token=b', 'https://media.test:8001/one?token=a',
        ])

    def test_cctv_4k_8k_and_five_plus_are_distinct_stations(self):
        names = ['CCTV4', 'CCTV4K超高清', 'CCTV8', 'CCTV-8K UHD', 'CCTV5', 'CCTV5＋体育赛事HD',
                 'CCTV4KHD', 'CCTV8K高清']
        entries = [{'name': name, 'url': f'https://media.test/{index}'} for index, name in enumerate(names)]
        channels = live_channels.merge_channels(entries)
        by_name = {channel['name']: channel for channel in channels}
        self.assertEqual(set(by_name), {'CCTV-4', 'CCTV-4K', 'CCTV-8', 'CCTV-8K', 'CCTV-5', 'CCTV-5+'})
        self.assertEqual(len(by_name['CCTV-4K']['urls']), 2)
        self.assertEqual(len(by_name['CCTV-8K']['urls']), 2)

    def test_quality_emoji_and_traditional_script_do_not_split_local_stations(self):
        entries = [
            {'name': '📺湖南衛視HD', 'url': 'https://media.test/hn1'},
            {'name': '湖南卫视[1080P]', 'url': 'https://media.test/hn2'},
            {'name': '湖南卫视4K', 'url': 'https://media.test/hn3'},
            {'name': '湖南卫视', 'url': 'https://media.test/hn1#duplicate'},
        ]
        channels = live_channels.merge_channels(entries)
        self.assertEqual(len(channels), 1)
        self.assertEqual(channels[0]['name'], '湖南卫视')
        self.assertEqual(len(channels[0]['urls']), 3)

    def test_city_scope_prevents_generic_news_channels_from_collapsing(self):
        entries = [
            {'name': '新闻综合', 'group': '北京', 'url': 'https://media.test/bj1'},
            {'name': '北京新闻综合HD', 'url': 'https://media.test/bj2'},
            {'name': '新闻综合', 'group': '上海', 'url': 'https://media.test/sh'},
            {'name': '深圳新闻综合', 'url': 'https://media.test/sz'},
        ]
        channels = live_channels.merge_channels(entries)
        self.assertEqual({channel['name'] for channel in channels}, {'北京新闻综合', '上海新闻综合', '深圳新闻综合'})
        self.assertEqual(next(channel for channel in channels if channel['name'] == '北京新闻综合')['urls'],
                         ['https://media.test/bj1', 'https://media.test/bj2'])

    def test_nested_province_city_groups_preserve_each_city(self):
        channels = live_channels.merge_channels([
            {'name': '新闻综合', 'group': '山东 / 青岛', 'url': 'https://media.test/qd'},
            {'name': '新闻综合', 'group': '山东 / 济南', 'url': 'https://media.test/jn'},
        ])
        self.assertEqual(len(channels), 2)
        self.assertEqual({channel['name'] for channel in channels}, {'青岛新闻综合', '济南新闻综合'})

    def test_unscoped_generic_names_are_not_assumed_to_be_the_same_station(self):
        channels = live_channels.merge_channels([
            {'name': '新闻综合', 'country': 'CN', 'language': 'Chinese', 'url': 'https://media.test/unknown1'},
            {'name': '新闻综合', 'country': 'CN', 'language': 'Chinese', 'url': 'https://media.test/unknown2'},
        ])
        self.assertEqual(len(channels), 2)
        self.assertNotEqual(channels[0]['id'], channels[1]['id'])

    def test_known_display_identity_is_not_overridden_by_conflicting_tvg_name(self):
        channels = live_channels.merge_channels([
            {'name': '湖南卫视', 'tvg_name': 'CCTV1', 'url': 'https://media.test/hn'},
            {'name': 'CCTV1', 'url': 'https://media.test/cctv'},
        ])
        self.assertEqual({channel['name'] for channel in channels}, {'湖南卫视', 'CCTV-1'})

    def test_logo_selection_sorting_and_metadata_are_order_independent(self):
        entries = [
            {'name': 'CCTV1', 'url': 'https://media.test/one', 'group': '高清', 'logo': 'https://logo.test/default.png'},
            {'name': 'CCTV1HD', 'url': 'https://media.test/one', 'group': '央视',
             'logo': 'http://logo.test/cctv1.png', 'headers': {'User-Agent': 'player'}},
            {'name': 'CCTV-1', 'url': 'https://backup.test/one', 'logo': 'https://logo.test/cctv1.png'},
            {'name': 'CCTV10', 'url': 'https://media.test/ten'},
            {'name': 'CCTV2', 'url': 'https://media.test/two'},
            {'name': 'CETV1', 'url': 'https://media.test/edu'},
        ]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(merged, live_channels.merge_channels(reversed(entries)))
        self.assertEqual([channel['name'] for channel in merged], ['CCTV-1', 'CCTV-2', 'CCTV-10', 'CETV-1'])
        self.assertEqual(merged[0]['logo'], 'https://logo.test/cctv1.png')
        self.assertEqual(merged[0]['url_metadata']['https://media.test/one']['headers'], {'User-Agent': 'player'})

    def test_invalid_urls_are_not_saved_even_for_a_recognized_station(self):
        entries = [{'name': 'CCTV1', 'url': url} for url in ('javascript:bad', 'https:///no-host', '',
                   'https://media.test/config.json', 'https://media.test/one\n#EXTINF:-1,BBC')]
        self.assertEqual(live_channels.merge_channels(entries), [])


class PlaylistRenderingTests(unittest.TestCase):
    def test_station_routes_are_contiguous_with_identical_extinf_metadata(self):
        channels = live_channels.merge_channels([
            {'name': 'CCTV-2', 'url': 'https://media.test/two'},
            {'name': 'CCTV1', 'url': 'https://media.test/one?a=1', 'logo': 'https://logo.test/1.png', 'group': '央视'},
            {'name': 'CCTV-1综合HD', 'url': 'https://backup.test/one', 'group': '高清'},
        ])
        lines = live_channels.render_m3u(channels).splitlines()
        self.assertEqual(lines[0], '#EXTM3U')
        self.assertEqual(lines[1], lines[3])
        self.assertIn('tvg-id="cctv-1"', lines[1])
        self.assertIn('tvg-name="CCTV-1"', lines[1])
        self.assertIn('tvg-logo="https://logo.test/1.png"', lines[1])
        self.assertTrue(lines[1].endswith(',CCTV-1'))
        self.assertEqual(lines[2], 'https://backup.test/one')
        self.assertEqual(lines[4], 'https://media.test/one?a=1')
        self.assertTrue(lines[5].endswith(',CCTV-2'))

    def test_render_parse_merge_round_trip_preserves_all_routes_and_headers(self):
        raw = ('#EXTM3U\n#EXTINF:-1 tvg-logo="https://logo.test/one.png" group-title="央视",CCTV1HD\n'
               '#EXTVLCOPT:http-user-agent=Player/1.0\n'
               '#KODIPROP:inputstream.adaptive.manifest_type=hls\n'
               'https://media.test/one?token=a|Referer=https%3A%2F%2Forigin.test\n'
               '#EXTINF:-1,CCTV-1\nhttps://backup.test/one?token=b#fragment\n'
               '#EXTINF:-1,CCTV4K\nrtsp://media.test/fourk\n')
        merged = live_channels.merge_channels(live_channels.parse_playlist(raw))
        rendered = live_channels.render_m3u(merged)
        again = live_channels.merge_channels(live_channels.parse_playlist(rendered))
        self.assertEqual(again, merged)
        self.assertEqual(live_channels.render_m3u(again), rendered)

    def test_attribute_quotes_ampersands_and_commas_round_trip_safely(self):
        channel = {'id': 'beijing"news', 'name': '北京新闻&综合', 'group': '地方,"新闻"',
                   'logo': 'https://logo.test/one.png?a=1&b=2', 'urls': ['https://media.test/one?a=1&b=2']}
        rendered = live_channels.render_m3u([channel])
        self.assertIn('tvg-id="beijing&quot;news"', rendered)
        self.assertIn('group-title="地方,&quot;新闻&quot;"', rendered)
        parsed = live_channels.parse_playlist(rendered)[0]
        self.assertEqual(parsed['tvg_id'], channel['id'])
        self.assertEqual(parsed['name'], channel['name'])
        self.assertEqual(parsed['group'], channel['group'])
        self.assertEqual(parsed['logo'], channel['logo'])
        self.assertEqual(parsed['url'], channel['urls'][0])

    def test_render_rejects_line_injection_in_fields_and_addresses(self):
        for key in ('id', 'name', 'group', 'logo'):
            channel = {'id': 'cctv-1', 'name': 'CCTV-1', 'group': '央视', 'logo': '', 'urls': ['https://media.test/one']}
            channel[key] = 'CCTV1\n#EXTINF:-1,BBC'
            with self.subTest(key=key):
                self.assertEqual(live_channels.render_m3u([channel]), '#EXTM3U\n')
        channel = {'id': 'cctv-1', 'name': 'CCTV-1', 'urls': ['https://media.test/one\n#EXTINF:-1,BBC']}
        self.assertEqual(live_channels.render_m3u([channel]), '#EXTM3U\n')

    def test_unsafe_headers_options_and_duplicate_fragments_cannot_create_records(self):
        channel = {
            'id': 'cctv-1', 'name': 'CCTV-1',
            'urls': ['https://media.test/one#first', 'https://media.test/one#second'],
            'headers': {'X-Bad': 'bad\n#EXTINF:-1,BBC', 'User-Agent': 'safe player'},
            'options': {'http-referrer': 'bad\r\nhttps://evil.test', 'network-caching': '500'},
        }
        rendered = live_channels.render_m3u([channel])
        self.assertEqual(rendered.count('#EXTINF:'), 1)
        self.assertNotIn('BBC', rendered)
        self.assertNotIn('evil.test', rendered)
        entry = live_channels.parse_playlist(rendered)[0]
        self.assertEqual(entry['headers'], {'User-Agent': 'safe player'})
        self.assertEqual(entry['options'], {'network-caching': '500'})

    def test_txt_renderer_uses_genre_groups_and_round_trips_all_routes(self):
        channels = live_channels.merge_channels([
            {'name': '广东卫视', 'url': 'https://media.test/gdtv'},
            {'name': 'CCTV1', 'url': 'https://media.test/cctv1'},
            {'name': 'CCTV-1综合HD', 'url': 'https://backup.test/cctv1'},
            {'name': 'CETV-1', 'url': 'https://media.test/cetv1'},
            {'name': '香港卫视', 'url': 'https://media.test/hk'},
            {'name': '广东珠江', 'url': 'https://media.test/pearl'},
            {'name': '南京新闻综合', 'url': 'https://media.test/nanjing'},
        ])
        rendered = live_channels.render_demo_txt(channels)
        self.assertTrue(rendered.startswith('📺央视频道,#genre#\n'))
        self.assertLess(rendered.index('📺央视频道,#genre#'), rendered.index('📚教育频道,#genre#'))
        self.assertLess(rendered.index('📚教育频道,#genre#'), rendered.index('📡卫视频道,#genre#'))
        self.assertLess(rendered.index('📡卫视频道,#genre#'), rendered.index('🌐港澳台频道,#genre#'))
        self.assertLess(rendered.index('🌐港澳台频道,#genre#'), rendered.index('☘️广东频道,#genre#'))
        self.assertLess(rendered.index('☘️广东频道,#genre#'), rendered.index('🏙️地方频道,#genre#'))
        self.assertIn('CCTV-1,https://backup.test/cctv1\n', rendered)
        self.assertIn('CCTV-1,https://media.test/cctv1\n', rendered)
        replay = live_channels.merge_channels(live_channels.parse_playlist(rendered))
        expected = {(channel['name'], url) for channel in channels for url in channel['urls']}
        actual = {(channel['name'], url) for channel in replay for url in channel['urls']}
        self.assertEqual(actual, expected)

    def test_txt_renderer_blocks_line_injection_and_empty_output_is_empty(self):
        unsafe = {'name': 'CCTV-1\nBBC,#genre#', 'urls': ['https://media.test/one']}
        self.assertEqual(live_channels.render_demo_txt([unsafe]), '')
        self.assertEqual(live_channels.render_demo_txt([]), '')

    def test_empty_render_is_a_valid_empty_playlist(self):
        self.assertEqual(live_channels.render_m3u([]), '#EXTM3U\n')
        self.assertEqual(live_channels.parse_playlist(live_channels.render_m3u([])), [])


class MetadataBoundaryTests(unittest.TestCase):
    def test_nested_foreign_evidence_cannot_be_overridden_by_a_child(self):
        payloads = [
            {'country': 'US', 'channels': [{'name': 'CCTV1', 'country': 'CN', 'url': 'https://media.test/one'}]},
            {'language': 'English', 'channels': [{'name': 'CCTV1', 'language': 'Chinese', 'url': 'https://media.test/one'}]},
            {'group': 'USA', 'channels': [{'name': 'CCTV1', 'group': '中国', 'url': 'https://media.test/one'}]},
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                entries = live_channels.parse_playlist(payload)
                self.assertEqual(len(entries), 1)
                self.assertEqual(live_channels.merge_channels(entries), [])

    def test_unsafe_json_metadata_is_rejected_instead_of_erased(self):
        for key in ('country', 'language', 'group', 'tvg_name'):
            for value in ('CN\nUS', ['CN', 'US\r\n']):
                payload = [{'name': 'CCTV1', 'url': 'https://media.test/one', key: value}]
                with self.subTest(key=key, value=value):
                    self.assertEqual(live_channels.parse_playlist(json.dumps(payload)), [])

    def test_extgrp_and_duplicate_tvg_name_do_not_hide_foreign_metadata(self):
        raw = ('#EXTM3U\n#EXTINF:-1 group-title="USA",CCTV1\n'
               '#EXTGRP:中国\nhttps://media.test/one\n'
               '#EXTINF:-1 tvg-name="BBC" tvg-name="CCTV2",CCTV2\n'
               'https://media.test/two\n')
        self.assertEqual(live_channels.merge_channels(live_channels.parse_playlist(raw)), [])

    def test_generic_and_metadata_only_channels_survive_render_merge_round_trip(self):
        entries = [
            {'name': '新闻综合', 'country': 'CN', 'language': 'Chinese', 'url': 'https://media.test/unknown1'},
            {'name': '新闻综合', 'country': 'CN', 'language': 'Chinese', 'url': 'https://media.test/unknown2'},
            {'name': '新闻综合', 'country': 'HK', 'language': '粤语', 'group': '本地精选', 'url': 'https://media.test/local1'},
            {'name': 'Local One', 'country': 'CN', 'language': 'Mandarin', 'group': '本地精选', 'url': 'https://media.test/local2'},
        ]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(len(merged), 4)
        again = live_channels.merge_channels(live_channels.parse_playlist(live_channels.render_m3u(merged)))
        self.assertEqual(again, merged)

    def test_noncentral_display_variants_are_deterministic(self):
        entries = [{'name': '湖南卫视', 'url': 'https://media.test/one'},
                   {'name': '湖南-卫视', 'url': 'https://backup.test/one'}]
        self.assertEqual(live_channels.merge_channels(entries), live_channels.merge_channels(reversed(entries)))


class ReviewRegressionTests(unittest.TestCase):
    URL = 'https://media.test/live/one.m3u8'

    def test_shared_decoder_preserves_whole_source_and_allowed_whitespace(self):
        text = '\t#EXTM3U\r\n# 成人频道\r\nCCTV1,' + self.URL + '\n'
        for encoding in ('utf-8', 'utf-8-sig', 'gb18030'):
            with self.subTest(encoding=encoding):
                self.assertEqual(live_channels.decode_playlist(text.encode(encoding)), text)
        self.assertEqual(live_channels.decode_playlist('\ufeff' + text), text)

    def test_shared_decoder_never_replaces_undecodable_bytes(self):
        for raw in (b'\xff', b'\x81', b'\xfe\xff', 'CCTV1'.encode('utf-16')):
            with self.subTest(raw=raw):
                with self.assertRaises(UnicodeError):
                    live_channels.decode_playlist(raw)
                self.assertEqual(live_channels.parse_playlist(raw), [])

    def test_every_forbidden_c0_c1_control_rejects_entire_source(self):
        points = [code for code in range(32) if code not in (9, 10, 13)] + list(range(127, 160))
        points += [0x2028, 0x2029]
        for code in points:
            text = 'CCTV1,' + self.URL + '\n# unsafe ' + chr(code)
            for raw in (text, text.encode('utf-8'), text.encode('gb18030')):
                with self.subTest(code=code, kind=type(raw).__name__):
                    with self.assertRaises(UnicodeError):
                        live_channels.decode_playlist(raw)
                    self.assertEqual(live_channels.parse_playlist(raw), [])

    def test_unknown_stations_need_both_origin_and_language_evidence(self):
        entries = [
            {'name': 'Unknown TV', 'country': 'CN'},
            {'name': '未知中文台', 'country': 'CN'},
            {'name': 'Unknown TV', 'language': 'Chinese'},
            {'name': '未知中文台', 'language': 'zh-CN'},
            {'name': '未知中文台', 'group': '中文频道'},
            {'name': 'Unknown TV', 'group': '中国频道'},
            {'name': 'Unknown TV', 'group': '北京'},
        ]
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertFalse(live_channels.is_chinese_channel(entry))
                self.assertEqual(live_channels.merge_channels([{**entry, 'url': self.URL}]), [])

    def test_combined_origin_and_language_support_unknown_names(self):
        entries = [
            {'name': 'Local One', 'country': 'CN', 'language': 'Chinese'},
            {'name': 'Local One', 'country': 'TW', 'language': 'Mandarin'},
            {'name': 'Local One', 'group': '中国频道', 'language': 'Chinese'},
            {'name': 'Local One', 'country': 'CN', 'group': '中文频道'},
            {'name': 'Local One', 'group': '北京', 'language': 'Chinese'},
        ]
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertTrue(live_channels.is_chinese_channel(entry))
                merged = live_channels.merge_channels([{**entry, 'url': self.URL}])
                self.assertEqual(len(merged), 1)
                self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(
                    live_channels.render_m3u(merged))))

    def test_known_non_chinese_stations_override_chinese_metadata(self):
        names = ('安多卫视', '康巴衛視', '延边朝鲜语', '延边卫视', 'TVB Pearl', 'TVBPearlHD',
                 'Pearl', 'ViuTVsix', 'ViuTV6', 'TaiwanPlus', '台灣Plus', 'CCTV1蒙语')
        for name in names:
            entry = {'name': name, 'country': 'CN', 'language': 'Chinese', 'url': self.URL}
            with self.subTest(name=name):
                self.assertFalse(live_channels.is_chinese_channel(entry))
                self.assertEqual(live_channels.merge_channels([entry]), [])

    def test_all_json_naming_aliases_keep_foreign_veto_evidence(self):
        for alias in ('title', 'channel_name', 'channelName', 'tvg-name', 'tvg_name'):
            payload = {'name': 'CCTV1', alias: 'BBC News', 'url': self.URL}
            for raw in (payload, json.dumps(payload)):
                with self.subTest(alias=alias, kind=type(raw).__name__):
                    entries = live_channels.parse_playlist(raw)
                    self.assertEqual(len(entries), 1)
                    self.assertIn('BBC News', entries[0]['name_evidence'])
                    self.assertEqual(live_channels.merge_channels(entries), [])
        payload = {'name': 'CCTV1', 'tvg-name': 'CCTV1', 'tvg_name': 'BBC News', 'url': self.URL}
        self.assertEqual(live_channels.merge_channels(live_channels.parse_playlist(payload)), [])

    def test_child_routes_cannot_erase_inherited_or_own_foreign_names(self):
        payloads = [
            {'name': 'CCTV1', 'tvg_name': 'BBC News',
             'urls': [{'url': self.URL, 'tvg_name': 'CCTV1'}]},
            {'name': 'CCTV1', 'urls': [{'name': 'BBC News', 'url': self.URL, 'tvg_name': 'CCTV1'}]},
            {'name': 'BBC News', 'channels': [{'name': 'CCTV1', 'url': self.URL}]},
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                entries = live_channels.parse_playlist(json.dumps(payload))
                self.assertEqual(len(entries), 1)
                self.assertIn('BBC News', entries[0]['name_evidence'])
                self.assertEqual(live_channels.merge_channels(entries), [])

    def test_city_tvg_names_override_broad_province_for_generic_labels(self):
        entries = [
            {'name': '新闻综合', 'group': '福建', 'tvg_name': '厦门新闻综合',
             'tvg_id': 'XiamenNews', 'url': self.URL + '?city=xiamen'},
            {'name': '新闻综合', 'group': '福建', 'tvg_name': '福州新闻综合',
             'tvg_id': 'FuzhouNews', 'url': self.URL + '?city=fuzhou'},
        ]
        merged = live_channels.merge_channels(entries)
        self.assertEqual({item['name'] for item in merged}, {'厦门新闻综合', '福州新闻综合'})
        self.assertTrue(all(len(item['urls']) == 1 for item in merged))
        self.assertEqual(merged, live_channels.merge_channels(reversed(entries)))
        self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(
            live_channels.render_m3u(merged))))

    def test_generic_names_with_distinct_epg_ids_never_collapse(self):
        for group in ('福建', '北京'):
            entries = [
                {'name': '新闻综合', 'group': group, 'tvg_id': 'news-one', 'url': self.URL + '?one'},
                {'name': '新闻综合', 'group': group, 'tvg_id': 'news-two', 'url': self.URL + '?two'},
            ]
            with self.subTest(group=group):
                merged = live_channels.merge_channels(entries)
                self.assertEqual(len(merged), 2)
                self.assertEqual(len({item['id'] for item in merged}), 2)
                self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(
                    live_channels.render_m3u(merged))))

    def test_province_alone_does_not_merge_ambiguous_news_stations(self):
        entries = [{'name': '新闻综合', 'group': '福建', 'url': self.URL + '?one'},
                   {'name': '新闻综合', 'group': '福建', 'url': self.URL + '?two'}]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(
            live_channels.render_m3u(merged))))

    def test_same_explicit_epg_scope_can_combine_generic_station_routes(self):
        entries = [{'name': '新闻综合', 'group': '福建', 'tvg_id': 'XiamenNews', 'url': self.URL + '?one'},
                   {'name': '新闻综合', 'group': '福建', 'tvg_id': 'XiamenNews', 'url': self.URL + '?two'}]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0]['urls']), 2)

    def test_known_tvg_identity_can_replace_an_unknown_display_label(self):
        entries = [{'name': 'Local One', 'tvg_name': 'CCTV1', 'url': self.URL}]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(merged[0]['id'], 'cctv-1')
        self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(
            live_channels.render_m3u(merged))))

    def test_url_mapping_metadata_never_becomes_an_extra_stream(self):
        payload = {'name': 'CCTV1', 'urls': {
            'primary': self.URL, 'tvg-name': 'https://meta.test/name',
            'logo': 'https://meta.test/logo', 'name_evidence': ['https://meta.test/alias']}}
        entries = live_channels.parse_playlist(payload)
        self.assertEqual([entry['url'] for entry in entries], [self.URL])

    def test_same_url_combines_complementary_headers_and_options(self):
        entries = [
            {'name': 'CCTV1', 'url': self.URL, 'headers': {'Referer': 'https://origin.test'},
             'options': {'network-caching': '1000'}},
            {'name': 'CCTV-1', 'url': self.URL, 'headers': {'User-Agent': 'IPTV Player'},
             'options': {'kodi:inputstream.adaptive.manifest_type': 'hls'}},
        ]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(merged[0]['urls'], [self.URL])
        meta = merged[0]['url_metadata'][self.URL]
        self.assertEqual(meta['headers'], {'Referer': 'https://origin.test', 'User-Agent': 'IPTV Player'})
        self.assertEqual(meta['options'], {'network-caching': '1000',
                                          'kodi:inputstream.adaptive.manifest_type': 'hls'})
        self.assertEqual(merged, live_channels.merge_channels(reversed(entries)))
        self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(
            live_channels.render_m3u(merged))))

    def test_same_url_conflicts_resolve_deterministically_without_duplicates(self):
        entries = [
            {'name': 'CCTV1', 'url': self.URL, 'headers': {'User-Agent': 'Z Player'},
             'options': {'http-user-agent': 'Z Player', 'network-caching': '2000'}},
            {'name': 'CCTV1', 'url': self.URL, 'headers': {'User-Agent': 'A Player'},
             'options': {'network-caching': '1000'}},
        ]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(merged[0]['urls'], [self.URL])
        meta = merged[0]['url_metadata'][self.URL]
        self.assertEqual(meta['headers']['User-Agent'], 'A Player')
        self.assertEqual(meta['options'], {'http-user-agent': 'A Player', 'network-caching': '1000'})
        self.assertEqual(merged, live_channels.merge_channels(reversed(entries)))
        self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(
            live_channels.render_m3u(merged))))


class RealArtifactRegressionTests(unittest.TestCase):
    BASE = 'https://media.test/live'

    def entry(self, name, suffix='one.m3u8', **metadata):
        return {'name': name, 'url': self.BASE + '/' + suffix,
                'country': 'CN', 'language': 'Chinese', **metadata}

    def test_radio_names_are_not_television_even_with_chinese_metadata(self):
        names = ('云南交通之声', '四川交通广播', '福建新闻广播', '上海第一财经广播',
                 '云南经济广播私家车电台', '福建纯音频频道', 'China Radio', 'CCTV1 AUDIO')
        for name in names:
            with self.subTest(name=name):
                entry = self.entry(name)
                self.assertFalse(live_channels.is_chinese_channel(entry))
                self.assertEqual(live_channels.merge_channels([entry]), [])

    def test_explicit_audio_groups_override_a_known_tv_name(self):
        for group in ('网络电台', '广播', '纯音频', 'Audio', 'RADIO'):
            with self.subTest(group=group):
                self.assertFalse(live_channels.is_chinese_channel(self.entry('CCTV1', group=group)))

    def test_radio_television_broadcaster_names_are_not_radio_only(self):
        for name in ('云南广播电视台新闻综合', '福建广播电视台新闻频道', 'CCTV1'):
            with self.subTest(name=name):
                entry = self.entry(name, group='福建广播电视台')
                self.assertTrue(live_channels.is_chinese_channel(entry))
                self.assertEqual(len(live_channels.merge_channels([entry])), 1)

    def test_explicit_minority_language_and_yanbian_one_are_rejected(self):
        for name in ('德宏公共民语', '德宏公共民語', '云南民族语频道', '西藏藏文', '内蒙古蒙文',
                     '延边-1', '延边1HD', '吉林延边-1', '延邊-1', '延边-1汉语'):
            with self.subTest(name=name):
                self.assertFalse(live_channels.is_chinese_channel(self.entry(name)))

    def test_yanbian_two_and_explicit_han_language_are_not_blanket_vetoed(self):
        for name in ('延边-2', '延边-2汉语', '延边汉语综合'):
            with self.subTest(name=name):
                self.assertTrue(live_channels.is_chinese_channel(self.entry(name)))

    def test_scheduled_single_match_and_replay_names_are_not_stations(self):
        names = (
            '贵州村超富民村足球队VS大利村全场回放1:00',
            '贵州村超富民村足球队VS水尾村足球队2026赛季贵州村超联赛第八轮:富民村VS水尾村16:30',
            '贵州村超色边村VS大利村2026-12-05 14:30',
            '贵州村超揭幕战16:30', '世界杯决赛2026年12月5日20:00',
            'CCTV5 中国 VS 日本 2026-12-05', '贵州体育单场赛事', '福建赛事预告',
        )
        for name in names:
            with self.subTest(name=name):
                entry = self.entry(name, group='体育-今天06-21')
                self.assertFalse(live_channels.is_chinese_channel(entry))
                self.assertEqual(live_channels.merge_channels([entry]), [])

    def test_normal_sports_and_non_full_day_tv_are_preserved(self):
        for name in ('CCTV5', 'CCTV5+体育赛事', 'CCTV风云足球', '广东体育', 'BRTV北京卫视NOT24/7'):
            with self.subTest(name=name):
                entry = self.entry(name, group='体育-今天06-21')
                self.assertTrue(live_channels.is_chinese_channel(entry))
                self.assertEqual(len(live_channels.merge_channels([entry])), 1)
        names = ('BRTV北京卫视', 'BRTV北京卫视NOT24/7', '北京卫视')
        merged = live_channels.merge_channels([self.entry(name, str(index)) for index, name in enumerate(names)])
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0]['urls']), 3)

    def test_clear_route_notes_are_removed_before_deduplication(self):
        for note in ('$LR•8•IPV4『线路4』', '$LR•线路 2', '$线路1', '$可回放'):
            with self.subTest(note=note):
                raw = '#EXTM3U\n#EXTINF:-1,CCTV1\n' + self.BASE + '/one.m3u8' + note + '\n'
                parsed = live_channels.parse_playlist(raw)
                self.assertEqual(parsed[0]['url'], self.BASE + '/one.m3u8')
                merged = live_channels.merge_channels(parsed + [self.entry('CCTV1')])
                self.assertEqual(merged[0]['urls'], [self.BASE + '/one.m3u8'])

    def test_complete_human_route_annotation_after_auth_is_not_auth_data(self):
        for key in ('auth', 'auth_key', 'token'):
            with self.subTest(key=key):
                base = self.BASE + '/one.m3u8?' + key + '=test20251009'
                entry = self.entry('CCTV1')
                entry['url'] = base + '$LR•12•IPV4『线路7』'
                self.assertEqual(live_channels.parse_playlist([entry])[0]['url'], base)

    def test_route_annotation_does_not_hide_forbidden_literal_controls(self):
        for code in (0, 10, 127, 133, 0x2028):
            with self.subTest(code=code):
                entry = self.entry('CCTV1')
                entry['url'] += '$LR•route' + chr(code)
                self.assertEqual(live_channels.parse_playlist([entry]), [])

    def test_route_notes_after_routing_queries_keep_the_entire_query(self):
        base = self.BASE + '/one.m3u8?key=txiptv&playlive=1&authid=0'
        raw = [{'name': 'CCTV1', 'url': base + '$LR•8•IPV4『线路4』|User-Agent=Player'}]
        parsed = live_channels.parse_playlist(raw)
        self.assertEqual(parsed[0]['url'], base)
        self.assertEqual(parsed[0]['headers'], {'User-Agent': 'Player'})

    def test_extra_explicit_playback_notes_do_not_enter_http_queries(self):
        cases = (
            (self.BASE + '/one?channel_id=20065&fbl=$加载慢', self.BASE + '/one?channel_id=20065&fbl='),
            (self.BASE + '/one?authid=0$陕西电信酒店', self.BASE + '/one?authid=0'),
            (self.BASE + '/one?token=abc$加载慢', self.BASE + '/one?token=abc$加载慢'),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                entry = self.entry('CCTV1')
                entry['url'] = raw
                self.assertEqual(live_channels.parse_playlist([entry])[0]['url'], expected)

    def test_route_notes_preserve_all_later_query_fields_and_token_data(self):
        cases = (
            ('/one?id=1$线路1&token=abc$def&foo=', '/one?id=1&token=abc$def&foo='),
            ('/one.m3u8$线路1?token=a$b&optional=', '/one.m3u8?token=a$b&optional='),
            ('/one?auth=secret$LR•12•IPV4『线路7』&token=opaque$abc', '/one?auth=secret&token=opaque$abc'),
            ('/one?token=opaque$线路1&channel=CCTV1', '/one?token=opaque$线路1&channel=CCTV1'),
            ('/one?id=1$线路1&token=x$LR•literal&optional=1', '/one?id=1&token=x$LR•literal&optional=1'),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                entry = self.entry('CCTV1')
                entry['url'] = self.BASE + raw
                self.assertEqual(live_channels.parse_playlist([entry])[0]['url'], self.BASE + expected)

    def test_catchup_url_attribute_does_not_make_a_tv_station_a_replay_event(self):
        entry = self.entry('CCTV1')
        entry['url'] += '$可回放'
        merged = live_channels.merge_channels([entry])
        self.assertEqual(merged[0]['urls'], [self.BASE + '/one.m3u8'])

    def test_opaque_tokens_and_unmarked_dollar_values_are_never_rewritten(self):
        queries = ('token=abc$def', 'token=abc$LR•literal', 'token=abc$线路1',
                   'signature=a$可回放', 'token=a%24LR%E2%80%A2b', 'id=1&optional=a$b')
        for query in queries:
            with self.subTest(query=query):
                url = self.BASE + '/one.m3u8?' + query
                entry = self.entry('CCTV1')
                entry['url'] = url
                self.assertEqual(live_channels.parse_playlist([entry])[0]['url'], url)

    def test_empty_routing_ids_are_rejected_but_optional_empty_values_are_kept(self):
        for key in ('id', 'ID', 'channel', 'cid', 'chid', 'channel_id', 'channel-id', 'liveid', 'stream_id', 'vid'):
            for value in ('', '%20'):
                with self.subTest(key=key, value=value):
                    entry = self.entry('CCTV1')
                    entry['url'] = self.BASE + '/?'+ key + '=' + value
                    self.assertEqual(live_channels.parse_playlist([entry]), [])
        for query in ('id=0', 'cid=001', 'optional=&tracking&token=', 'foo=&channel=CCTV1'):
            with self.subTest(query=query):
                entry = self.entry('CCTV1')
                entry['url'] += '?' + query
                self.assertEqual(live_channels.parse_playlist([entry])[0]['url'], entry['url'])

    def test_explicit_safe_aliases_merge_without_relying_on_shared_urls(self):
        aliases = (
            ('BRTV新闻', 'BTV新闻', '北京新闻', 'BTV-9'),
            ('BRTV文艺', 'BTV文艺', '北京文艺', 'BTV-2'),
            ('BRTV北京卫视', 'BTV北京卫视', '北京卫视', 'BTV-1'),
            ('BRTV体育休闲', 'BTV体育', '北京体育'),
            ('凤凰中文', '凤凰中文台'), ('东方卫视', '上海卫视'),
            ('东南卫视', '福建东南卫视'), ('RTHK32', 'RTHK-32', '港台电视32'),
            ('上海东方影视', '东方影视'),
        )
        for group in aliases:
            entries = [self.entry(name, str(index)) for index, name in enumerate(group)]
            with self.subTest(names=group):
                merged = live_channels.merge_channels(entries)
                self.assertEqual(len(merged), 1)
                self.assertEqual(len(merged[0]['urls']), len(group))
                self.assertEqual(merged, live_channels.merge_channels(reversed(entries)))
                self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(
                    live_channels.render_m3u(merged))))

    def test_similar_city_and_vague_dandong_names_remain_distinct(self):
        names = ('丹东', '辽宁丹东', '丹东新闻综合', '上海新闻综合', '嘉兴新闻综合', '苏州新闻综合')
        merged = live_channels.merge_channels([self.entry(name, str(index)) for index, name in enumerate(names)])
        self.assertEqual(len(merged), len(names))
        self.assertEqual(len({channel['id'] for channel in merged}), len(names))

    def test_cross_station_exact_url_is_removed_from_every_claimant(self):
        entries = [self.entry('CCTV1', 'shared-a'), self.entry('CCTV3', 'shared-a'),
                   self.entry('CCTV1', 'private-one'), self.entry('上海新闻综合', 'shared-b'),
                   self.entry('嘉兴新闻综合', 'shared-b'), self.entry('上海新闻综合', 'private-shanghai')]
        diagnostics = {}
        merged = live_channels.merge_channels(entries, diagnostics=diagnostics)
        self.assertEqual(diagnostics, {'ambiguous_urls': 2, 'ambiguous_routes': 4, 'empty_stations': 2})
        self.assertEqual({channel['name'] for channel in merged}, {'CCTV-1', '上海新闻综合'})
        self.assertEqual({url for channel in merged for url in channel['urls']},
                         {self.BASE + '/private-one', self.BASE + '/private-shanghai'})
        reverse_diagnostics = {}
        self.assertEqual(merged, live_channels.merge_channels(reversed(entries), reverse_diagnostics))
        self.assertEqual(reverse_diagnostics, diagnostics)

    def test_headers_do_not_disambiguate_cross_station_shared_url(self):
        entries = [self.entry('CCTV1', headers={'User-Agent': 'One'}),
                   self.entry('CCTV2', headers={'User-Agent': 'Two'})]
        diagnostics = {}
        self.assertEqual(live_channels.merge_channels(entries, diagnostics), [])
        self.assertEqual(diagnostics, {'ambiguous_urls': 1, 'ambiguous_routes': 2, 'empty_stations': 2})

    def test_aliases_and_route_labels_are_normalized_before_ambiguity_checks(self):
        entries = [self.entry('BTV新闻'), self.entry('BRTV新闻'), self.entry('北京新闻')]
        entries[1]['url'] += '$LR•1•线路1'
        entries[2]['url'] += '$可回放'
        diagnostics = {}
        merged = live_channels.merge_channels(entries, diagnostics)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]['urls'], [self.BASE + '/one.m3u8'])
        self.assertEqual(diagnostics, {'ambiguous_urls': 0, 'ambiguous_routes': 0, 'empty_stations': 0})
        entries.append(self.entry('上海新闻综合'))
        self.assertEqual(live_channels.merge_channels(entries, diagnostics), [])
        self.assertEqual(diagnostics, {'ambiguous_urls': 1, 'ambiguous_routes': 2, 'empty_stations': 2})

    def test_query_and_port_differences_still_identify_distinct_routes(self):
        urls = ('https://media.test/live/one?id=1', 'https://media.test/live/one?id=2',
                'https://media.test:8443/live/one?id=1')
        entries = [self.entry(name) for name in ('CCTV1', 'CCTV2', 'CCTV3')]
        for entry, url in zip(entries, urls):
            entry['url'] = url
        diagnostics = {}
        self.assertEqual(len(live_channels.merge_channels(entries, diagnostics)), 3)
        self.assertEqual(diagnostics['ambiguous_urls'], 0)

    def test_canonical_cctv_and_cetv_groups_override_source_buckets(self):
        cases = (('CCTV1', '央视频道'), ('CCTV5+', '央视频道'), ('CCTV4K', '央视频道'),
                 ('CCTV风云足球', '央视频道'), ('CETV1', '教育频道'), ('CETV早期教育', '教育频道'))
        entries = [self.entry(name, str(index), group='上海上海') for index, (name, _) in enumerate(cases)]
        merged = live_channels.merge_channels(entries)
        by_url = {url: channel for channel in merged for url in channel['urls']}
        for index, (_, group) in enumerate(cases):
            self.assertEqual(by_url[self.BASE + '/' + str(index)]['group'], group)
        self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(
            live_channels.render_m3u(merged))))

    def test_generic_local_scope_and_opaque_ids_survive_canonical_group_changes(self):
        entries = [self.entry('新闻综合', 'xiamen', group='福建', tvg_id='XiamenNews'),
                   self.entry('新闻综合', 'fuzhou', group='福建', tvg_id='FuzhouNews')]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(len(merged), 2)
        self.assertTrue(all(channel['group'] == '福建' for channel in merged))
        self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(
            live_channels.render_m3u(merged))))

    def test_diagnostics_are_per_call_and_empty_input_is_compatible(self):
        diagnostics = {'ambiguous_urls': 99, 'ambiguous_routes': 99, 'empty_stations': 99, 'other': 'retained'}
        self.assertEqual(live_channels.merge_channels([], diagnostics), [])
        self.assertEqual(diagnostics, {'ambiguous_urls': 0, 'ambiguous_routes': 0,
                                       'empty_stations': 0, 'other': 'retained'})
        self.assertEqual(live_channels.merge_channels([]), [])


class MultilingualIdentityRegressionTests(unittest.TestCase):
    def entry(self, name, index=0, **metadata):
        return {'name': name, 'url': 'https://media.test/multi/' + str(index),
                'country': 'CN', 'language': 'zh', **metadata}

    def test_unknown_multilingual_numbered_and_generic_names_ignore_generic_zh(self):
        names = ['新疆卫视' + str(number) for number in range(1, 14)] + [
            'XJTV4', 'XJTV6', 'XJTV7', 'XJTV8', 'XZTV2', 'NMTV2',
            '新疆综合', '内蒙古综合', '延边频道', '延边电视台',
            '乌鲁木齐1', '伊犁哈萨克1', '伊犁哈萨克2', '伊犁哈萨克3', '伊犁哈萨克4',
            '克孜勒苏柯尔克孜1', '克孜勒苏柯尔克孜2', '克孜勒苏柯尔克孜3',
            '喀什1', '喀什2', '喀什3', '阿克苏1', '阿克苏2', '阿勒泰1',
            '哈密TV1', '哈密TV3', '包头TV1', '锡林郭勒1', '锡林郭勒2',
            '四川甘孜综合', '甘南综合', '德宏新闻综合', '黔南-1',
        ]
        for index, name in enumerate(names):
            with self.subTest(name=name):
                entry = self.entry(name, index)
                self.assertFalse(live_channels.is_chinese_channel(entry))
                self.assertEqual(live_channels.merge_channels([entry]), [])

    def test_stable_negative_numbered_aliases_cannot_be_washed_by_a_han_name(self):
        names = ('新疆卫视2', 'XJTV-02', '新疆电视二套', '新疆广播电视台第三套',
                 '中国新疆维吾尔自治区电视台2', '延边TV1', '延边电视1', '延边一套',
                 '吉林省延边电视第一套', '延邊電視壹套', 'YBTV01',
                 '延边朝鲜族自治州电视台1', '新疆卫视2:33016')
        for name in names:
            with self.subTest(name=name):
                self.assertFalse(live_channels.is_chinese_channel(self.entry(name)))
                self.assertFalse(live_channels.is_chinese_channel(self.entry(name + '汉语综合')))

    def test_unproved_current_numbering_is_not_a_hard_language_denylist(self):
        for number in (1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13):
            with self.subTest(number=number):
                bare = '新疆卫视' + str(number)
                self.assertFalse(live_channels.is_chinese_channel(self.entry(bare)))
                self.assertTrue(live_channels.is_chinese_channel(self.entry(bare + '汉语综合')))

    def test_yanbian_second_station_and_explicit_han_names_are_preserved(self):
        for name in ('延边-2', '延边TV2', '延边电视二套', '吉林省延边电视第二套',
                     'YBTV02', 'YATV2', '延邊電視二套', '延边TV2汉语综合',
                     '延边朝鲜族自治州电视台2'):
            with self.subTest(name=name):
                self.assertTrue(live_channels.is_chinese_channel({'name': name}))

    def test_explicit_local_han_names_need_no_source_wide_zh_tag(self):
        for name in ('伊犁汉语综合', '喀什汉语频道', '克孜勒苏柯尔克孜汉语新闻',
                     '拉萨汉语综合', '内蒙古汉语新闻', '甘南汉语综合', '延边汉语综合',
                     '延边朝鲜族自治州汉语综合'):
            with self.subTest(name=name):
                self.assertTrue(live_channels.is_chinese_channel({'name': name}))

    def test_regional_source_groups_do_not_reclassify_a_specific_known_station(self):
        for name in ('CCTV1', 'CCTV4', 'CCTV4K', 'CCTV5+', 'CCTV8K', 'CETV2', 'BRTV新闻', '湖南卫视'):
            for group in ('新疆', '新疆电信-组播1', '新疆卫视2', '延边TV1', '内蒙古', '西藏'):
                with self.subTest(name=name, group=group):
                    self.assertTrue(live_channels.is_chinese_channel(self.entry(name, group=group)))

    def test_unscoped_generic_names_in_multilingual_groups_need_channel_identity(self):
        for name in ('新闻综合', '综合', '频道1', '城市直播'):
            for group in ('新疆', '新疆电信-组播1', '延边', '西藏', '内蒙古'):
                with self.subTest(name=name, group=group):
                    self.assertFalse(live_channels.is_chinese_channel(self.entry(name, group=group)))

    def test_place_substrings_and_different_city_names_are_not_multilingual_evidence(self):
        for name in ('佛山南海频道', '南昌都市频道', '大兴安岭新闻综合', '甘南县综合',
                     '黑龙江甘南县综合', '福州1', '广州新闻综合'):
            with self.subTest(name=name):
                self.assertTrue(live_channels.is_chinese_channel(self.entry(name, group='新疆')))

        # The new gate targets multilingual uncertainty; keep the existing
        # positive identity policy for ordinary domestic city-number stations.
        self.assertTrue(live_channels.is_chinese_channel({'name': '福州1'}))

    def test_inherited_generic_container_names_are_not_station_identities(self):
        parsed = live_channels.parse_playlist({'name': '新疆电视台', 'channels': [self.entry('CCTV1')]})
        self.assertEqual(len(parsed), 1)
        self.assertTrue(live_channels.is_chinese_channel(parsed[0]))

    def test_current_and_inherited_known_negative_aliases_still_win(self):
        for key in ('title', 'channel_name', 'tvg_name', 'tvg-name', 'name_evidence'):
            with self.subTest(key=key):
                self.assertFalse(live_channels.is_chinese_channel(self.entry('CCTV1', **{key: 'XJTV2'})))
        parsed = live_channels.parse_playlist({'name': '延边TV1', 'channels': [self.entry('CCTV1')]})
        self.assertFalse(live_channels.is_chinese_channel(parsed[0]))

    def test_extreme_quality_names_merge_into_their_specific_station(self):
        names = ('东方卫视', '北京卫视', '天津卫视', '安徽卫视', '山东卫视', '广东卫视', '江苏卫视',
                 '浙江卫视', '深圳卫视', '湖北卫视', '湖南卫视', '辽宁卫视', '黑龙江卫视')
        for name in names:
            with self.subTest(name=name):
                entries = [self.entry(name, 0), self.entry(name + '-极清', 1), self.entry(name + '-極清', 2)]
                merged = live_channels.merge_channels(entries)
                self.assertEqual(len(merged), 1)
                self.assertEqual(len(merged[0]['urls']), 3)
                self.assertNotIn('极清', merged[0]['name'])

    def test_reviewed_phoenix_and_beijing_news_aliases_share_one_identity(self):
        groups = (('凤凰中文台', '凤凰中文', '凤凰卫视中文台'),
                  ('凤凰资讯', '凤凰资讯台', '凤凰卫视资讯台'),
                  ('BRTV新闻', '北京新闻频道', 'BTV新闻频道', 'BRTV新闻频道'))
        for names in groups:
            with self.subTest(names=names):
                merged = live_channels.merge_channels([self.entry(name, index) for index, name in enumerate(names)])
                self.assertEqual(len(merged), 1)
                self.assertEqual(len(merged[0]['urls']), len(names))

    def test_north_american_feed_is_not_a_quality_alias_of_the_main_feed(self):
        for main, north in (('翡翠台', '翡翠台北美版'), ('凤凰中文台', '凤凰卫视中文台北美版')):
            with self.subTest(main=main):
                merged = live_channels.merge_channels([self.entry(main, 0), self.entry(north, 1),
                                                       self.entry(north + '-极清', 2)])
                self.assertEqual(len(merged), 2)
                self.assertEqual(len({channel['id'] for channel in merged}), 2)
                self.assertTrue(any('北美版' in channel['name'] for channel in merged))

    def test_native_cctv_ultra_and_plus_stations_survive_extreme_quality_cleanup(self):
        names = ('CCTV4', 'CCTV4K', 'CCTV5', 'CCTV5+', 'CCTV8', 'CCTV8K')
        merged = live_channels.merge_channels([self.entry(name + '-极清', index) for index, name in enumerate(names)])
        self.assertEqual({channel['id'] for channel in merged}, {'cctv-4', 'cctv-4k', 'cctv-5', 'cctv-5+', 'cctv-8', 'cctv-8k'})

    def test_filters_aliases_and_playback_metadata_roundtrip_deterministically(self):
        entries = [self.entry('新疆卫视2', 0), self.entry('延边TV1', 1),
                   self.entry('伊犁汉语综合', 2, headers={'User-Agent': 'Player'}),
                   self.entry('凤凰卫视资讯台', 3), self.entry('凤凰资讯', 4),
                   self.entry('湖南卫视-极清', 5), self.entry('湖南卫视', 6)]
        merged = live_channels.merge_channels(entries)
        self.assertEqual(merged, live_channels.merge_channels(reversed(entries)))
        self.assertEqual(merged, live_channels.merge_channels(live_channels.parse_playlist(live_channels.render_m3u(merged))))
        self.assertEqual(sum(len(channel['urls']) for channel in merged), 5)
        han = next(channel for channel in merged if channel['name'] == '伊犁汉语综合')
        self.assertEqual(han['url_metadata'][self.entry('伊犁汉语综合', 2)['url']]['headers'], {'User-Agent': 'Player'})


if __name__ == '__main__':
    unittest.main()
