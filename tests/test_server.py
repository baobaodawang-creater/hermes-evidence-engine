from __future__ import annotations

import gc
import io
import os
import tempfile
import threading
import time
import unittest
import weakref
from unittest.mock import patch

from mcp_server import server


def _frame(body: bytes) -> bytes:
    return b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body


class McpFramingTests(unittest.TestCase):
    """The transport layer must survive malformed frames without crashing the
    process or hanging, and must not mistake an empty/zero frame for EOF."""

    def test_valid_frame_decodes(self) -> None:
        msg = server.read_message(io.BytesIO(_frame(b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}')))
        self.assertIsInstance(msg, dict)
        self.assertEqual(msg["method"], "tools/list")

    def test_newline_json_frame_decodes_and_selects_newline_response(self) -> None:
        server._OUTPUT_FRAMING = "content-length"
        msg = server.read_message(io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n'))

        self.assertIsInstance(msg, dict)
        self.assertEqual(msg["method"], "initialize")
        self.assertEqual(server._OUTPUT_FRAMING, "newline")

    def test_multiple_newline_json_frames_are_preserved(self) -> None:
        stream = io.BytesIO(
            b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n'
            b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n'
        )

        first = server.read_message(stream)
        second = server.read_message(stream)

        self.assertEqual(first["method"], "initialize")
        self.assertEqual(second["method"], "tools/list")

    def test_response_encoder_matches_negotiated_framing(self) -> None:
        payload = {"jsonrpc": "2.0", "id": 1, "result": {}}
        raw = b'{"jsonrpc": "2.0", "id": 1, "result": {}}'

        self.assertEqual(server._encode_message(payload, "newline"), raw + b"\n")
        self.assertEqual(
            server._encode_message(payload, "content-length"),
            b"Content-Length: 41\r\n\r\n" + raw,
        )

    def test_initialize_echoes_client_protocol_version(self) -> None:
        response = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            }
        )

        self.assertEqual(response["result"]["protocolVersion"], "2025-11-25")

    def test_valid_complete_frame_on_real_pipe_decodes_without_timeout(self) -> None:
        # MCP clients commonly write header + body in one pipe write and keep
        # stdin open. The server must consume the already-buffered body instead
        # of waiting for a second fd-readable event.
        r_fd, w_fd = os.pipe()
        reader = os.fdopen(r_fd, "rb")
        try:
            os.write(w_fd, _frame(b'{"jsonrpc":"2.0","id":1,"method":"initialize"}'))
            with patch.dict(os.environ, {"HERMES_MCP_READ_TIMEOUT": "0.3"}):
                result: dict[str, object] = {}

                def run():
                    result["msg"] = server.read_message(reader)

                t = threading.Thread(target=run)
                t.start()
                t.join(timeout=3.0)
                self.assertFalse(t.is_alive(), "read_message timed out on a complete frame")
                self.assertIsInstance(result["msg"], dict)
                self.assertEqual(result["msg"]["method"], "initialize")
        finally:
            reader.close()
            os.close(w_fd)

    def test_multiple_frames_in_one_pipe_write_are_preserved(self) -> None:
        r_fd, w_fd = os.pipe()
        reader = os.fdopen(r_fd, "rb")
        try:
            os.write(
                w_fd,
                _frame(b'{"jsonrpc":"2.0","id":1,"method":"initialize"}')
                + _frame(b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}'),
            )
            with patch.dict(os.environ, {"HERMES_MCP_READ_TIMEOUT": "0.3"}):
                first = server.read_message(reader)
                second = server.read_message(reader)
            self.assertEqual(first["method"], "initialize")
            self.assertEqual(second["method"], "tools/list")
        finally:
            reader.close()
            os.close(w_fd)

    def test_idle_between_frames_does_not_close_transport(self) -> None:
        r_fd, w_fd = os.pipe()
        reader = os.fdopen(r_fd, "rb")
        try:
            os.write(w_fd, _frame(b'{"jsonrpc":"2.0","id":1,"method":"initialize"}'))
            with patch.dict(os.environ, {"HERMES_MCP_READ_TIMEOUT": "0.05"}):
                first = server.read_message(reader)
                self.assertEqual(first["method"], "initialize")

                result: dict[str, object] = {}

                def run():
                    result["msg"] = server.read_message(reader)

                t = threading.Thread(target=run)
                t.start()
                time.sleep(0.15)  # exceed the partial-frame timeout threefold
                self.assertTrue(t.is_alive(), "idle MCP transport was mistaken for EOF")

                os.write(w_fd, _frame(b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}'))
                t.join(timeout=3.0)
                self.assertFalse(t.is_alive())
                self.assertEqual(result["msg"]["method"], "tools/list")
        finally:
            reader.close()
            os.close(w_fd)

    def test_closed_stream_buffer_registry_entry_is_released(self) -> None:
        server._STREAM_BUFFERS.clear()
        reader = io.BytesIO(_frame(b'{"jsonrpc":"2.0","id":1,"method":"initialize"}'))
        self.assertIsInstance(server.read_message(reader), dict)
        self.assertEqual(len(server._STREAM_BUFFERS), 1)
        reader_ref = weakref.ref(reader)

        del reader
        gc.collect()

        self.assertIsNone(reader_ref())
        self.assertEqual(len(server._STREAM_BUFFERS), 0)

    def test_bad_content_length_is_skipped_not_crash(self) -> None:
        msg = server.read_message(io.BytesIO(b"Content-Length: not-a-number\r\n\r\n{}"))
        self.assertIs(msg, server._SKIP)

    def test_missing_content_length_is_skipped(self) -> None:
        msg = server.read_message(io.BytesIO(b"X-Other: 1\r\n\r\n{}"))
        self.assertIs(msg, server._SKIP)

    def test_zero_length_frame_is_skipped_not_eof(self) -> None:
        msg = server.read_message(io.BytesIO(b"Content-Length: 0\r\n\r\n"))
        self.assertIs(msg, server._SKIP)

    def test_invalid_json_body_is_skipped_not_crash(self) -> None:
        msg = server.read_message(io.BytesIO(_frame(b"this is not json")))
        self.assertIs(msg, server._SKIP)

    def test_truncated_body_returns_eof_without_hanging(self) -> None:
        # Content-Length says 1000 but only a few bytes are present. Must not block.
        with patch.dict(os.environ, {"HERMES_MCP_READ_TIMEOUT": "0.2"}):
            msg = server.read_message(io.BytesIO(b"Content-Length: 1000\r\n\r\n{\"id\":1}"))
        self.assertIs(msg, server._EOF)

    def test_empty_stream_is_eof(self) -> None:
        self.assertIs(server.read_message(io.BytesIO(b"")), server._EOF)

    def test_truncated_body_on_real_pipe_does_not_block(self) -> None:
        # A real OS pipe (BufferedReader, has a fileno) exercises the select path.
        # Writer sends a header claiming 1000 bytes but only a few body bytes,
        # then stalls forever. read_message must return _EOF within the timeout,
        # not block on read(). (pytest --timeout backstops a true hang.)
        r_fd, w_fd = os.pipe()
        reader = os.fdopen(r_fd, "rb")
        try:
            os.write(w_fd, b"Content-Length: 1000\r\n\r\n{\"id\":1}")  # body truncated, never completed
            with patch.dict(os.environ, {"HERMES_MCP_READ_TIMEOUT": "0.3"}):
                result: dict[str, object] = {}

                def run():
                    result["msg"] = server.read_message(reader)

                t = threading.Thread(target=run)
                t.start()
                t.join(timeout=3.0)
                self.assertFalse(t.is_alive(), "read_message blocked on a truncated frame")
                self.assertIs(result["msg"], server._EOF)
        finally:
            reader.close()
            os.close(w_fd)


class McpClampTests(unittest.TestCase):
    def test_provider_search_max_results_is_clamped(self) -> None:
        captured: dict[str, int] = {}

        def fake_search(query, max_results, allow_network):
            captured["max_results"] = max_results
            return []

        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HERMES_ROOT": tmp}):
                with patch("mcp_server.server.search_local_searxng", side_effect=fake_search):
                    server.call_tool(
                        "hermes.provider_search_queue",
                        {"project": "demo", "query": "x", "max_results": 999, "allow_network": True},
                    )
                    self.assertEqual(captured["max_results"], 20)  # upper clamp

                    server.call_tool(
                        "hermes.provider_search_queue",
                        {"project": "demo", "query": "x", "max_results": 0, "allow_network": True},
                    )
                    self.assertEqual(captured["max_results"], 1)  # lower clamp

                    server.call_tool(
                        "hermes.provider_search_queue",
                        {"project": "demo", "query": "x", "max_results": "bad", "allow_network": True},
                    )
                    self.assertEqual(captured["max_results"], 10)  # non-numeric -> default


if __name__ == "__main__":
    unittest.main()
