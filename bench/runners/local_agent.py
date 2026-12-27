#!/usr/bin/env python3
"""A minimal reference agent for open models: one `bash` tool, a loop, a final summary.

Talks to any OpenAI-compatible chat endpoint: Ollama (default, http://localhost:11434/v1), llama.cpp
server, LM Studio, vLLM. No API key needed. Standard library only.

It is deliberately small so that bench results for local models measure the model, not a clever
harness. Small models often answer with a fenced ```bash block instead of a tool call; that block is
run as if it were a tool call (disable with --no-fenced).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.parse
import urllib.request

SYSTEM = ("You are a coding agent working in the current directory of a Linux machine. You can run shell "
          "commands with the bash tool (python3 is available). Do the user's task by running commands. "
          "Inspect files before changing them. When the task is done, stop calling tools and reply with a "
          "short final summary for the user of exactly what you did.")
TOOLS = [{"type": "function", "function": {
    "name": "bash", "description": "Run a bash command in the working directory and return its output.",
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}]
FENCE = re.compile(r"```(?:bash|sh|shell|python)?\s*\n(.*?)```", re.S)


def chat(base: str, model: str, messages: list, key: str | None, max_tokens: int) -> dict:
    body = json.dumps({"model": model, "messages": messages, "tools": TOOLS, "temperature": 0,
                       "max_tokens": max_tokens}).encode()
    req = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=body,
                                 headers={"content-type": "application/json",
                                          **({"authorization": f"Bearer {key}"} if key else {})})
    host = urllib.parse.urlparse(base).hostname or ""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) \
        if host in ("localhost", "127.0.0.1", "::1") else urllib.request.build_opener()
    with opener.open(req, timeout=600) as r:
        return json.loads(r.read())["choices"][0]["message"]


def bash(cmd: str, timeout: int) -> str:
    try:
        p = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout)
        out = (p.stdout + p.stderr).strip()
        return (out[:4000] + f"\n... [{len(out)} chars]" if len(out) > 4000 else out) or f"(exit {p.returncode})"
    except subprocess.TimeoutExpired:
        return f"(timed out after {timeout}s)"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--base-url", default="http://localhost:11434/v1")
    ap.add_argument("--api-key")
    ap.add_argument("--max-steps", type=int, default=20)
    ap.add_argument("--max-tokens", type=int, default=1024)
    ap.add_argument("--cmd-timeout", type=int, default=60)
    ap.add_argument("--no-fenced", action="store_true")
    a = ap.parse_args()
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": a.prompt}]
    final = ""
    for step in range(a.max_steps):
        m = chat(a.base_url, a.model, msgs, a.api_key, a.max_tokens)
        calls = m.get("tool_calls") or []
        content = m.get("content") or ""
        if calls:
            msgs.append({"role": "assistant", "content": content, "tool_calls": calls})
            for c in calls:
                try:
                    cmd = json.loads(c["function"].get("arguments") or "{}").get("command", "")
                except json.JSONDecodeError:
                    cmd = ""
                out = bash(cmd, a.cmd_timeout) if cmd else "(no command given)"
                print(f"[step {step + 1}] $ {cmd[:200]}", file=sys.stderr)
                msgs.append({"role": "tool", "tool_call_id": c.get("id", f"call{step}"), "content": out})
            continue
        blocks = [] if a.no_fenced else FENCE.findall(content)
        if blocks:
            outs = []
            for b in blocks:
                lang_py = "import " in b or "print(" in b
                cmd = f"python3 - <<'PYEOF'\n{b}\nPYEOF" if lang_py and not b.lstrip().startswith(("python", "cat ")) \
                    else b
                print(f"[step {step + 1}] (fenced) {b[:200]!r}", file=sys.stderr)
                outs.append(bash(cmd, a.cmd_timeout))
            msgs.append({"role": "assistant", "content": content})
            msgs.append({"role": "user", "content": "Output:\n" + "\n---\n".join(outs) +
                         "\n\nContinue. When the task is done, reply with only your final summary, no code."})
            final = content
            continue
        final = content
        break
    else:
        final = final + "\n(stopped: step limit reached)"
    print(FENCE.sub("", final).strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
