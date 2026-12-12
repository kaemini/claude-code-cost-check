#!/usr/bin/env python3
"""Unthrottle cost check (prototype, v2).

Reads your local Claude Code logs (~/.claude/projects/**/*.jsonl) on this machine only.
Splits usage into turns (one prompt + all the agent work that followed), labels each turn
from what the agent actually did (tools, files edited, errors, test runs) plus a few
keywords, and estimates what routine turns would have cost on an open model.

It prints totals only. With --share it writes unthrottle-report.md, which holds totals
only: no prompts, no file names, no paths. Read it before you share it.

Usage: python3 measure.py [--days 30] [--root PATH] [--share] [--open deepseek|deepseek-flash|glm|glm-flash|kimi]
Prices are assumptions in USD per million tokens; edit PRICES and OPEN_MODELS.
"""
import argparse
import glob
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

# (model id contains, input, output, cache read) in USD per million tokens, first match wins.
# Anthropic list prices as of Nov 2026; check the current pricing page.
PRICES = [("opus-5-5", 4.00, 20.00, 0.20), ("opus", 5.00, 25.00, 0.50),
          ("sonnet-5", 2.00, 10.00, 0.10), ("sonnet", 3.00, 15.00, 0.30),
          ("haiku-5", 0.10, 0.50, 0.01), ("haiku", 1.00, 5.00, 0.10)]
CACHE_WRITE = 1.25                        # 5-minute cache write, multiplier on input
# Open models: (input, output, cache read) per million tokens, first-party APIs.
# Checked 2026-12-12 on the official pages unless marked. Cache-read price decides most of the saving.
#   deepseek       DeepSeek V4 Pro, off-peak (US working hours are mostly off-peak; peak is 2x)
#   deepseek-flash DeepSeek V4.1 Flash, off-peak
#   glm            GLM-5.4 (Z.ai)          glm-flash  GLM-5.3-Flash (Z.ai)
#   kimi           Kimi K3.1 Pro, third-party listing, not confirmed on the official page
OPEN_MODELS = {"deepseek": (0.66, 1.98, 0.022), "deepseek-flash": (0.15, 0.60, 0.003),
               "glm": (1.40, 4.40, 0.26), "glm-flash": (0.15, 0.50, 0.03),
               "kimi": (2.00, 10.00, 0.20)}
OPEN = OPEN_MODELS["deepseek"]

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
READ_TOOLS = {"Read", "Grep", "Glob", "LS"}
PLAN_TOOLS = {"EnterPlanMode", "ExitPlanMode", "Agent", "Task"}
TEST_RE = re.compile(r"\b(pytest|jest|vitest|mocha|go test|cargo test|npm (run )?test|pnpm test|yarn test|rspec|phpunit)\b")

EASY_WORDS = [r"\btests?\b", r"\bdocs?\b", r"\breadme\b", r"\bcomments?\b", r"\brename\b", r"\btypo",
              r"\bformat", r"\blint", r"\bcommit message", r"\btranslate", r"\bsummar", r"\bboilerplate",
              r"\bexplain", "테스트", "문서", "주석", "오타", "포맷", "번역", "커밋", "요약", "설명"]
HARD_WORDS = [r"\bdesign", r"\barchitect", r"\bbug", r"\bdebug", r"\bwhy\b", r"\bperformance", r"\bsecurity",
              r"\brace condition", r"\bmemory leak", r"\brefactor", "설계", "구조", "버그", "디버그",
              "왜 ", "성능", "보안", "아키텍처", "원인"]
EASY_RE = [re.compile(p, re.I) for p in EASY_WORDS]
HARD_RE = [re.compile(p, re.I) for p in HARD_WORDS]


def new_turn(text):
    return {"text": text, "tools": defaultdict(int), "files": set(), "errors": 0, "tests": 0,
            "usage": defaultdict(lambda: {"in": 0, "cw": 0, "cr": 0, "out": 0}),
            "steps": defaultdict(lambda: {"in": 0, "cw": 0, "cr": 0, "out": 0})}


def is_research(tool):
    t = tool.lower()
    return "search" in t and tool not in READ_TOOLS or "fetch" in t or "browser" in t or "chrome" in t


def label(turn):
    """Return (work type, routing class). Classes: routine, complex, unclear."""
    tools = set(turn["tools"])
    calls = sum(turn["tools"].values())
    text = turn["text"]
    if any(is_research(t) for t in tools) and not tools & EDIT_TOOLS:
        work = "research"
    elif tools & EDIT_TOOLS:
        work = "code edits"
    elif tools and tools <= READ_TOOLS | {"Bash"}:
        work = "read & run"
    elif tools:
        work = "other tools"
    else:
        work = "chat only"

    hard_word = any(r.search(text) for r in HARD_RE)
    easy_word = any(r.search(text) for r in EASY_RE)
    if (hard_word or len(turn["files"]) >= 4 or turn["errors"] >= 3 or calls >= 30
            or tools & PLAN_TOOLS):
        return work, "complex"
    if easy_word or work == "chat only" or (work == "read & run" and calls <= 8 and turn["errors"] == 0) \
            or (work == "code edits" and len(turn["files"]) <= 2 and calls <= 10 and turn["errors"] == 0):
        return work, "routine"
    return work, "unclear"


def family(model):
    m = (model or "").lower()
    return next((k for k, *_ in PRICES if k in m), None)


def claude_cost(fam, u):
    _, pin, pout, pcr = next(p for p in PRICES if p[0] == fam)
    return (u["in"] * pin + u["cw"] * pin * CACHE_WRITE + u["cr"] * pcr + u["out"] * pout) / 1e6


def open_cost(u):
    pin, pout, pcr = OPEN
    return ((u["in"] + u["cw"]) * pin + u["cr"] * pcr + u["out"] * pout) / 1e6


def read_turns(root, since):
    turns, seen = [], set()
    for path in sorted(glob.glob(os.path.join(root, "**", "*.jsonl"), recursive=True)):
        cur = None
        with open(path, errors="ignore") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                ts = d.get("timestamp")
                try:
                    if ts and datetime.fromisoformat(ts.replace("Z", "+00:00")) < since:
                        continue
                except ValueError:
                    pass
                msg = d.get("message")
                if not isinstance(msg, dict):
                    continue
                content = msg.get("content")
                if d.get("type") == "user":
                    blocks = content if isinstance(content, list) else []
                    results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
                    if results:
                        if cur:
                            cur["errors"] += sum(1 for b in results if b.get("is_error"))
                        continue
                    text = content if isinstance(content, str) else "\n".join(
                        b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
                    if text.strip():
                        if cur and len(text.strip()) < 15:   # "ok", "continue": same task goes on
                            continue
                        cur = new_turn(text)
                        turns.append(cur)
                elif d.get("type") == "assistant" and cur is not None:
                    used = []
                    for b in content if isinstance(content, list) else []:
                        if isinstance(b, dict) and b.get("type") == "tool_use":
                            used.append(b.get("name", ""))
                            name, inp = b.get("name", ""), b.get("input") or {}
                            cur["tools"][name] += 1
                            if name in EDIT_TOOLS and isinstance(inp, dict):
                                cur["files"].add(inp.get("file_path") or inp.get("notebook_path"))
                            if name == "Bash" and isinstance(inp, dict) and TEST_RE.search(str(inp.get("command", ""))):
                                cur["tests"] += 1
                    mid, u, fam = msg.get("id"), msg.get("usage"), family(msg.get("model"))
                    if mid and isinstance(u, dict) and fam and mid not in seen:
                        seen.add(mid)
                        # A step that only reads or searches is routine even inside a complex task.
                        targets = [cur["usage"][fam]]
                        if used and set(used) <= READ_TOOLS:
                            targets.append(cur["steps"][fam])
                        for acc in targets:
                            acc["in"] += u.get("input_tokens") or 0
                            acc["cw"] += u.get("cache_creation_input_tokens") or 0
                            acc["cr"] += u.get("cache_read_input_tokens") or 0
                            acc["out"] += u.get("output_tokens") or 0
    return turns


def summarize(turns):
    by_class = defaultdict(lambda: {"turns": 0, "claude": 0.0, "open": 0.0})
    by_work = defaultdict(lambda: {"turns": 0, "claude": 0.0, "routine": 0.0})
    for t in turns:
        work, cls = label(t)
        c = sum(claude_cost(f, u) for f, u in t["usage"].items())
        o = sum(open_cost(u) for u in t["usage"].values())
        by_class[cls]["turns"] += 1
        by_class[cls]["claude"] += c
        by_class[cls]["open"] += o
        by_work[work]["turns"] += 1
        by_work[work]["claude"] += c
        if cls == "routine":
            by_work[work]["routine"] += c
    steps = {"claude": 0.0, "open": 0.0}
    for t in turns:
        if label(t)[1] != "routine":   # routine turns are already counted whole
            steps["claude"] += sum(claude_cost(f, u) for f, u in t["steps"].items())
            steps["open"] += sum(open_cost(u) for u in t["steps"].values())
    return by_class, by_work, steps


def render(turns, days, by_class, by_work, steps):
    total = sum(v["claude"] for v in by_class.values())
    pct = lambda x: f"{(x / total * 100 if total else 0):.1f}%"
    r = by_class["routine"]
    save = r["claude"] - r["open"]
    coding = {k: v for k, v in by_work.items() if k != "research"}
    coding_total = sum(v["claude"] for v in coding.values())
    coding_routine = sum(v["routine"] for v in coding.values())
    lines = [
        f"# Unthrottle cost check, last {days} days (open model prices: {OPEN})",
        "",
        f"Turns: {len(turns)}. API-equivalent cost: ${total:,.2f} (assumed list prices).",
        "",
        "| Class | Turns | API cost | Share | Same work on open model |",
        "|---|---:|---:|---:|---:|",
    ]
    for cls in ("routine", "unclear", "complex"):
        v = by_class[cls]
        lines.append(f"| {cls} | {v['turns']} | ${v['claude']:,.2f} | {pct(v['claude'])} | ${v['open']:,.2f} |")
    lines += [
        "",
        f"**Routine work sent to an open model would have saved ${save:,.2f} ({pct(save)} of total).**",
        f"Coding only (research left out): routine share {coding_routine / coding_total * 100 if coding_total else 0:.1f}% "
        f"of ${coding_total:,.2f}.",
        "",
        f"Step level: read-and-search steps inside other turns cost ${steps['claude']:,.2f} ({pct(steps['claude'])}); "
        f"routing those too would add ${steps['claude'] - steps['open']:,.2f} of savings "
        f"(total {pct(save + steps['claude'] - steps['open'])}).",
        "",
        "| Work type | Turns | API cost | Share | Routine part |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, v in sorted(by_work.items(), key=lambda kv: -kv[1]["claude"]):
        lines.append(f"| {name} | {v['turns']} | ${v['claude']:,.2f} | {pct(v['claude'])} | ${v['routine']:,.2f} |")
    lines += ["", "Routine = few files, few steps, no errors, or a routine request. Unclear turns stay on Claude.",
              "Most agent cost is cached context. Switching models mid-session loses the cache, so route whole tasks.",
              "Prices and rules are assumptions. No prompts, file names or paths are included."]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--root", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--share", action="store_true", help="write unthrottle-report.md (totals only)")
    ap.add_argument("--open", choices=sorted(OPEN_MODELS), default="deepseek", help="open model price set")
    a = ap.parse_args()
    global OPEN
    OPEN = OPEN_MODELS[a.open]
    turns = read_turns(a.root, datetime.now(timezone.utc) - timedelta(days=a.days))
    report = render(turns, a.days, *summarize(turns))
    print(report)
    if a.share:
        with open("unthrottle-report.md", "w") as fh:
            fh.write(report + "\n")
        print("\nWrote unthrottle-report.md. Read it before you share it.")


if __name__ == "__main__":
    main()
