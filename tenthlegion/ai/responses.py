# SPDX-License-Identifier: MIT
"""OpenAI's own Responses API spoken from, and back into, chat/completions terms, so builtin.py keeps one loop.

api.openai.com refuses function tools on chat/completions for its reasoning models (400, seen with a real key
2026-12-16). Nothing is stored at OpenAI: reasoning comes back encrypted and is returned only inside the same turn.
"""
from __future__ import annotations

import json

from . import catalog


def used(route) -> bool:
    """Only the provider's own address: a compatible address the user typed speaks chat/completions."""
    spec = catalog.PROVIDERS.get(route.provider) or {}
    return spec.get("api") == "responses" and route.base_url == spec["openai_url"].rstrip("/")


def _parts(content):
    if isinstance(content, str):
        return content
    return [{"type": "input_image", "image_url": p["image_url"]["url"]} if p["type"] == "image_url"
            else {"type": "input_text", "text": p["text"]} for p in content or []]


def body(chat: dict, stream: bool) -> dict:
    items, system = [], []
    for m in chat["messages"]:
        if m["role"] == "system":
            system.append(m["content"])
        elif m["role"] == "tool":
            items.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": m["content"]})
        else:
            items += m.get("reasoning_items") or []
            if m.get("content"):
                items.append({"role": m["role"], "content": _parts(m["content"])})
            items += [{"type": "function_call", "call_id": t["id"], "name": t["function"]["name"], "arguments": t["function"]["arguments"]}
                      for t in m.get("tool_calls") or []]
    out = {"model": chat["model"], "input": items, "store": False, "stream": stream}
    if "reasoning" in chat:
        out["reasoning"] = chat["reasoning"]
    if any(system):
        out["instructions"] = "\n\n".join(x for x in system if x)
    if chat.get("tools"):
        out["tools"] = [{"type": "function", "strict": False, **t["function"]} for t in chat["tools"]]
        out["include"] = ["reasoning.encrypted_content"]
    return out


def text(reply: dict) -> str:
    return "".join(p.get("text") or "" for i in reply.get("output") or [] if i.get("type") == "message" for p in i.get("content") or [])


def chunks(events):
    """Streamed Responses events as chat/completions chunks."""
    delta = lambda **d: {"choices": [{"delta": d}]}       # noqa: E731
    for ev in events:
        kind, item = ev.get("type") or "", ev.get("item") or {}
        if kind == "response.created":                    # the service did begin to answer, whatever becomes of it
            yield delta()
        elif kind in ("response.output_text.delta", "response.refusal.delta"):
            yield delta(content=ev.get("delta") or "")
        elif kind == "response.output_item.done" and item.get("type") == "function_call":
            yield delta(tool_calls=[{"index": ev.get("output_index", 0), "id": item["call_id"],
                                     "function": {"name": item["name"], "arguments": item.get("arguments") or "{}"}}])
        elif kind == "response.output_item.done" and item.get("type") == "reasoning" and item.get("encrypted_content"):
            yield delta(reasoning_items=[{k: item[k] for k in ("type", "summary", "encrypted_content") if k in item}])
        elif kind in ("response.completed", "response.incomplete"):
            use = (ev.get("response") or {}).get("usage") or {}
            yield {"usage": {"prompt_tokens": use.get("input_tokens"), "completion_tokens": use.get("output_tokens")},
                   "choices": [{"delta": {}, "finish_reason": "stop" if kind.endswith("completed") else "length"}]}
        elif kind == "response.failed":
            yield {"error": (ev.get("response") or {}).get("error") or {"message": "the model run failed"}}
        elif kind == "error":
            yield {"error": ev.get("error") or {"message": ev.get("message") or "unknown error"}}
