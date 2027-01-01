# SPDX-License-Identifier: Apache-2.0
"""用 OpenAI 兼容接口验证 Qwen4 的自动工具选择。只访问本机，不运行模型生成的命令。"""
import argparse
import http.client
import json
import time


TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_marker",
        "description": "返回指定箱子的内部校验码。需要查询校验码时必须使用此工具。",
        "parameters": {
            "type": "object",
            "properties": {"box": {"type": "string", "description": "箱子的名称，例如 blue"}},
            "required": ["box"],
        },
    },
}


def decode_stream(lines):
    """拼合拆分的工具名、参数、调用 ID 和正文。忽略思考片段和末尾用量。"""
    text, calls, finish = [], {}, None
    for line in lines:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            if finish is None:
                raise ValueError("流中缺少结束原因")
            return "".join(text), [calls[i] for i in sorted(calls)], finish
        event = json.loads(data)
        if "error" in event:
            raise ValueError("流式响应报告错误")
        for choice in event.get("choices", []):
            finish = choice.get("finish_reason") or finish
            delta = choice.get("delta") or {}
            text.append(delta.get("content") or "")
            for item in delta.get("tool_calls") or []:
                call = calls.setdefault(item["index"], dict(
                    id="", type="function", function=dict(name="", arguments="")))
                if item.get("id"):
                    if call["id"] and item["id"] != call["id"]:
                        raise ValueError("同一个工具的调用 ID 在流中发生变化")
                    call["id"] = item["id"]
                for key in ("name", "arguments"):
                    call["function"][key] += (item.get("function") or {}).get(key) or ""
    raise ValueError("响应未完整结束")


def chat(label, messages, stream, mode):
    body = dict(model="qwen4", messages=messages, stream=stream, tools=[TOOL],
                tool_choice="auto", temperature=0, max_tokens=768)
    if mode != "default":
        body["chat_template_kwargs"] = {"reasoning_effort": mode}
    conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=360)
    start = time.monotonic()
    try:
        conn.request("POST", "/v1/chat/completions", json.dumps(body).encode(),
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            raise RuntimeError(f"{label} 返回 HTTP {resp.status}")
        if stream:
            content, calls, finish = decode_stream(resp)
        else:
            choice, = json.loads(resp.read())["choices"]
            message = choice["message"]
            content, calls = message.get("content") or "", message.get("tool_calls") or []
            finish = choice.get("finish_reason")
        print(json.dumps(dict(case=label, status=resp.status, stream=stream, mode=mode,
                              calls=len(calls), finish=finish, chars=len(content),
                              seconds=round(time.monotonic() - start, 2))), flush=True)
        if any(tag in content for tag in ("<tool_call>", "<function=", "<think>", "</think>")):
            raise ValueError("正文中出现未解析的控制标记")
        return content.strip(), calls, finish
    finally:
        conn.close()


def validate_call(calls, finish):
    if finish != "tool_calls" or len(calls) != 1:
        raise ValueError("应当返回一次结构化工具调用")
    call = calls[0]
    func = call["function"]
    if (not call.get("id") or call["type"] != "function" or func["name"] != "lookup_marker"
            or json.loads(func["arguments"]) != {"box": "blue"}):
        raise ValueError("工具名称、参数或调用 ID 不符")
    return call


def check(mode):
    greeting = [{"role": "user", "content": "hi，请只回复 OK，不要调用工具。"}]
    text, calls, finish = chat("greeting", greeting, True, mode)
    if not text or calls or finish != "stop":
        raise ValueError("普通问候未能返回正文")
    prompt = [{"role": "user", "content": "请调用 lookup_marker 查询 blue 箱子的内部校验码。"
               "必须用工具取得数据。收到结果后只回答六位校验码。"}]
    for stream in (False, True):
        text, calls, finish = chat("lookup", prompt, stream, mode)
        call = validate_call(calls, finish)
    # 只回填预先写好的测试数据，不根据模型的工具调用执行任何操作。
    reply = prompt + [
        {"role": "assistant", "content": text or None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": call["id"], "content": "683127"},
    ]
    text, calls, finish = chat("result", reply, True, mode)
    if calls or finish != "stop" or text != "683127":
        raise ValueError("工具结果没有正确回传")
    print("PASS", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("default", "off", "low"), default="default")
    check(parser.parse_args().mode)
