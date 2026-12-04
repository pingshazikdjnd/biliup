import asyncio
import copy
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import AioHTTPTestCase
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from biliup.config import config


def _bootstrap_modules():
    orig_get_running_loop = asyncio.get_running_loop
    temp_loop = asyncio.new_event_loop()

    def _safe_get_running_loop():
        try:
            return orig_get_running_loop()
        except RuntimeError:
            return temp_loop

    asyncio.get_running_loop = _safe_get_running_loop
    try:
        if 'streamers' not in config:
            config['streamers'] = {}
        import biliup.downloader as downloader_mod
        import biliup.uploader as uploader_mod
        import biliup.handler as handler_mod
        import biliup.common.util as util_mod
        import biliup.engine.download as download_mod
        import biliup.engine.upload as upload_mod
        import biliup.plugins.bilibili as bilibili_mod
        import biliup.plugins.biliuprs as biliuprs_mod
        import biliup.database.db as db_mod
        import biliup.database.models as models_mod
        import biliup.web as web_mod
        return (
            downloader_mod,
            uploader_mod,
            handler_mod,
            util_mod,
            download_mod,
            upload_mod,
            bilibili_mod,
            biliuprs_mod,
            db_mod,
            models_mod,
            web_mod,
        )
    finally:
        asyncio.get_running_loop = orig_get_running_loop
        temp_loop.close()


(
    downloader_mod,
    uploader_mod,
    handler_mod,
    util_mod,
    download_mod,
    upload_mod,
    bilibili_mod,
    biliuprs_mod,
    db_mod,
    models_mod,
    web_mod,
) = _bootstrap_modules()


class TestAuditCoreFixes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._orig_cwd = os.getcwd()
        self._tmpdir = tempfile.TemporaryDirectory()
        os.chdir(self._tmpdir.name)
        self._config_snapshot = {
            k: (v if k == 'PluginInfo' else copy.deepcopy(v))
            for k, v in config.data.items()
        }
        self._penalty_snapshot = copy.deepcopy(bilibili_mod._BILIUP_PENALTY_STATE)
        config.data.clear()
        config.data['streamers'] = {}
        bilibili_mod._BILIUP_PENALTY_STATE.clear()

    def tearDown(self):
        os.chdir(self._orig_cwd)
        self._tmpdir.cleanup()
        bilibili_mod._BILIUP_PENALTY_STATE.clear()
        bilibili_mod._BILIUP_PENALTY_STATE.update(self._penalty_snapshot)
        config.data.clear()
        config.data.update(self._config_snapshot)

    def test_downloader_breaks_on_first_match_and_applies_kwargs_to_general(self):
        created = []

        class FirstPlugin:
            VALID_URL_BASE = r'https://overlap\.example/vod/'

            def __init__(self, fname, url):
                self.fname = fname
                self.url = url
                self.suffix = 'flv'
                created.append(('first', self))

            def start(self):
                return ('first', self.suffix)

        class SecondPlugin:
            VALID_URL_BASE = r'https://overlap\.example/'

            def __init__(self, fname, url):
                self.fname = fname
                self.url = url
                self.suffix = 'flv'
                created.append(('second', self))

            def start(self):
                return ('second', self.suffix)

        class FakeGeneral:
            def __init__(self, fname, url):
                self.fname = fname
                self.url = url
                self.suffix = 'flv'
                self.filename_prefix = None

            def start(self):
                return ('general', self.suffix, self.filename_prefix)

        with patch.object(downloader_mod.Plugin, 'download_plugins', [FirstPlugin, SecondPlugin]):
            res = downloader_mod.download('up', 'https://overlap.example/vod/123', suffix='mp4')
            self.assertEqual(res, ('first', 'mp4'))
            self.assertEqual(len(created), 1)

            with patch.object(downloader_mod.general, '__plugin__', FakeGeneral):
                res_gen = downloader_mod.download(
                    'up',
                    'https://unknown.example/live/1',
                    suffix='mkv',
                    filename_prefix='{streamer}_custom',
                )
                self.assertEqual(res_gen, ('general', 'mkv', '{streamer}_custom'))

    def test_uploader_inherits_empty_keys_reads_template_flags_and_preserves_falsy(self):
        captured = {}

        class FakeUploader:
            def __init__(
                self,
                principal,
                data,
                lines='AUTO',
                user_cookie='cookies.json',
                copyright=2,
                dolby=0,
                hires=0,
                no_reprint=0,
                charging_pay=0,
                up_close_reply=True,
            ):
                captured['data'] = dict(data)
                captured['kwargs'] = {
                    'lines': lines,
                    'user_cookie': user_cookie,
                    'copyright': copyright,
                    'dolby': dolby,
                    'hires': hires,
                    'no_reprint': no_reprint,
                    'charging_pay': charging_pay,
                    'up_close_reply': up_close_reply,
                }

            def start(self, allowed_files=None):
                return ['ok']

        config.data.update({
            'lines': 'bda2',
            'user_cookie': 'data/global.json',
            'dolby': 0,
            'hires': 0,
            'no_reprint': 0,
            'charging_pay': 0,
            'streamers': {
                'up_a': {
                    'url': 'https://live.bilibili.com/1',
                    'uploader': 'fake_up',
                    'lines': '',
                    'user_cookie': '',
                    'dolby': 1,
                    'hires': 1,
                    'no_reprint': 1,
                    'charging_pay': 1,
                    'up_close_reply': False,
                }
            },
        })
        with patch.dict(uploader_mod.Plugin.upload_plugins, {'fake_up': FakeUploader}):
            res = uploader_mod.upload({'name': 'up_a', 'url': 'https://live.bilibili.com/1'})
        self.assertEqual(res, ['ok'])
        self.assertEqual(captured['kwargs']['lines'], 'bda2')
        self.assertEqual(captured['kwargs']['user_cookie'], 'data/global.json')
        self.assertEqual(captured['kwargs']['up_close_reply'], False)
        self.assertEqual(captured['kwargs']['dolby'], 1)
        self.assertEqual(captured['kwargs']['hires'], 1)
        self.assertEqual(captured['kwargs']['no_reprint'], 1)
        self.assertEqual(captured['kwargs']['charging_pay'], 1)
        self.assertEqual(captured['data']['dolby'], 1)
        self.assertEqual(captured['data']['hires'], 1)
        self.assertEqual(captured['data']['no_reprint'], 1)
        self.assertEqual(captured['data']['charging_pay'], 1)

    def test_fmt_title_and_desc_m_handles_none_date_and_no_self_nesting(self):
        data, ctx = uploader_mod.fmt_title_and_desc_m({
            'name': '模板A',
            'title': '{title} %Y',
            'date': None,
            'description': '简介 {title}',
        })
        self.assertNotIn('{title}', data['format_title'])
        self.assertTrue(data['format_title'].startswith('模板A '))
        self.assertEqual(ctx['description'], '简介 模板A')

    def test_gen_download_filename_no_infinite_loop_without_time_tokens(self):
        class DummyDL(download_mod.DownloadBase):
            async def acheck_stream(self, is_check=False):
                return True

        dl = DummyDL('主播A', 'https://live.bilibili.com/1', suffix='flv')
        dl.room_title = '固定标题'
        dl.filename_prefix = '{streamer}-{title}'

        first = dl.gen_download_filename(is_fmt=True)
        Path(f'{first}.flv').write_bytes(b'123')
        second = dl.gen_download_filename(is_fmt=True)
        self.assertEqual(second, f'{first}_p001')

        Path(f'{second}.flv.part').write_bytes(b'123')
        third = dl.gen_download_filename(is_fmt=True)
        self.assertEqual(third, f'{first}_p002')

    def test_timerange_and_get_duration_timezone_and_empty_segment_time(self):
        # 构造一个以 +08:00 表达的当前 UTC 窗口（当前时间前后各 10 分钟）
        now_utc = datetime.now(timezone.utc)
        now_cn = now_utc.astimezone(timezone(datetime.now().astimezone().utcoffset()))
        from datetime import timedelta
        tz_plus8 = timezone(timedelta(hours=8))
        start_plus8 = (now_utc - timedelta(minutes=10)).astimezone(tz_plus8).isoformat()
        end_plus8 = (now_utc + timedelta(minutes=10)).astimezone(tz_plus8).isoformat()
        tr_json = json.dumps([start_plus8, end_plus8])

        config.data['streamers'] = {'tz_up': {'time_range': tr_json}}
        self.assertTrue(util_mod.check_timerange('tz_up'))

        # segment_time 为 None 时也必须根据 time_range 计算剩余时长（约 10 分钟 = 600s）
        dur = download_mod.get_duration(None, tr_json)
        self.assertIsNotNone(dur)
        h, m, s = map(int, dur.split(':'))
        total = h * 3600 + m * 60 + s
        self.assertGreater(total, 500)
        self.assertLessEqual(total, 610)

    def test_should_record_ignores_blank_keywords_and_falls_back_to_instance(self):
        class DummyDL(download_mod.DownloadBase):
            async def acheck_stream(self, is_check=False):
                return True

        dl = DummyDL('kw_up', 'https://live.bilibili.com/1', suffix='flv')
        dl.room_title = '正常直播标题'
        config.data['streamers'] = {'kw_up': {'excluded_keywords': ['', '   ']}}
        self.assertTrue(dl.should_record())

        config.data['streamers'] = {'kw_up': {}}
        dl.excluded_keywords = ['重播']
        dl.room_title = '今晚重播回放'
        self.assertFalse(dl.should_record())

    async def test_bilibili_empty_url_info_empty_streams_and_short_segment_penalty(self):
        bili = bilibili_mod.Bililive('bili_up', 'https://live.bilibili.com/99999')
        # parse_stream_url 空 url_info 必须返回 {}，不能返回 {qn: {}}
        self.assertEqual(
            bili.parse_stream_url({'current_qn': 10000, 'base_url': '/a.flv', 'url_info': []}),
            {},
        )
        # 缺少 cdn= 参数时，两个节点不应互相覆盖
        parsed = bili.parse_stream_url({
            'current_qn': 10000,
            'base_url': '/a.flv',
            'url_info': [
                {'host': 'https://h1', 'extra': 'foo=1'},
                {'host': 'https://h2', 'extra': 'foo=2'},
            ],
        })
        self.assertEqual(len(parsed[10000]), 2)

        # aget_stream 遇到空 streams / 空 codec 不抛 IndexError
        bili._Bililive__real_room_id = 99999
        with patch.object(
            bili,
            'get_play_info',
            new=AsyncMock(return_value={'playurl_info': {'playurl': {'stream': []}}}),
        ):
            self.assertEqual(await bili.aget_stream(10000, 'stream', 0), {})

        # hls_fmp4 + bili_anonymous_origin=True 且 playurl.stream 为空时，仍应回退调用 get_master_m3u8
        bili.bili_anonymous_origin = True
        master_fallback = {10000: {'tx': {'url': {'host': 'https://h', 'base_url': '/m.m3u8?', 'extra': 'e'}}}}
        with patch.object(
            bili,
            'get_play_info',
            new=AsyncMock(return_value={'playurl_info': {'playurl': {'stream': []}}, 'all_special_types': []}),
        ), patch.object(
            bili,
            'get_master_m3u8',
            new=AsyncMock(return_value=master_fallback),
        ) as master_mock:
            self.assertEqual(await bili.aget_stream(10000, 'hls_fmp4', 0), master_fallback)
            master_mock.assert_awaited_once()
        bili.bili_anonymous_origin = False

        # 短分段（5 分钟 = 300s，自愈窗口 270s）：运行 280s 不应误升级惩罚，运行 60s 快速断流应升级到 Level 1
        bili.segment_time = '00:05:00'
        bilibili_mod._BILIUP_PENALTY_STATE['99999'] = {'level': 0, 'last_time': time.time() - 280}
        room_json = {
            'code': 0,
            'data': {
                'room_info': {
                    'live_status': 1,
                    'cover': 'c',
                    'title': 't',
                    'room_id': 99999,
                    'uid': 1,
                    'live_start_time': 100,
                    'special_type': 0,
                }
            },
        }
        fake_resp = MagicMock()
        fake_resp.json.return_value = room_json
        fake_resp.raise_for_status = MagicMock()
        stream_ok = {10000: {'tx': {'url': {'host': 'https://h', 'base_url': '/b?', 'extra': 'e'}}}}
        with patch.object(bilibili_mod.wbi, 'sign'), \
                patch.object(bilibili_mod.wbi, 'key', 'test_wbi_key'), \
                patch.object(bilibili_mod.client, 'get', new=AsyncMock(return_value=fake_resp)), \
                patch.object(bili, 'update_wbi', new=AsyncMock()), \
                patch.object(bili, 'check_login_status', new=AsyncMock(return_value=1)), \
                patch.object(bili, 'aget_stream', new=AsyncMock(return_value=stream_ok)):
            self.assertTrue(await bili.acheck_stream(is_check=False))
            self.assertEqual(bilibili_mod._BILIUP_PENALTY_STATE['99999']['level'], 0)

            bilibili_mod._BILIUP_PENALTY_STATE['99999'] = {'level': 0, 'last_time': time.time() - 60}
            self.assertTrue(await bili.acheck_stream(is_check=False))
            self.assertEqual(bilibili_mod._BILIUP_PENALTY_STATE['99999']['level'], 1)

    def test_biliuprs_tags_with_braces_and_missing_url(self):
        up = biliuprs_mod.BiliWeb(
            'p',
            {'name': '主播X', 'format_title': 't'},
            tags=['{streamer}', 'tag{other}'],
        )
        self.assertEqual(up.tags, ['主播X', 'tag{other}'])

    def test_uploaded_webhook_only_removes_files_and_mv_updates_run_paths(self):
        f1 = Path('vid1.mp4')
        f1.write_bytes(b'abc')
        cover = Path('cover1.jpg')
        cover.write_bytes(b'img')
        config.data['streamers'] = {
            'wh_up': {'postprocessor': [{'webhook': 'http://example.test/hook'}]},
            'empty_up': {'postprocessor': []},
            'mv_up': {'postprocessor': [{'mv': 'moved_dir'}, {'run': 'echo ok'}]},
        }
        handler_mod.uploaded(
            'wh_up',
            str(cover),
            [upload_mod.UploadBase.FileInfo(video=str(f1), danmaku=None)],
        )
        self.assertFalse(f1.exists())
        self.assertFalse(cover.exists())

        # 空列表 postprocessor=[] 应保留本地文件不清理
        f_keep = Path('keep_empty.mp4')
        f_keep.write_bytes(b'keep')
        handler_mod.uploaded(
            'empty_up',
            None,
            [upload_mod.UploadBase.FileInfo(video=str(f_keep), danmaku=None)],
        )
        self.assertTrue(f_keep.exists())

        f2 = Path('vid2.mp4')
        f2.write_bytes(b'def')
        captured_inputs = []
        with patch.object(
            handler_mod.subprocess,
            'check_output',
            side_effect=lambda cmd, **kw: (captured_inputs.append(kw['input']), 'ok')[1],
        ):
            handler_mod.uploaded(
                'mv_up',
                None,
                [upload_mod.UploadBase.FileInfo(video=str(f2), danmaku=None)],
            )
        self.assertFalse(f2.exists())
        self.assertTrue((Path('moved_dir') / 'vid2.mp4').exists())
        self.assertIn('moved_dir', captured_inputs[0])

        # mv 目标同名已存在时不得覆盖旧归档
        f2_dup = Path('vid2.mp4')
        f2_dup.write_bytes(b'new_content')
        with patch.object(handler_mod.subprocess, 'check_output', return_value='ok'):
            handler_mod.uploaded(
                'mv_up',
                None,
                [upload_mod.UploadBase.FileInfo(video=str(f2_dup), danmaku=None)],
            )
        self.assertEqual((Path('moved_dir') / 'vid2.mp4').read_bytes(), b'def')

    def test_config_dump_excludes_runtime_keys_and_strips_none_for_toml(self):
        config.data.update({
            'lines': 'AUTO',
            'empty_key': None,
            'file_upload_count': {'a.flv': 1},
            'sync_downloader_map': {'1': {'aid': None}},
            'PluginInfo': object(),
        })
        out = config.dump('dumped.toml')
        self.assertEqual(out, 'dumped.toml')
        content = Path('dumped.toml').read_text(encoding='utf-8')
        self.assertIn('lines = "AUTO"', content)
        self.assertNotIn('file_upload_count', content)
        self.assertNotIn('sync_downloader_map', content)
        self.assertNotIn('empty_key', content)

    def test_db_helpers_null_safe_and_delete_cleans_filelist(self):
        eng = create_engine('sqlite:///:memory:')
        models_mod.BaseModel.metadata.create_all(eng)
        LocalSession = sessionmaker(bind=eng, autocommit=False)
        with LocalSession() as db:
            # 不存在的 row_id 不应抛 AttributeError
            db_mod.update_cover_path(db, 9999, 'c.jpg')
            db_mod.update_room_title(db, 9999, 'title')
            self.assertEqual(db_mod.update_file_list(db, 9999, 'x.flv'), 0)
            self.assertEqual(db_mod.get_file_list(db, 9999), [])

            row_id = db_mod.add_stream_info(db, 's1', 'https://live.bilibili.com/1', time.localtime())
            db_mod.update_file_list(db, row_id, 'seg1.flv')
            self.assertEqual(db_mod.get_file_list(db, row_id), ['seg1.flv'])

            deleted = db_mod.delete_stream_info(db, 's1')
            self.assertEqual(deleted, 1)
            remaining_files = list(db.scalars(select(models_mod.FileList)))
            self.assertEqual(remaining_files, [])


class TestAuditWebFixes(AioHTTPTestCase):
    async def get_application(self):
        return web_mod.create_app(password=None)

    def setUp(self):
        self._orig_cwd = os.getcwd()
        self._tmpdir = tempfile.TemporaryDirectory()
        os.chdir(self._tmpdir.name)
        self._config_snapshot = {
            k: (v if k == 'PluginInfo' else copy.deepcopy(v))
            for k, v in config.data.items()
        }
        self._eng = create_engine('sqlite:///:memory:')
        models_mod.BaseModel.metadata.create_all(self._eng)
        self._TestSession = sessionmaker(bind=self._eng, autocommit=False)
        self._orig_session = web_mod.SessionLocal
        web_mod.SessionLocal = self._TestSession
        super().setUp()

    def tearDown(self):
        super().tearDown()
        web_mod.SessionLocal = self._orig_session
        os.chdir(self._orig_cwd)
        self._tmpdir.cleanup()
        config.data.clear()
        config.data.update(self._config_snapshot)

    async def test_check_similar_remark_exclude_self_and_upload_streamers_404(self):
        config.data['streamers'] = {
            '主播A': {'url': 'https://live.bilibili.com/111'},
        }
        # 不排除自身时会自碰撞
        self.assertEqual(
            web_mod.check_similar_remark({'remark': '主播A2', 'url': 'https://live.bilibili.com/222'}),
            '主播A',
        )
        # 排除原备注后允许同时修改备注和 URL
        self.assertIsNone(
            web_mod.check_similar_remark(
                {'remark': '主播A2', 'url': 'https://live.bilibili.com/222'},
                exclude_remark='主播A',
            )
        )

        # 不存在的 id 返回 404 而非 500
        resp_put = await self.client.put('/v1/upload/streamers', json={'id': 9999, 'template_name': 't', 'tags': ['a']})
        self.assertEqual(resp_put.status, 404)

        resp_post = await self.client.post('/v1/upload/streamers', json={'id': 9999, 'template_name': 't', 'tags': ['a']})
        self.assertEqual(resp_post.status, 404)

    async def test_manual_uploads_preserves_template_uploader_and_case_insensitive_ext(self):
        captured = {}
        done_event = threading.Event()

        def _fake_biliup_uploader(files, params):
            captured['files'] = files
            captured['params'] = params
            done_event.set()

        with patch('biliup.uploader.biliup_uploader', side_effect=_fake_biliup_uploader):
            resp = await self.client.post('/v1/uploads', json={
                'files': ['a.mp4'],
                'params': {'template_name': 'tpl1', 'uploader': 'biliup-rs', 'section_id': 123},
            })
            self.assertEqual(resp.status, 200)
            self.assertTrue(await asyncio.to_thread(done_event.wait, 5.0))
        self.assertEqual(captured['params']['uploader'], 'biliup-rs')
        self.assertEqual(captured['params']['section_id'], 123)

        # 大写扩展名 .MP4 应被 /v1/videos 列出且 /static/ 允许访问
        Path('TEST_UPPER.MP4').write_bytes(b'video')
        resp_v = await self.client.get('/v1/videos')
        self.assertEqual(resp_v.status, 200)
        names = [item['name'] for item in await resp_v.json()]
        self.assertIn('TEST_UPPER.MP4', names)

        resp_static = await self.client.get('/static/TEST_UPPER.MP4')
        self.assertEqual(resp_static.status, 200)
        self.assertEqual(await resp_static.read(), b'video')


if __name__ == '__main__':
    unittest.main()
