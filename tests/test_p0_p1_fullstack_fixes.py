import asyncio
import copy
import datetime
import json
import os
import queue
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from biliup.config import config


class _FakePanicException(BaseException):
    """模拟 PyO3 PanicException（继承自 BaseException 而非 Exception）。"""


class TestP0P1FullstackFixes(unittest.TestCase):
    def setUp(self):
        self._config_snapshot = copy.deepcopy(config.data)

    def tearDown(self):
        config.data.clear()
        config.data.update(self._config_snapshot)

    def test_download_base_start_catches_rust_panic_base_exception(self):
        from biliup.engine.download import DownloadBase

        class _PanickingDownloader(DownloadBase):
            async def acheck_stream(self, is_check=False):
                return True

            def run(self):
                raise _FakePanicException("simulated rust panic")

        dl = _PanickingDownloader("主播A", "https://live.bilibili.com/1", suffix="flv")
        with patch("biliup.engine.download.add_stream_info", return_value=1), \
             patch("biliup.engine.download.update_cover_path"), \
             patch("biliup.engine.download.SessionLocal") as session_cls:
            session_cls.return_value.__enter__.return_value = MagicMock()
            info = dl.start()

        self.assertEqual(info["name"], "主播A")
        self.assertEqual(info["url"], "https://live.bilibili.com/1")

    def test_download_base_start_reraises_keyboard_interrupt(self):
        from biliup.engine.download import DownloadBase

        class _InterruptDownloader(DownloadBase):
            async def acheck_stream(self, is_check=False):
                return True

            def run(self):
                raise KeyboardInterrupt()

        dl = _InterruptDownloader("主播A", "https://live.bilibili.com/1", suffix="flv")
        with patch("biliup.engine.download.add_stream_info", return_value=1), \
             patch("biliup.engine.download.SessionLocal") as session_cls:
            session_cls.return_value.__enter__.return_value = MagicMock()
            with self.assertRaises(KeyboardInterrupt):
                dl.start()

    def test_handler_process_catches_base_exception_and_resets_status(self):
        import biliup.app as app_mod
        import biliup.handler as handler_mod

        url = "https://live.bilibili.com/999"
        config.data["streamers"] = {"主播A": {"url": url}}
        old_plugin_info = app_mod.context.get("PluginInfo")
        fake_plugin_info = SimpleNamespace(url_status={url: 0})
        app_mod.context["PluginInfo"] = fake_plugin_info
        try:
            with patch.object(handler_mod, "biliup_download", side_effect=_FakePanicException("rust panic")):
                events = list(handler_mod.process.__wrapped__("主播A", url))
            self.assertEqual(events, [])
            self.assertEqual(fake_plugin_info.url_status[url], 0)
        finally:
            if old_plugin_info is None:
                app_mod.context.pop("PluginInfo", None)
            else:
                app_mod.context["PluginInfo"] = old_plugin_info

    def test_bili_webup_sync_pads_final_segment_chunks_and_checks_chunk_failures(self):
        from biliup.plugins.bili_webup_sync import BiliBili, Data

        bili = BiliBili(Data())
        q = queue.SimpleQueue()
        q.put(b"abcde")
        q.put(None)

        chunks = [c for c in bili.queue_reader_generator(q, chunk_size=4, max_size=12) if c is not None]
        self.assertEqual(len(chunks), 3)
        self.assertEqual(chunks[0], b"abcd")
        self.assertEqual(chunks[1], b"e\x00\x00\x00")
        self.assertEqual(chunks[2], b"\x00\x00\x00\x00")

        # 任一分片上传返回 None 时，不得请求 UPOS 合并
        q2 = queue.SimpleQueue()
        q2.put(b"12345678")
        q2.put(None)
        fake_session = MagicMock()
        fake_session.post.return_value.json.return_value = {"upload_id": "u1", "OK": 1}
        bili._BiliBili__session = fake_session
        ret_meta = {
            "chunk_size": 4,
            "auth": "tok",
            "endpoint": "//upos.example.com",
            "biz_id": 1,
            "upos_uri": "upos://bucket/video.mkv",
        }
        with patch.object(bili, "upload_chunk_thread", side_effect=[None, {"partNumber": 2, "eTag": "etag"}]):
            res = asyncio.run(bili.upos_stream(q2, "seg.mkv", total_size=8, ret=ret_meta))
        self.assertIsNone(res)
        # 仅发起一次 uploads 初始化 post，不应发起合并 post
        self.assertEqual(fake_session.post.call_count, 1)

    def test_bili_webup_sync_login_does_not_overwrite_cookie_and_submit_falls_back(self):
        from biliup.plugins.bili_webup_sync import BiliBili, Data

        with tempfile.TemporaryDirectory() as tmpdir:
            cookie_file = os.path.join(tmpdir, "cookies.json")
            raw_content = json.dumps({
                "cookie_info": {"cookies": [{"name": "SESSDATA", "value": "s1"}, {"name": "bili_jct", "value": "j1"}]},
                "token_info": {"access_token": "acc", "refresh_token": "ref"},
            })
            with open(cookie_file, "w", encoding="utf-8") as f:
                f.write(raw_content)

            bili = BiliBili(Data())
            with patch.object(bili, "login_by_cookies") as mock_login, \
                 patch.object(bili, "store") as mock_store:
                bili.login("bili.cookie", cookie_file)
            mock_login.assert_called_once()
            mock_store.assert_not_called()

            # submit_api='app' 时自动回退到 web 提交而不是抛异常
            fake_session = MagicMock()
            bili._BiliBili__session = fake_session
            with patch.object(bili, "submit_web", return_value={"code": 0, "data": {"aid": 123}}) as mock_web:
                res = bili.submit(submit_api="app", edit=False, videos=Data(title="t"))
            self.assertEqual(res["code"], 0)
            mock_web.assert_called_once()

            # submit_client 必须使用 https:// 发送 access_key，不得明文 HTTP
            bili.access_token = "tok123"
            fake_session.post.return_value.json.return_value = {"code": 0}
            bili.submit_client({"title": "t"}, edit=False)
            self.assertTrue(fake_session.post.call_args.args[0].startswith("https://member.bilibili.com/x/vu/client/add"))
            bili.submit_client({"title": "t"}, edit=True)
            self.assertTrue(fake_session.post.call_args.args[0].startswith("https://member.bilibili.com/x/vu/client/edit"))

    def test_biliuprs_maps_alia_upload_line(self):
        import biliup.plugins.biliuprs as biliuprs_mod

        fake_conn = MagicMock()
        fake_upload_line = SimpleNamespace(
            Bda="BDA", Bda2="BDA2", Qn="QN", Tx="TX", Txa="TXA", Bldsa="BLDSA", Alia="ALIA"
        )
        with patch.object(biliuprs_mod.stream_gears, "UploadLine", fake_upload_line), \
             patch.object(biliuprs_mod.stream_gears, "upload") as mock_upload:
            biliuprs_mod.stream_gears_upload(fake_conn, "alia", video_path=["a.flv"])
        mock_upload.assert_called_once()
        self.assertEqual(mock_upload.call_args.kwargs.get("line"), "ALIA")

    def test_bili_webup_forwards_template_fields_live_cover_and_dtime(self):
        from biliup.engine.upload import UploadBase
        from biliup.plugins import bili_webup as webup_mod
        from biliup.plugins.bili_webup import BiliWeb, BiliBili, Data

        data = {
            "name": "主播A",
            "url": "https://live.bilibili.com/1",
            "format_title": "标题",
            "live_cover_path": "cover/live.jpg",
            "extra_fields": json.dumps({"custom_k": "v", "title": "不应覆盖", "videos": []}),
        }
        up = BiliWeb(
            principal="主播A",
            data=data,
            copyright=2,
            copyright_source="自定义来源",
            dtime=9000,  # 2.5 小时，应保留而不被 4 小时阈值清空
            dolby=1,
            hires=1,
            no_reprint=1,
            charging_pay=1,
            is_only_self=1,
            submit_api="app",  # 应自动回退到 web 提交
        )
        self.assertEqual(up.cover_path, "cover/live.jpg")
        self.assertEqual(up.copyright_source, "自定义来源")

        captured = {}

        class _FakeBiliBili(BiliBili):
            def __init__(self, video):
                super().__init__(video)
                captured["video"] = video
                captured["instance"] = self

            def login(self, persistence_path, user_cookie):
                pass

            def upload_file(self, filepath, lines="AUTO", tasks=3):
                return {"filename": "f1", "title": "part1", "desc": ""}

            def cover_up(self, img):
                captured["cover_img"] = img
                return "http://i0.hdslb.com/cover.jpg"

            def submit_web(self):
                captured["payload"] = self._build_submit_payload()
                return {"code": 0, "data": {"aid": 123}}

        with patch.object(webup_mod, "BiliBili", _FakeBiliBili):
            # mock geetest pre-check inside real BiliBili.submit
            with patch.object(_FakeBiliBili, "_BiliBili__session", create=True):
                fake_sess = MagicMock()
                def _init_with_sess(orig_init):
                    def _wrapped(self, video):
                        orig_init(self, video)
                        self._BiliBili__session = fake_sess
                    return _wrapped
                _FakeBiliBili.__init__ = _init_with_sess(_FakeBiliBili.__init__)
                up.upload([UploadBase.FileInfo(video="v.flv", danmaku=None)])

        payload = captured["payload"]
        self.assertEqual(captured["cover_img"], "cover/live.jpg")
        self.assertEqual(payload["source"], "自定义来源")
        self.assertIsNotNone(payload["dtime"])
        self.assertEqual(payload["dolby"], 1)
        self.assertEqual(payload["lossless_music"], 1)
        self.assertEqual(payload["no_reprint"], 1)
        self.assertEqual(payload["charging_pay"], 1)
        self.assertEqual(payload["is_only_self"], 1)
        self.assertEqual(payload["custom_k"], "v")
        # extra_fields 不得覆盖标准投稿字段
        self.assertEqual(payload["title"], "标题")
        self.assertEqual(len(payload["videos"]), 1)
        self.assertNotIn("extra_fields", payload)

    def test_uploader_resolves_renamed_streamer_by_url_fallback_and_rejects_deleted(self):
        import biliup.uploader as uploader_mod

        url = "https://live.bilibili.com/54321"
        config.data["streamers"] = {
            "新备注": {
                "url": url,
                "title": "{title}-{streamer}",
                "uploader": "Noop",
            }
        }
        data, ctx = uploader_mod.fmt_title_and_desc({
            "name": "旧备注",
            "url": url,
            "title": "直播标题",
        })
        self.assertEqual(data["format_title"], "直播标题-旧备注")
        self.assertEqual(ctx["uploader"], "Noop")

        # 若主播已被彻底删除（备注和 url 均不存在），不得静默回退到全局配置投稿
        with self.assertRaises(KeyError):
            uploader_mod.fmt_title_and_desc({
                "name": "已删除主播",
                "url": "https://live.bilibili.com/99999",
                "title": "标题",
            })

    def test_naive_timerange_compares_in_local_time_and_respects_renamed_url(self):
        import biliup.common.util as util_mod
        import biliup.engine.download as dl_mod

        fixed_tz = datetime.timezone(datetime.timedelta(hours=8))
        fixed_now = datetime.datetime(2026, 5, 1, 10, 0, 0, tzinfo=fixed_tz)

        class _FixedDateTime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is not None:
                    return fixed_now.astimezone(tz)
                return fixed_now.replace(tzinfo=None)

        tr_inside = json.dumps(["2026-05-01T09:55:00", "2026-05-01T10:10:00"])
        tr_outside = json.dumps(["2026-05-01T12:00:00", "2026-05-01T13:00:00"])
        config.data["streamers"] = {
            "主播本地": {"url": "https://live.bilibili.com/100", "time_range": tr_inside},
            "改名后主播": {"url": "https://live.bilibili.com/200", "time_range": tr_outside},
        }
        with patch.object(util_mod, "datetime", _FixedDateTime), \
             patch.object(dl_mod, "datetime", _FixedDateTime):
            self.assertTrue(util_mod.check_timerange("主播本地"))
            # 改名后按旧备注 + url 查询仍应遵守新配置的 time_range，不越界录制
            self.assertFalse(util_mod.check_timerange("改名前旧备注", url="https://live.bilibili.com/200"))
            dur = dl_mod.get_duration("01:00:00", tr_inside)
            self.assertEqual(dur, "00:10:00")

    def test_windows_reload_shuts_down_logging_and_closes_fds(self):
        import biliup.common.reload as reload_mod

        with patch.object(reload_mod.sys, "platform", "win32"), \
             patch.object(reload_mod.sys, "argv", ["biliup"]), \
             patch.object(reload_mod, "_cleanup_own_pidfile"), \
             patch.object(reload_mod.logging, "shutdown") as mock_shutdown, \
             patch.object(reload_mod.subprocess, "Popen") as mock_popen:
            reload_mod._restart_process()

        mock_shutdown.assert_called_once()
        mock_popen.assert_called_once()
        self.assertTrue(mock_popen.call_args.kwargs.get("close_fds"))

    def test_web_static_token_ttl_and_root_cookie_path_allowed(self):
        import biliup.web as web_mod

        self.assertGreaterEqual(web_mod.STATIC_TOKEN_TTL_SECONDS, 86400)
        self.assertTrue(web_mod._validate_cookie_file_path("/root/biliup/cookies.json"))
        self.assertFalse(web_mod._validate_cookie_file_path("/etc/shadow.json"))

    def test_cancellable_qr_login_terminates_process_on_cancel(self):
        import biliup.web as web_mod

        class _FakeConn:
            def __init__(self):
                self.closed = False

            def poll(self, timeout=0):
                time.sleep(min(timeout, 0.05))
                return False

            def close(self):
                self.closed = True

        class _FakeProc:
            def __init__(self):
                self.terminated = False
                self.joined = False
                self.alive = True
                self.exitcode = None

            def start(self):
                pass

            def is_alive(self):
                return self.alive

            def terminate(self):
                self.terminated = True
                self.alive = False

            def join(self, timeout=None):
                self.joined = True

        fake_parent = _FakeConn()
        fake_child = _FakeConn()
        fake_proc = _FakeProc()
        fake_ctx = MagicMock()
        fake_ctx.Pipe.return_value = (fake_parent, fake_child)
        fake_ctx.Process.return_value = fake_proc

        async def _run():
            with patch.object(web_mod.multiprocessing, "get_context", return_value=fake_ctx):
                task = asyncio.create_task(web_mod._run_qrcode_login("{}", timeout=30.0))
                await asyncio.sleep(0.08)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        asyncio.run(_run())
        self.assertTrue(fake_proc.terminated)
        self.assertTrue(fake_proc.joined)
        self.assertTrue(fake_parent.closed)
        self.assertNotIn(fake_proc, web_mod._active_qr_procs)

        # 验证断开客户端连接时也能主动取消并终止子进程，且目标位于独立 import-safe 模块
        self.assertEqual(web_mod.qr_login_worker.__module__, "biliup.common.qr_worker")
        fake_proc2 = _FakeProc()
        fake_parent2 = _FakeConn()
        fake_child2 = _FakeConn()
        fake_ctx2 = MagicMock()
        fake_ctx2.Pipe.return_value = (fake_parent2, fake_child2)
        fake_ctx2.Process.return_value = fake_proc2

        class _ClosingTransport:
            def __init__(self):
                self.calls = 0

            def is_closing(self):
                self.calls += 1
                return self.calls >= 2

        fake_req = SimpleNamespace(transport=_ClosingTransport())

        async def _run_disconnect():
            with patch.object(web_mod.multiprocessing, "get_context", return_value=fake_ctx2):
                with self.assertRaises(asyncio.CancelledError):
                    await web_mod._run_qrcode_login("{}", timeout=30.0, request=fake_req)

        asyncio.run(_run_disconnect())
        self.assertTrue(fake_proc2.terminated)
        self.assertTrue(fake_proc2.joined)
        self.assertNotIn(fake_proc2, web_mod._active_qr_procs)


if __name__ == "__main__":
    unittest.main()
