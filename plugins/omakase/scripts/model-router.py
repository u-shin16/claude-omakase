#!/usr/bin/env python3
"""依頼の難しさを手元で判定して、Lv1〜Lv3のどのモデルで動かすかを決める（UserPromptSubmit hook）。

  Lv1 調べもの・まとめ  → Haiku の部下（omakase:haiku-worker）
  Lv2 ふつうの作業      → 本体（Sonnet）がそのまま答える
  Lv3 難しい作業        → Opus の部下（omakase:opus-worker）

- 判定はキーワードと長さだけ。AIを呼ばないので、判定そのものにクレジットは使わない
- 手動指定: 文中に #haiku / #sonnet / #opus（または #lv1〜#lv3）
- 設定コマンド（Claudeには送られない）: #router on / off / plan pro|max5|max20|api / stats / ステータスは #router
- 設定と記録は ~/.claude/omakase/ に置く
"""
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

DATA = Path.home() / ".claude" / "omakase"
STATE = DATA / "state"
LOG = DATA / "router.log"
CONFIG = DATA / "config.json"

# 難しさの点数: 1つ当たれば+2点
HARD_WORDS = [
    "設計", "アーキテクチャ", "構成を考え", "仕組みを考え", "作り直", "一から", "ゼロから",
    "リファクタ", "全体を見直", "根本", "原因が分からない", "原因がわからない", "なぜか動かない",
    "どうしても", "直らない", "再現しない", "脆弱性", "セキュリティ", "移行", "マイグレーション",
    "アルゴリズム", "最適化", "性能", "高速化", "戦略", "比較して決め", "新しいアプリ", "新規アプリ",
    "ロードマップ", "モデルを学習", "機械学習",
    "architecture", "design", "refactor", "root cause", "security", "algorithm", "optimiz", "migrat",
]
# 当たれば+1点
MID_WORDS = [
    "バグ", "エラー", "実装", "機能を追加", "作って", "作れ", "できない?", "できる?", "全部",
    "bug", "error", "implement",
]
# 当たれば-2点
EASY_WORDS = ["誤字", "文言", "色を", "1行", "とは", "教えて"]
# Lv1（Haiku）候補: 読む量は多いが考えることは少ない作業
LV1_WORDS = [
    "探して", "検索して", "一覧", "洗い出して", "数えて", "要約", "まとめて", "抜き出して",
    "どこにある", "どこで使", "ログを見て", "翻訳",
]
# アプリ作り・大きなコーディングは点数に関係なく必ずLv3
BUILD_WORDS = [
    "アプリを作", "アプリ作", "アプリを新しく", "新しいアプリ", "新規アプリ", "アプリを開発", "アプリ開発",
    "サービスを作", "サイトを作", "ツールを作", "ゲームを作", "拡張機能を作", "mvp",
    "大きな修正", "大きな変更", "大規模", "複数ファイル", "全体を書き換", "まるごと", "丸ごと", "新機能",
    "リファクタ", "作り直", "一から作", "ゼロから作", "フルスクラッチ",
    "build an app", "create an app", "new app", "from scratch", "large refactor",
]
# 「作った」などの過去・進行中の話は、作ってほしい依頼ではないので数えない
PAST_RE = re.compile(r"(作った|作っている|作ってる|作り始め|作りました|作ってきた)")
# 定例・会話はスキルや文脈が要るので、必ず本体（Lv2）で受ける。自分の言葉は config.json の routine_words に足せる
ROUTINE_WORDS = ["おはよう", "おつかれ", "定例", "ルーティン", "会議", "プッシュ", "push", "デプロイ"]

LEVELS = {
    1: ("Haiku", "omakase:haiku-worker"),
    2: ("Sonnet", None),
    3: ("Opus", "omakase:opus-worker"),
}

# プランごとの設定: lv3 = Opusに回す点数の下限、lv1 = Haikuへの振り分けを使うか
PLANS = {
    "pro":   {"label": "Pro",     "lv3": 3, "lv1": True},
    "max5":  {"label": "Max 5x",  "lv3": 2, "lv1": True},
    "max20": {"label": "Max 20x", "lv3": 1, "lv1": False},
    "api":   {"label": "API従量", "lv3": 3, "lv1": True},
}


def load_config() -> dict:
    cfg = {"enabled": True, "plan": "pro", "routine_words": []}
    try:
        cfg.update(json.loads(CONFIG.read_text()))
    except Exception:
        pass
    if cfg.get("plan") not in PLANS:
        cfg["plan"] = "pro"
    return cfg


def save_config(cfg: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))


def has(p: str, words) -> int:
    return sum(1 for w in words if w.lower() in p)


def judge(prompt: str, cfg: dict):
    p = prompt.lower()

    m = re.search(r"#(haiku|sonnet|opus|lv[123])\b", p)
    if m:
        tag = m.group(1)
        lv = {"haiku": 1, "sonnet": 2, "opus": 3}.get(tag) or int(tag[-1])
        return lv, "手動指定"

    if has(PAST_RE.sub("", p), BUILD_WORDS):
        return 3, "アプリ作り・大きなコーディング"

    if has(p, ROUTINE_WORDS + list(cfg.get("routine_words") or [])):
        return 2, "定例・会話"

    s = 2 * has(p, HARD_WORDS) + has(p, MID_WORDS) - 2 * has(p, EASY_WORDS)
    n = len(prompt)
    if n > 800:
        s += 2
    elif n > 300:
        s += 1
    elif n < 40:
        s -= 1

    preset = PLANS[cfg["plan"]]
    if s >= preset["lv3"]:
        return 3, f"難しさ{s}点"
    if preset["lv1"] and has(p, LV1_WORDS) and s <= 1:
        return 1, f"調べもの・まとめ（難しさ{s}点）"
    return 2, f"難しさ{s}点"


def context_for(lv: int) -> str:
    name, agent = LEVELS[lv]
    if agent is None:
        return ""
    head = f"【モデル振り分け】手元の判定でこの依頼は Lv{lv}（{name}向け）。"
    if lv == 3:
        body = (
            f"このターンでは必ず Agentツールで subagent_type=\"{agent}\" を呼ぶこと。"
            "自分で設計・結論・大きな実装をしてはいけない。"
            "自分では下調べをせず（ツール0回）、最初の行動で渡す。調べるのは部下の仕事。"
            f"この会話ですでに {agent} を使っていて同じ話題の続きなら、新しく呼ばず SendMessage でその部下に続きを頼む（読み込み直しの分を節約するため）。"
        )
    else:
        body = (
            f"このターンでは、調べもの・読み込み・まとめの部分を Agentツールで subagent_type=\"{agent}\" に任せること。"
            "自分では下調べをせず、すぐ渡す。ただし数秒で答えられる一言の質問や、ファイル1つ読めば済む程度なら、渡さず自分で答えてよい（渡す手間のほうが高くつくため）。"
        )
    tail = (
        "渡すときは、ここまでの会話で分かっている事実・対象ファイル・ゴールをプロンプトに全部書く（部下は会話を見られない）。"
        "部下の結果は自分で確かめてから、ユーザーに報告する。"
    )
    return head + body + tail


def current_model(session_id):
    if not session_id:
        return None
    try:
        return (STATE / f"{session_id}.model").read_text().strip() or None
    except Exception:
        return None


def last_model_in(transcript_path):
    """記録が無いとき（起動直後など）は、会話記録の最後の返事を書いたモデルを使う"""
    if not transcript_path:
        return None
    try:
        last = None
        with open(transcript_path, encoding="utf-8") as f:
            for line in f:
                if '"assistant"' in line and '"model"' in line:
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    if d.get("type") == "assistant" and not d.get("isSidechain"):
                        m = (d.get("message") or {}).get("model")
                        if m and m != "<synthetic>":
                            last = m
        return last
    except Exception:
        return None


def mark_turn_start(session_id) -> None:
    """この依頼が始まった時刻を残す（model-report.py が使ったモデルを集計するため）"""
    if not session_id:
        return
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        from datetime import timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        (STATE / f"{session_id}.start").write_text(now)
    except Exception:
        pass


def status_text(cfg: dict) -> str:
    st = "オン" if cfg["enabled"] else "オフ（振り分けしない。モデルは /model で選んだまま）"
    return f"モデル振り分け：{st}／プラン：{PLANS[cfg['plan']]['label']}"


def stats_text() -> str:
    """直近7日の振り分け件数。Opus行きが多すぎないかを見る"""
    since = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M")
    counts = {"Lv1": 0, "Lv2": 0, "Lv3": 0}
    reasons = {}
    try:
        for line in LOG.read_text(encoding="utf-8").splitlines():
            f = line.split("\t")
            if len(f) < 4 or f[0] < since or f[1] not in counts:
                continue
            counts[f[1]] += 1
            if f[1] == "Lv3":
                key = f[3].split("（")[0] if not f[3].startswith("難しさ") else "難しさの点数"
                reasons[key] = reasons.get(key, 0) + 1
    except Exception:
        return "まだ記録がありません"
    total = sum(counts.values())
    if not total:
        return "直近7日の記録はありません"
    r = "、".join(f"{k} {v}件" for k, v in reasons.items()) or "なし"
    return (f"直近7日の振り分け {total}件：Haiku {counts['Lv1']}／Sonnet {counts['Lv2']}／Opus {counts['Lv3']}"
            f"（Opusの理由：{r}）。Opusが3割を超えるなら #router plan で調整")


def handle_command(prompt: str):
    m = re.match(r"\s*#router\b\s*(\S*)\s*(\S*)", prompt, re.I)
    if not m:
        return None
    cmd, arg = m.group(1).lower(), m.group(2).lower()
    cfg = load_config()
    if cmd == "stats":
        return stats_text()
    if cmd == "on":
        cfg["enabled"] = True
    elif cmd == "off":
        cfg["enabled"] = False
    elif cmd == "plan" and arg in PLANS:
        cfg["plan"] = arg
    elif cmd not in ("", "status"):
        return ("使い方：#router on ／ #router off ／ #router（今の状態）／ #router stats ／ "
                "#router plan pro・max5・max20・api")
    save_config(cfg)
    return status_text(cfg)


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    prompt = data.get("prompt") or ""
    mark_turn_start(data.get("session_id"))
    if not prompt.strip() or prompt.lstrip().startswith("/"):
        return  # スラッシュコマンドは判定しない
    if prompt.lstrip().startswith("<"):
        # 部下の報告・タスク完了の知らせ・IDEの通知など、自動で届くメッセージは依頼ではない
        return

    reply = handle_command(prompt)
    if reply is not None:
        print(json.dumps({"decision": "block", "reason": reply}, ensure_ascii=False))
        return
    cfg = load_config()
    if not cfg["enabled"]:
        return
    cur = current_model(data.get("session_id")) or last_model_in(data.get("transcript_path"))
    if cur and "sonnet" not in cur.lower():
        # Sonnet以外を自分で選んでいるときは、そのモデルに全部任せる（振り分けしない）
        print(json.dumps({"systemMessage": f"[{cur.replace('claude-', '').split('-')[0].capitalize()} を選択中] 自動振り分けはお休み（Sonnetに戻すと再開）"},
                         ensure_ascii=False))
        return

    lv, why = judge(prompt, cfg)
    name, agent = LEVELS[lv]

    try:
        DATA.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            head = prompt.strip().replace("\n", " ")[:40]
            f.write(f"{datetime.now():%Y-%m-%d %H:%M}\tLv{lv}\t{name}\t{why}\t{head}\n")
    except Exception:
        pass

    msg = f"[Lv{lv} {name}] {why}" + ("" if agent is None else f" → {name}に任せます")
    out = {"systemMessage": msg}
    ctx = context_for(lv)
    if ctx:
        out["hookSpecificOutput"] = {"hookEventName": "UserPromptSubmit", "additionalContext": ctx}
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
