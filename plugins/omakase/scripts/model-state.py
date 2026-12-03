#!/usr/bin/env python3
"""今の本体モデルを記録する hook（SessionStart / PostModelSwitch）。

model-router.py が「Sonnetなら自動振り分け、それ以外なら選んだモデルのまま」を判断するのに使う。
"""
import json
import sys
from pathlib import Path

STATE = Path.home() / ".claude" / "omakase" / "state"


def main() -> None:
    try:
        d = json.load(sys.stdin)
    except Exception:
        return
    sid = d.get("session_id")
    ev = d.get("hook_event_name")
    model = d.get("to_model") if ev == "PostModelSwitch" else d.get("model")
    if not sid or not model:
        return
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / f"{sid}.model").write_text(str(model))
    except Exception:
        pass


if __name__ == "__main__":
    main()
