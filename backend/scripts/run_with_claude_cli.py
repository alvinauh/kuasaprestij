#!/usr/bin/env python3
"""
Run an audit script with every LLM call routed through the Claude Code CLI (`claude -p`,
billed to the logged-in claude.ai subscription) instead of the app's provider chain.
No DeepSeek / Mistral / Groq / Gemini / OpenRouter key is touched. DB reads still use Supabase.

  python scripts/run_with_claude_cli.py scripts/audit_questions.py --subject "Bahasa Melayu" --out qa_audit/x.json
  python scripts/run_with_claude_cli.py scripts/spm_critique.py --parts questions --subject "Bahasa Melayu"

Never pass --apply here unless you mean it; the audit is read-only by default.
CLAUDE_AUDIT_MODEL overrides the model (default: sonnet).
"""
import json
import os
import re
import runpy
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agents import llm_client  # noqa: E402

MODEL = os.getenv("CLAUDE_AUDIT_MODEL", "sonnet")


def _claude_call(prompt, role="main", want_json=False, temperature=0.7, max_tokens=2048, **_ignored):
    system = "Follow the instructions in the prompt exactly."
    if want_json:
        system += " Reply with ONLY the requested JSON, no prose and no code fences."
    cmd = [
        "claude", "-p", "--output-format", "json", "--model", MODEL, "--system-prompt", system,
        "--tools", "", "--strict-mcp-config", "--no-session-persistence",
        "--setting-sources", "", "--disable-slash-commands",
    ]
    last = ""
    for _ in range(2):
        try:
            out = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=240, cwd="/tmp")
            env = json.loads(out.stdout)
        except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            last = f"{type(e).__name__}"
            continue
        if env.get("is_error"):
            last = str(env.get("result"))[:200]
            continue
        text = str(env.get("result") or "").strip()
        if want_json:
            m = re.search(r"(\{.*\}|\[.*\])", text, re.S)  # tolerate fences / stray prose
            text = m.group(1) if m else text
        return llm_client._TextResponse(text)
    raise RuntimeError(f"claude CLI failed: {last}")


llm_client.call_llm = _claude_call  # the validator imports lazily; spm_critique imports after this line

if len(sys.argv) < 2:
    sys.exit(__doc__)
target = os.path.abspath(sys.argv[1])
sys.argv = [target] + sys.argv[2:]
runpy.run_path(target, run_name="__main__")
