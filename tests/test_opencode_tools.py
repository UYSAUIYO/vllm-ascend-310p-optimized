# SPDX-License-Identifier: Apache-2.0
"""OpenCode 回归探针的离线测试。不连接真实服务。"""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from scripts.internal import check_opencode_tools as probe


def event(delta, finish=None):
    return b"data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": finish}]}).encode()


class ToolChecks(unittest.TestCase):
    def test_stream_fragments(self):
        lines = [
            event({"reasoning": "不进入调用参数"}),
            event({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "lookup_marker"}}]}),
            event({"tool_calls": [{"index": 0, "function": {"arguments": '{"box":"bl'}}]}),
            event({"tool_calls": [{"index": 0, "function": {"arguments": 'ue"}'}}]}),
            event({}, "tool_calls"),
            b'data: {"choices":[],"usage":{}}',
            b"data: [DONE]",
        ]
        text, calls, finish = probe.decode_stream(lines)
        self.assertEqual(text, "")
        self.assertEqual(probe.validate_call(calls, finish)["id"], "c1")
        with self.assertRaises(ValueError):
            probe.decode_stream(lines[:-1])
        with self.assertRaises(ValueError):
            probe.decode_stream(lines[:2] + [event({"tool_calls": [{"index": 0, "id": "c2"}]})] + lines[2:])
        with self.assertRaises(ValueError):
            probe.decode_stream([b"data: [DONE]"])

    def test_round_trip(self):
        call = {"type": "function", "id": "c2",
                "function": {"name": "lookup_marker", "arguments": '{"box":"blue"}'}}
        with patch.object(probe, "chat", side_effect=[
                ("OK", [], "stop"), ("", [dict(call, id="c1")], "tool_calls"),
                ("", [call], "tool_calls"), ("683127", [], "stop")]) as mock, redirect_stdout(io.StringIO()):
            probe.check("default")
        last = mock.call_args.args[1]
        self.assertEqual(last[1]["tool_calls"], [call])
        self.assertEqual(last[2], {"role": "tool", "tool_call_id": "c2", "content": "683127"})
        for bad in ([], [call, call], [dict(call, id="")],
                    [dict(call, function={"name": "other", "arguments": "{}"})]):
            with self.assertRaises(ValueError):
                probe.validate_call(bad, "tool_calls")

    def test_http_error_and_text(self):
        with patch.object(probe.http.client, "HTTPConnection") as connection, redirect_stdout(io.StringIO()):
            conn = connection.return_value
            response = conn.getresponse.return_value
            response.status = 400
            with self.assertRaisesRegex(RuntimeError, "HTTP 400"):
                probe.chat("hello", [], True, "default")
            conn.close.assert_called_once()
            data = json.loads(conn.request.call_args.args[2])
            self.assertEqual(data["tool_choice"], "auto")
            self.assertNotIn("chat_template_kwargs", data)
            self.assertTrue(data["stream"])
            response.status = 200
            response.read.return_value = b'{"choices":[{"message":{"content":"<tool_call>"},"finish_reason":"stop"}]}'
            with self.assertRaises(ValueError):
                probe.chat("lookup", [], False, "off")
