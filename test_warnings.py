"""Local quota, confirmed cursor and macOS delivery warning tests. No real sends."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch
from tempfile import TemporaryDirectory

from weixin_ilink_client.errors import ApiError
from service import MAX_REPLIES, MacWarnings, Queue, Sender, Service


class Warnings(IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue = Queue(Path(self.tmp.name), "test-owner")
        self.addCleanup(self.queue.close)
        self.service = Service(self.queue)
        self.client = SimpleNamespace(send_media=AsyncMock(), send_text=AsyncMock())
        self.notify = AsyncMock()
        mock = patch("service.mac_warnings.notify", self.notify)
        mock.start()
        self.addCleanup(mock.stop)

    def seed(self, count=12):
        d = self.queue.base / "job-test"
        d.mkdir()
        items = []
        for n in range(count):
            name = f"{n + 1}.jpg"
            (d / name).write_bytes(bytes([n + 1]))
            items.append(("image", name))
        self.queue.save(
            d, items, {1: ("抖音", ["https://mock.invalid/?token=private"])}
        )

    def sender(self):
        return Sender(self.client, "test-owner", "private-context")

    async def test_normal_pagination_is_quiet(self):
        self.seed()
        sender = self.sender()
        await self.service.handle("继续", sender)
        self.assertEqual(sender.count, 9)
        self.assertEqual(self.queue.current()[2], 8)
        self.assertIn("继续", self.client.send_text.call_args.args[1])
        self.notify.assert_not_awaited()

    async def test_rejected_media_resumes_at_first_unsent(self):
        self.seed(5)
        self.client.send_media.side_effect = [
            None,
            None,
            ApiError(-2, "sendmessage", "private"),
        ]
        with self.assertRaises(ApiError):
            await self.service.handle("继续", self.sender())
        self.notify.assert_awaited_once_with("refused", "next")
        self.assertEqual(self.queue.current()[2], 2)
        self.client.send_text.assert_not_awaited()
        self.client.send_media.reset_mock(side_effect=True)
        await self.service.handle("继续", self.sender())
        self.assertEqual(
            [call.args[1] for call in self.client.send_media.await_args_list],
            [bytes([i]) for i in (3, 4, 5)],
        )

    async def test_refused_hint_does_not_repeat_images(self):
        self.seed()
        self.client.send_text.side_effect = ApiError(-2, "sendmessage")
        with self.assertRaises(ApiError):
            await self.service.handle("继续", self.sender())
        self.assertEqual(self.queue.current()[2], 8)
        self.assertEqual(self.client.send_text.await_count, 1)
        self.notify.assert_awaited_once_with("refused", "next")

    async def test_block_local_tenth_reply(self):
        sender = self.sender()
        sender.count = MAX_REPLIES
        with self.assertRaisesRegex(RuntimeError, "budget"):
            await sender.send("text", "private")
        self.client.send_text.assert_not_awaited()
        self.notify.assert_awaited_once_with("budget", "retry")

    async def test_command_specific_recovery(self):
        self.seed(2)
        self.client.send_media.side_effect = ApiError(-2, "sendmessage")
        self.client.send_text.side_effect = ApiError(-2, "sendmessage")

        async def fake_motion(platform, urls, dest):
            dest.write_bytes(b"silent")
            return True

        with patch("service.live_video", fake_motion):
            for action, expected in [
                ("实况", "live"),
                ("实况 1", "retry"),
                ("打包", "zip"),
                ("音频", "audio"),
                ("帮助", "retry"),
            ]:
                self.notify.reset_mock()
                with self.assertRaises(ApiError):
                    await self.service.handle(action, self.sender())
                self.notify.assert_awaited_once_with("refused", expected)
        self.assertEqual(self.queue.live_pos, 0)
        self.assertEqual(self.queue.current()[2], 0)

    async def test_unrelated_errors_dont_warn(self):
        for e in (ApiError(-14, "sendmessage"), ApiError(-2, "getuploadurl")):
            self.client.send_text.side_effect = e
            with self.assertRaises(ApiError):
                await self.sender().send("text", "private")
        self.notify.assert_not_awaited()

    async def test_native_notice_only_uses_codes_and_is_throttled(self):
        notices = MacWarnings()
        proc = SimpleNamespace(
            returncode=0, communicate=AsyncMock(return_value=(b"delivered\n", b""))
        )
        with (
            patch("service.sys.platform", "darwin"),
            patch("service.asyncio.create_subprocess_exec", return_value=proc) as run,
        ):
            await notices.notify("refused", "next")
            await notices.notify("refused", "next")
            self.assertEqual(run.await_count, 1)
            self.assertEqual(
                run.call_args.args, (str(notices.helper), "refused", "next")
            )
            notices.next_allowed = 0
            await notices.notify("budget", "zip")
            self.assertEqual(run.await_count, 2)

    async def test_notifier_failure_keeps_wechat_error_and_queue(self):
        self.seed(2)
        self.client.send_media.side_effect = ApiError(-2, "sendmessage")
        with (
            patch("service.mac_warnings", MacWarnings()),
            patch("service.sys.platform", "darwin"),
            patch(
                "service.asyncio.create_subprocess_exec", side_effect=FileNotFoundError
            ),
        ):
            with self.assertRaises(ApiError) as error:
                await self.service.handle("继续", self.sender())
        self.assertEqual(error.exception.code, -2)
        self.assertEqual(self.queue.current()[2], 0)

    async def test_timeout_cleans_up(self):
        proc = SimpleNamespace(
            returncode=None,
            communicate=AsyncMock(side_effect=asyncio.TimeoutError),
            kill=Mock(),
            wait=AsyncMock(),
        )
        with (
            patch("service.sys.platform", "darwin"),
            patch("service.asyncio.create_subprocess_exec", return_value=proc),
        ):
            await MacWarnings().notify("refused", "next")
            proc.kill.assert_called_once()
            proc.wait.assert_awaited_once()
