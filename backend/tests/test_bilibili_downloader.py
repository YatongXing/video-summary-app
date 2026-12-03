"""Unit tests for Bilibili downloader metadata bounds, TLS EOF retries, and egress IP rotation."""
import asyncio
import io
import json
import ssl
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'deploy' / 'bilibili'))
sys.path.insert(0, str(ROOT / 'backend' / 'app'))

import egress  # noqa: E402


def _load_extract():
    if 'resource' not in sys.modules and sys.platform == 'win32':
        res = types.ModuleType('resource')
        res.RLIMIT_FSIZE = 1
        res.setrlimit = lambda *_args: None
        sys.modules['resource'] = res
    if 'yt_dlp' not in sys.modules:
        yt_dlp = types.ModuleType('yt_dlp')
        extractor = types.ModuleType('yt_dlp.extractor')
        bilibili = types.ModuleType('yt_dlp.extractor.bilibili')
        utils = types.ModuleType('yt_dlp.utils')
        networking = types.ModuleType('yt_dlp.networking')
        common = types.ModuleType('yt_dlp.networking.common')
        exceptions = types.ModuleType('yt_dlp.networking.exceptions')
        version = types.ModuleType('yt_dlp.version')

        class DummyYoutubeDL:
            def __init__(self, options=None, auto_init=False):
                self.options = options or {}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class DummyBiliBiliIE:
            def __init__(self, ydl):
                self._downloader = ydl

        class DummyYoutubeDLError(Exception):
            pass

        class DummyRequestError(Exception):
            def __init__(self, msg='', cause=None):
                super().__init__(msg)
                self.cause = cause

        class DummyHTTPError(DummyRequestError):
            def __init__(self, status=500):
                super().__init__(f'HTTP Error {status}')
                self.status = status

        yt_dlp.YoutubeDL = DummyYoutubeDL
        bilibili.BiliBiliIE = DummyBiliBiliIE
        utils.YoutubeDLError = DummyYoutubeDLError
        common.Request = lambda url, headers=None: (url, headers)
        exceptions.HTTPError = DummyHTTPError
        exceptions.RequestError = DummyRequestError
        version.__version__ = '2026.10.26'

        sys.modules['yt_dlp'] = yt_dlp
        sys.modules['yt_dlp.extractor'] = extractor
        sys.modules['yt_dlp.extractor.bilibili'] = bilibili
        sys.modules['yt_dlp.utils'] = utils
        sys.modules['yt_dlp.networking'] = networking
        sys.modules['yt_dlp.networking.common'] = common
        sys.modules['yt_dlp.networking.exceptions'] = exceptions
        sys.modules['yt_dlp.version'] = version

    import extract  # noqa: E402
    return extract


class TestBilibiliDownloader(unittest.TestCase):
    def test_large_collection_view_metadata_accepted_up_to_8mib(self):
        extract = _load_extract()
        self.assertEqual(extract.VIEW_METADATA_BYTES, 8 * 1024 * 1024)

        large_view = {
            'code': 0,
            'data': {
                'bvid': 'BV1tRWo6KEuV',
                'rights': {},
                'ugc_season': {'episodes': ['x' * 1024] * 1500},
                'pages': [{'page': 1, 'cid': 43548542760, 'duration': 841}],
            },
        }
        payload = json.dumps(large_view).encode('utf-8')
        self.assertGreater(len(payload), 1024 * 1024)
        self.assertLess(len(payload), extract.VIEW_METADATA_BYTES)

        subtitle_doc = json.dumps({'language': 'zh', 'segments': [[0, 841, 'hello']]}).encode('utf-8')

        class FakeYDL:
            def __init__(self, *_args, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def urlopen(self, _req):
                return io.BytesIO(payload)

        class FakeBiliBiliIE:
            def __init__(self, _ydl):
                pass

            def extract(self, _url):
                self.verified = True
                return {'id': 'BV1tRWo6KEuV_p1', 'duration': 841, 'formats': []}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(extract, 'YoutubeDL', FakeYDL), \
                 mock.patch.object(extract, 'BiliBiliIE', FakeBiliBiliIE), \
                 mock.patch.object(extract, 'open_admission_metadata', lambda ydl, url, _logger: io.BytesIO(payload)), \
                 mock.patch.object(extract, 'platform_subtitles', lambda *_args: subtitle_doc):
                result = extract.extract('BV1tRWo6KEuV', 1, Path(tmp), extract.Diagnostics(), combine_visual=False)
                self.assertEqual(result, {'duration': 841, 'evidence': 'PLATFORM_SUBTITLES'})

    def test_view_metadata_over_8mib_rejected(self):
        extract = _load_extract()
        oversized = b'x' * (extract.VIEW_METADATA_BYTES + 10)

        class FakeYDL:
            def __init__(self, *_args, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(extract, 'YoutubeDL', FakeYDL), \
                 mock.patch.object(extract, 'open_admission_metadata', lambda *_args: io.BytesIO(oversized)):
                with self.assertRaises(extract.Rejected) as ctx:
                    extract.extract('BV1tRWo6KEuV', 1, Path(tmp), extract.Diagnostics(), combine_visual=False)
                self.assertEqual(ctx.exception.args[0], 'UNAVAILABLE')

    def test_tls_eof_retries_transient_error_and_stops_on_non_tls(self):
        extract = _load_extract()
        calls = {'count': 0}

        class FakeYDL:
            def urlopen(self, _req):
                calls['count'] += 1
                if calls['count'] < 3:
                    raise extract.RequestError('EOF', cause=ssl.SSLEOFError(8, 'UNEXPECTED_EOF_WHILE_READING'))
                return 'ok'

        ydl = FakeYDL()
        extract.install_tls_eof_retries(ydl, max_attempts=3, delay=0)
        self.assertEqual(ydl.urlopen('https://api.bilibili.com/test'), 'ok')
        self.assertEqual(calls['count'], 3)

        non_tls_calls = {'count': 0}

        class FailingYDL:
            def urlopen(self, _req):
                non_tls_calls['count'] += 1
                raise extract.HTTPError(403)

        failing = FailingYDL()
        extract.install_tls_eof_retries(failing, max_attempts=3, delay=0)
        with self.assertRaises(extract.HTTPError):
            failing.urlopen('https://api.bilibili.com/test')
        self.assertEqual(non_tls_calls['count'], 1)

    def test_egress_rotates_and_falls_back_across_validated_ipv4(self):
        egress._HOST_CURSOR.clear()
        addresses = ['218.60.18.13', '218.60.18.14', '218.60.18.15', '218.60.18.16']
        attempted = []

        async def fake_open(ip, port, family=None):
            attempted.append((ip, port))
            if ip == '218.60.18.13':
                raise OSError('connection reset')
            return ('reader', 'writer')

        with mock.patch.object(egress.asyncio, 'open_connection', side_effect=fake_open):
            res1 = asyncio.run(egress.open_upstream('api.bilibili.com', addresses))
            res2 = asyncio.run(egress.open_upstream('api.bilibili.com', addresses))

        self.assertEqual(res1, ('reader', 'writer'))
        self.assertEqual(res2, ('reader', 'writer'))
        # First call tried .13 (failed) -> fell back to .14; second call started at .14.
        self.assertEqual(attempted, [('218.60.18.13', 443), ('218.60.18.14', 443), ('218.60.18.14', 443)])

    def test_egress_policy_unchanged(self):
        self.assertTrue(egress.permitted('api.bilibili.com'))
        self.assertTrue(egress.permitted('www.bilibili.com'))
        self.assertTrue(egress.permitted('upos-sz-mirrorcos.bilivideo.com'))
        self.assertFalse(egress.permitted('127.0.0.1'))
        self.assertFalse(egress.permitted('example.com'))

    def test_filter_permitted_formats_excludes_non_443_mcdn_urls(self):
        extract = _load_extract()
        info = {
            'formats': [
                {'format_id': '30280', 'url': 'https://xy58x19x174x144xy.mcdn.bilivideo.cn:8082/upgcxcode/a.m4a', 'protocol': 'https'},
                {'format_id': '30216', 'url': 'https://upos-sz-mirrorcoso1.bilivideo.com/upgcxcode/b.m4a', 'protocol': None},
                {'format_id': 'bad-scheme', 'url': 'http://upos-sz-mirrorcos.bilivideo.com/c.m4a', 'protocol': 'http'},
            ]
        }
        extract._filter_permitted_formats(info)
        self.assertEqual([f['format_id'] for f in info['formats']], ['30216'])

    def test_download_track_retries_mid_read_drop_without_corrupting_bytes(self):
        import http.client
        extract = _load_extract()
        body = b'0123456789abcdef'
        calls = {'count': 0}

        class FakeResponse:
            def __init__(self, data, fail_after=None):
                self._data = data
                self._pos = 0
                self._fail_after = fail_after
                self.status = 206
                self.headers = {'Content-Encoding': 'identity', 'Content-Range': f'bytes 0-{len(body) - 1}/{len(body)}', 'ETag': '"v1"'}

            def read(self, size=-1):
                if self._fail_after is not None and self._pos >= self._fail_after:
                    raise http.client.IncompleteRead(self._data[:self._pos], len(self._data) - self._pos)
                if size == -1 or size is None:
                    out = self._data[self._pos:]
                else:
                    out = self._data[self._pos:self._pos + size]
                if self._fail_after is not None and self._pos + len(out) > self._fail_after:
                    out = self._data[self._pos:self._fail_after]
                self._pos += len(out)
                return out

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class FakeYDL:
            def urlopen(self, _req):
                calls['count'] += 1
                if calls['count'] == 1:
                    return FakeResponse(body, fail_after=5)
                return FakeResponse(body)

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'track.bin'
            size = extract.download_track(FakeYDL(), {'url': 'https://upos-sz-estgoss.bilivideo.com/test.mp4', 'protocol': 'https'}, target, 1024, retry_delay=0)
            self.assertEqual(size, len(body))
            self.assertEqual(target.read_bytes(), body)
            self.assertEqual(calls['count'], 2)

    def test_download_any_track_falls_back_when_primary_redirects_to_blocked_host(self):
        extract = _load_extract()
        body = b'fallback-stream-bytes'

        class FakeResponse:
            status = 206
            headers = {'Content-Encoding': 'identity', 'Content-Range': f'bytes 0-{len(body) - 1}/{len(body)}', 'ETag': '"v2"'}

            def __init__(self):
                self._done = False

            def read(self, _size=-1):
                if self._done:
                    return b''
                self._done = True
                return body

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class FakeYDL:
            def urlopen(self, req):
                url = req[0] if isinstance(req, tuple) else req.url
                if 'mirrorbd' in url:
                    raise extract.RequestError('Tunnel connection failed: 403 Forbidden')
                return FakeResponse()

        candidates = [
            {'url': 'https://upos-sz-mirrorbd.bilivideo.com/480.mp4', 'protocol': 'https', 'height': 480},
            {'url': 'https://upos-sz-mirrorcoso1.bilivideo.com/360.mp4', 'protocol': 'https', 'height': 360},
        ]
        selected = []
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'video.mp4'
            size = extract._download_any_track(
                FakeYDL(), candidates, target, 1024,
                on_select=lambda t: selected.append(t['height']), retry_delay=0,
            )
            self.assertEqual(selected, [480, 360])
            self.assertEqual(size, len(body))
            self.assertEqual(target.read_bytes(), body)

    def test_promote_permitted_dash_urls_recovers_443_backups_from_mcdn(self):
        extract = _load_extract()
        play_info = {
            'dash': {
                'audio': [
                    {
                        'id': 30280,
                        'baseUrl': 'https://xy111.mcdn.bilivideo.cn:8082/audio-high.m4s',
                        'backupUrl': [
                            'https://upos-sz-estgoss.bilivideo.com/audio-high-1.m4s',
                            'https://upos-sz-mirrorhw.bilivideo.com/audio-high-2.m4s',
                            'https://untrusted.example.invalid/audio.m4s',
                        ],
                    },
                    {
                        'id': 30216,
                        'baseUrl': 'https://xy222.mcdn.bilivideo.cn:8082/audio-low.m4s',
                        'backupUrl': ['http://upos-sz-estgoss.bilivideo.com/insecure.m4s'],
                    },
                ],
                'video': [
                    {
                        'id': 32,
                        'baseUrl': 'https://xy333.mcdn.bilivideo.cn:8082/video.m4s',
                        'backupUrl': ['https://upos-sz-mirrorcos.bilivideo.com/video-1.m4s'],
                    }
                ],
                'flac': {
                    'audio': {
                        'id': 30251,
                        'baseUrl': 'https://xy444.mcdn.bilivideo.cn:8082/flac.m4s',
                        'backupUrl': ['https://upos-sz-mirrorbd.bilivideo.com/flac.m4s'],
                    }
                },
            }
        }
        promoted = extract._promote_permitted_dash_urls(play_info)
        audio_urls = [item['baseUrl'] for item in promoted['dash']['audio']]
        self.assertEqual(audio_urls, [
            'https://upos-sz-estgoss.bilivideo.com/audio-high-1.m4s',
            'https://upos-sz-mirrorhw.bilivideo.com/audio-high-2.m4s',
            'https://xy222.mcdn.bilivideo.cn:8082/audio-low.m4s',
        ])
        self.assertEqual([item['baseUrl'] for item in promoted['dash']['video']], [
            'https://upos-sz-mirrorcos.bilivideo.com/video-1.m4s',
        ])
        self.assertEqual(
            promoted['dash']['flac']['audio']['baseUrl'],
            'https://upos-sz-mirrorbd.bilivideo.com/flac.m4s',
        )


if __name__ == '__main__':
    unittest.main()
