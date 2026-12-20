"""Regression tests for slow indexing and disposable server shutdown."""
import io
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import support


class IndexWaitTests(unittest.TestCase):
    def setUp(self):
        self.api = support.Client(0)
        self.api.request = Mock(return_value={"semantic": True})
        self.media = {"video": True, "index": {"semantic": "pending"}}
        self.node = {"id": 7, "media": self.media, "index": "pending"}
        self.snapshot = {"nodes": [self.node], "background": {"pending": {"semantic": 1}}}
        self.api.state = Mock(return_value=self.snapshot)
        self.elapsed = 0

    def tick(self, delay):
        self.elapsed += 10

    def wait(self, kind):
        with patch.object(support, "time") as clock:
            clock.monotonic.side_effect = lambda: self.elapsed
            clock.sleep.side_effect = self.tick
            return self.api.wait_index(7, kind)

    def test_video_model_can_complete_after_the_short_index_deadline(self):
        def state():
            if self.elapsed >= 40:
                self.media["index"]["semantic"] = "ready"
            return self.snapshot

        self.api.state.side_effect = state
        self.assertIs(self.wait("semantic"), self.node)

    def test_pending_timeout_identifies_the_node_and_index(self):
        with self.assertRaisesRegex(AssertionError, "索引超时.*7.*semantic.*pending"):
            self.wait("semantic")
        self.assertEqual(self.elapsed, 180)
        self.elapsed = 0
        self.node.pop("media")
        with self.assertRaisesRegex(AssertionError, "索引超时"):
            self.wait(None)
        self.assertEqual(self.elapsed, 30)

    def test_model_error_and_missing_model_do_not_wait_out_the_deadline(self):
        self.api.request.return_value = {"semantic": False}
        with self.assertRaisesRegex(AssertionError, "模型"):
            self.wait("semantic")
        self.media.update(index={"semantic": "error"}, errors={"semantic": "推理失败"})
        with self.assertRaisesRegex(AssertionError, "推理失败"):
            self.wait("semantic")
        self.assertEqual(self.elapsed, 0)


class ServerShutdownTests(unittest.TestCase):
    def setUp(self):
        self.proc = Mock(stdout=io.BytesIO(b"http://127.0.0.1:3210\n"))
        self.proc.wait.return_value = 0
        self.proc.poll.side_effect = lambda: 0 if self.proc.wait.called else None
        start = patch.object(support.subprocess, "Popen", return_value=self.proc)
        start.start()
        self.addCleanup(start.stop)
        stop = patch.object(support.Client, "request")
        self.stop = stop.start()
        self.addCleanup(stop.stop)

    def test_failed_test_still_requests_shutdown_and_waits_for_workers(self):
        with self.assertRaisesRegex(AssertionError, "索引超时"), support.server(Path("test")):
            raise AssertionError("索引超时")
        self.stop.assert_called_once_with("/api/stop", b"")
        self.proc.wait.assert_called_once()
        self.proc.kill.assert_not_called()
        self.assertTrue(self.proc.stdout.closed)

    def test_shutdown_failure_preserves_the_original_error_and_reaps_server(self):
        self.stop.side_effect = ConnectionError("无法停机")
        with self.assertRaisesRegex(AssertionError, "原始错误"), support.server(Path("test")):
            raise AssertionError("原始错误")
        self.stop.assert_called_once()
        self.proc.kill.assert_called_once()
        self.proc.wait.assert_called_once()
        self.assertTrue(self.proc.stdout.closed)

    def test_shutdown_failure_still_fails_an_otherwise_successful_test(self):
        self.stop.side_effect = ConnectionError("无法停机")
        with self.assertRaisesRegex(ConnectionError, "无法停机"), support.server(Path("test")):
            pass
