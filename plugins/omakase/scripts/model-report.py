#!/usr/bin/env python3
"""Stop hook: 依頼を送ってから今までに使ったモデルを、作業の最後に画面へ表示する。

本体と部下（サブエージェント）の会話記録から、モデルごとの使用量の目安を数える（クレジットは使わない）。
目安 = 入力 + キャッシュ作成 + 出力 + キャッシュ読み込み÷10（読み込みは料金が約1/10のため）
"""
import json
import sys
from pathlib import Path

STATE = Path.home() / ".claude" / "omakase" / "state"


def pretty(model: str) -> str:
    # claude-sonnet-5-5 → Sonnet 5.5
    parts = model.replace("claude-", "").split("-")
    if len(parts) >= 3 and parts[1].isdigit():
        return f"{parts[0].capitalize()} {parts[1]}.{parts[2]}"
    return model


def load_cfg() -> dict:
    try:
        return json.loads((Path.home() / ".claude" / "omakase" / "config.json").read_text())
    except Exception:
        return {}


CFG = load_cfg()
WORDS = CFG.get("words") or {}


def word(key: str, default: str) -> str:
    return str(WORDS.get(key) or default)


def is_ja() -> bool:
    lang = CFG.get("lang") or ""
    return lang == "" or lang.startswith("日本") or lang.lower().startswith("ja")


JA = is_ja()
APPROX = "約" if JA else word("approx", "~")


def fmt(t: int) -> str:
    if JA:
        return f"{t/10000:.1f}万" if t >= 10000 else f"{t}"
    return f"{t/1000:.0f}k" if t >= 1000 else f"{t}"


def count(path: Path, since: str, counter: dict) -> None:
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                if '"assistant"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if d.get("type") != "assistant" or (d.get("timestamp") or "") < since:
                    continue
                msg = d.get("message") or {}
                m = msg.get("model")
                if m and m != "<synthetic>":
                    u = msg.get("usage") or {}
                    t = (u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                         + u.get("output_tokens", 0) + u.get("cache_read_input_tokens", 0) // 10)
                    counter[m] = counter.get(m, 0) + t
    except Exception:
        pass


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    sid = data.get("session_id")
    tp = data.get("transcript_path")
    if not sid or not tp:
        return
    try:
        since = (STATE / f"{sid}.start").read_text().strip()
    except Exception:
        since = ""

    main_path = Path(tp)
    parts = []

    body = {}
    count(main_path, since, body)
    if body:
        parts.append(("本体 " if JA else word("main", "Main") + " ") + "・".join(f"{pretty(m)}（{APPROX}{fmt(t)}）" for m, t in body.items()))

    sub_dir = main_path.with_suffix("") / "subagents"
    running = False
    if sub_dir.is_dir():
        for f in sorted(sub_dir.glob("agent-*.jsonl")):
            c = {}
            count(f, since, c)
            if not c:
                continue
            name = "部下" if JA else word("worker", "Worker")
            try:
                meta = json.loads(f.with_suffix(".meta.json").read_text())
                name = meta.get("agentType") or name
                if meta.get("finished") is False:
                    running = True
            except Exception:
                pass
            parts.append(f"{name} " + "・".join(f"{pretty(m)}（{APPROX}{fmt(t)}）" for m, t in c.items()))

    if not parts:
        return
    msg = ("[使ったモデル] " if JA else "[" + word("models_used", "Models used") + "] ") + " ／ ".join(parts)
    if running:
        msg += "（部下はまだ作業中）" if JA else " (" + word("running", "workers still running") + ")"
    print(json.dumps({"systemMessage": msg}, ensure_ascii=False))


if __name__ == "__main__":
    main()
