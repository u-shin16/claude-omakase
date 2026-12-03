#!/usr/bin/env python3
"""依頼を受けた Sonnet 自身が中身を読んで、どのモデルに任せるかを決める（UserPromptSubmit hook）。

  Lv1 調べもの・まとめ  → Haiku の部下（omakase:haiku-worker）
  Lv2 ふつうの作業      → 本体（Sonnet）がそのまま答える
  Lv3 難しい作業        → Opus の部下（omakase:opus-worker）

- このスクリプトは判定しない。「中身を読んで決めて、1行目に[Lv◯ モデル名]と書く」という指示を毎回渡すだけ
  （文字数やキーワードの点数では決めない）
- 例外として、文中に #haiku / #sonnet / #opus（または #lv1〜#lv3）があれば、その指定を必ず守らせる
- 設定コマンド（Claudeには送られない）: #router on / off / plan pro|max5|max20|api / ステータスは #router
- 設定と記録は ~/.claude/omakase/ に置く
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

DATA = Path.home() / ".claude" / "omakase"
STATE = DATA / "state"
LOG = DATA / "router.log"
CONFIG = DATA / "config.json"
USAGE = DATA / "usage.json"  # バー側のmodが、残りの使用量をここへ書く

LEVELS = {
    1: ("Haiku", "omakase:haiku-worker"),
    2: ("Sonnet", None),
    3: ("Opus", "omakase:opus-worker"),
}

# プランごとの設定: Opusに回す基準の言い方と、Haikuへの振り分けを使うか
PLANS = {
    "pro":   {"label": "Pro",     "lv1": True,  "opus": "Opusは使用量を多く使うので、本当に難しいときだけ。迷ったらLv2。"},
    "max5":  {"label": "Max 5x",  "lv1": True,  "opus": "難しめの作業はLv3にしてよい。迷ったらLv2。"},
    "max20": {"label": "Max 20x", "lv1": False, "opus": "少しでも考える作業はLv3にしてよい。Lv1は使わない。"},
    "api":   {"label": "API従量", "lv1": True,  "opus": "Opusは単価が高いので、本当に難しいときだけ。迷ったらLv2。"},
}

DONE = (
    "渡すときは、ここまでの会話で分かっている事実・対象ファイル・ゴールをプロンプトに全部書く（部下は会話を見られない）。"
    "部下の結果は自分で確かめてから、ユーザーに報告する。"
)


def load_config() -> dict:
    cfg = {"enabled": True, "plan": "pro", "task_line": True, "plan_set": False, "lang": ""}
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


def first_lines(task_line: bool, name: str = "") -> str:
    """返事の書き出しの指示。2行目（やること）は、設定で選んだ人だけ"""
    head = f"「{name}で作業します。」" if name else "「◯◯で作業します。」（◯◯はモデル名：Haiku・Sonnet・Opus）"
    one = f"返事の1行目に{head}の1行だけを書く。Lv の番号や理由は書かない。"
    return one + ("2行目に「やること：何をするか」を書く。" if task_line else "")



WINDOW_NAMES = {"five_hour": "5時間枠", "seven_day": "7日枠"}


def load_usage():
    """バー側のmodが書いた、残りの使用量。6時間より古い・読めないときは None"""
    try:
        d = json.loads(USAGE.read_text())
        age = datetime.now().timestamp() - d["at"] / 1000
        if age > 6 * 3600:
            return None
        return [w for w in d.get("rateLimits", []) if w.get("kind") in WINDOW_NAMES]
    except Exception:
        return None


WINDOW_HOURS = {"five_hour": 5, "seven_day": 24 * 7}


def projected(w):
    """いまのペースが続いたとき、リセットまでに何%に達するか。経過が短すぎて分からなければ None"""
    try:
        reset = datetime.fromisoformat(w["resetsAt"].replace("Z", "+00:00")).timestamp()
        length = WINDOW_HOURS[w["kind"]] * 3600
        elapsed = 1 - (reset - datetime.now().timestamp()) / length
        if elapsed < 0.1:  # 始まったばかりは、ペースを当てにしない
            return None
        return float(w["percentUsed"]) / min(elapsed, 1.0)
    except Exception:
        return None


def usage_context(windows) -> str:
    """利用制限に引っかからないことが一番の目的。使用率と、いまのペースの両方から、使ってよいモデルを決めて伝える"""
    if not windows:
        return ""
    parts, worst = [], 0.0
    for w in windows:
        used = float(w.get("percentUsed", 0))
        pj = projected(w)
        t = ""
        try:
            t = "、" + datetime.fromisoformat(w["resetsAt"].replace("Z", "+00:00")).astimezone().strftime("%m/%d %H:%M") + "にリセット"
        except Exception:
            pass
        extra = f"、このペースならリセットまでに約{min(pj, 999):.0f}%" if pj is not None else ""
        parts.append(f"{WINDOW_NAMES[w['kind']]}は{used:g}%使用{t}{extra}")
        # 厳しさ：いまの使用率と、このペースでの見込みの高いほう（見込みは、すでに3割以上使っているときだけ当てにする）
        worst = max(worst, used, pj if (pj is not None and used >= 30) else 0)
    if worst < 50:
        rule = "余裕があるので、ふだんどおりに選ぶ。ただしOpusは、Sonnetでは難しいときだけ。"
    elif worst < 80:
        rule = "このままだと制限に近づくので、Opusは本当に難しい作業だけにする。読む量の多い作業はHaikuに渡す。"
    elif worst < 100:
        rule = ("制限に引っかかりそうなので、Opusは使わない。難しい作業もSonnetで進め、読む量の多い作業はHaikuに渡す。"
                "Opusが必要そうなときは、使用量が高いので使わなかった、とユーザーに一言伝える。")
    else:
        rule = ("制限に達しそうなので、Opusは使わず、調べものはHaikuに渡し、返事は短くする。"
                "大きな作業は、始める前にユーザーに確認する。")
    return "\n【残りの使用量（一番の目的は、利用制限に引っかからないこと）】" + "、".join(parts) + "。" + rule


def lang_note(cfg: dict) -> str:
    lang = cfg.get("lang") or ""
    if not lang or lang.startswith("日本") or lang.lower().startswith("ja"):
        return ""
    base = (f"\n【言語】ユーザーが選んだ言語は「{lang}」。返事・1行目（モデル名を含む1行。例：Working with Sonnet.）・「やること」・"
            f"progress の now・報告は、すべて{lang}で書く。")
    if lang.lower().startswith("en"):
        return base + "progress ツールを呼ぶときは lang=\"en\" も渡す。"
    me = str(Path(__file__).resolve())
    note = base + "progress ツールを呼ぶときは lang=\"other\" も渡す。"
    if not cfg.get("words"):
        note += (f"画面の固定の言葉の訳がまだ無い。この依頼に答える前に、次のJSONの値を{lang}に訳し（キーと{{}}はそのまま）、"
                 f"Bashで python3 \"{me}\" --set-words '<JSON>' を実行して保存する：{json.dumps(WORDS_TEMPLATE, ensure_ascii=False)}")
    return note


WORDS_TEMPLATE = {
    "work": "Work", "done": "Done", "reading": "Reading: {}", "editing": "Editing: {}", "searching": "Searching",
    "researching": "Researching", "delegating": "Delegating", "git": "Running git", "script": "Running a script",
    "fetch": "Fetching from the web", "check": "Checking contents", "command": "Running a command",
    "matome": "Using Matometokiya", "newtask": "Reading your new request", "external": "Using an external tool", "using": "Using {}",
    "shown": "Progress bar shown ({} steps planned)", "models_used": "Models used", "main": "Main",
    "worker": "Worker", "running": "workers still running", "approx": "~",
}


def set_words_cli(arg: str) -> None:
    """日本語・英語以外の言語の、画面の固定の言葉（訳）を保存する"""
    try:
        d = json.loads(arg)
        d = {k: str(v) for k, v in d.items() if k in WORDS_TEMPLATE}
    except Exception:
        print("JSONが読めません")
        return
    cfg = load_config()
    cfg["words"] = d
    save_config(cfg)
    print(f"画面の言葉を {len(d)} 個保存しました")


def set_lang_cli(arg: str) -> None:
    cfg = load_config()
    cfg["lang"] = arg.strip()
    cfg["lang_set"] = True
    save_config(cfg)
    print(f"言語を {arg} に設定しました")


def setup_context(cfg: dict) -> str:
    """初回設定。1つずつ聞く：最初に言語（英語で「Your language?」）、そのあとにプラン（選んだ言語で）"""
    me = str(Path(__file__).resolve())
    if not cfg.get("lang_set"):
        return (
            "【初回設定・1つ目：言語】この依頼に答える前に、AskUserQuestion で、まず言語だけを聞くこと。"
            "質問文は英語で「Your language?」。選択肢は 日本語／English／Other（自由入力。入力された言語名を使う）。プランはまだ聞かない。"
            f"答えをもらったら Bash で python3 \"{me}\" --set-lang 日本語（English や入力された言語名）を実行して保存する。"
            ""
            "日本語・English以外の言語（Other）を選ばれたときは、続けて、画面の固定の言葉をその言語に訳して保存する："
            f"python3 \"{me}\" --set-words '<JSON>'。JSONのキーと英語の元の言葉は次のとおり（キーはそのまま、値だけをその言語に訳す。{{}}はそのまま残す）：{json.dumps(WORDS_TEMPLATE, ensure_ascii=False)}。"
            "保存できたら、そのあとは選んだ言語ですべて書く。続けて、その言語で次の【プラン】を聞く（質問文も選択肢の説明もその言語に翻訳する）。\n"
            + plan_ask(me)
        )
    return plan_ask(me)


def plan_ask(me: str) -> str:
    return (
        "【初回設定・2つ目：プラン】AskUserQuestion でプランを聞くこと。選択肢：Pro／Max 5x／Max 20x／API従量（pay-as-you-go）。"
        "「残りの使用量を見てモデルを選ぶために使う」と一言添える。"
        f"答えをもらったら Bash で python3 \"{me}\" --set-plan pro ／ --set-plan max5 ／ --set-plan max20 ／ --set-plan api のどれか1つを実行して保存する。"
        "保存できたら、元の依頼に答える。\n"
    )


def decide_context(plan: str, task_line: bool = False, usage: str = "") -> str:
    """Sonnetに「中身を読んで自分で選べ」と伝える指示（毎回同じ文）"""
    p = PLANS[plan]
    lv1 = (
        "Lv1 Haiku：探す・一覧にする・要約・翻訳など、読む量は多いが考えることが少ない作業。"
        "Agentツールで subagent_type=\"omakase:haiku-worker\" に渡す。"
        "ただし数秒で答えられる一言の質問や、ファイル1つ読めば済む程度なら渡さず自分で答える（渡す手間のほうが高くつく）。\n"
        if p["lv1"] else ""
    )
    return (
        "【モデル選び】この依頼の中身を読んで、最初にどのモデルに任せるかを決め、" + first_lines(task_line) +
        "文の長さや単語ではなく、やることの難しさで決める。\n"
        + lv1 +
        "Lv2 Sonnet：ふつうの作業・質問・文章の直し・短い修正・定例・会話。自分で答える。\n"
        "Lv3 Opus：設計・原因が分からないバグ・複数ファイルにわたる実装・セキュリティ・戦略など、本当に頭を使う作業。"
        "自分では下調べをせず、最初の行動で Agentツールの subagent_type=\"omakase:opus-worker\" に渡す。"
        "すでにこの会話で使っていて同じ話題の続きなら、新しく呼ばず SendMessage でその部下に続きを頼む。\n"
        + p["opus"] + usage + DONE +
        "\n進み具合のバー：どんな依頼でも必ず出す（質問・挨拶・相づち・調べもの・ファイルを書き換えない作業も例外なし。出すか迷わない）。"
        "モデルを選んだ直後（1行目を書いたあと）に progress ツールを1回だけ呼ぶ"
        "（steps＝これから使う道具の予定の回数。道具を使わず考えて書くだけの作業は 3 とする。model＝選んだモデル名、now＝これから何をするか）。"
        "呼んだあとは、道具を使うたびにバーが自動で進むので、何度も呼ばない（見積もりが大きくずれたときだけ steps で直す）。"
        "部下に渡したときは渡した時点で自動でバーが出る。"
    )


def forced_context(lv: int, task_line: bool = False) -> str:
    """#opus などで指定されたとき。Sonnetに判断させず、そのとおりにさせる"""
    name, agent = LEVELS[lv]
    if agent is None:
        return f"【モデル振り分け】ユーザーが Lv{lv}（{name}）を指定した。部下には渡さず自分で答える。" + first_lines(task_line, name)
    return (
        f"【モデル振り分け】ユーザーが Lv{lv}（{name}）を指定した。" + first_lines(task_line, name) +
        f"このターンでは必ず Agentツールで subagent_type=\"{agent}\" に渡す。自分では下調べをしない。" + DONE
    )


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
    if cfg.get("lang") and not (cfg["lang"].startswith("日本") or cfg["lang"].lower().startswith("ja")):
        st = "on" if cfg["enabled"] else "off (no routing; the model stays as chosen with /model)"
        return f"Model routing: {st} / Plan: {PLANS[cfg['plan']]['label']} / Task line: {'yes' if cfg.get('task_line', True) else 'no'} / Language: {cfg['lang']}"
    st = "オン" if cfg["enabled"] else "オフ（振り分けしない。モデルは /model で選んだまま）"
    return f"モデル振り分け：{st}／プラン：{PLANS[cfg['plan']]['label']}／2行目（やること）：{'あり' if cfg.get('task_line', True) else 'なし'}"


def handle_command(prompt: str):
    m = re.match(r"\s*#router\b\s*(\S*)\s*(\S*)", prompt, re.I)
    if not m:
        return None
    cmd, arg = m.group(1).lower(), m.group(2).lower()
    cfg = load_config()
    if cmd == "on":
        cfg["enabled"] = True
    elif cmd == "off":
        cfg["enabled"] = False
    elif cmd == "task" and arg in ("on", "off"):
        cfg["task_line"] = arg == "on"
    elif cmd == "plan" and arg in PLANS:
        cfg["plan"] = arg
        cfg["plan_set"] = True
    elif cmd == "lang" and m.group(2):
        cfg["lang"] = m.group(2)
        cfg["lang_set"] = True
    elif cmd not in ("", "status"):
        return ("使い方：#router on ／ #router off ／ #router（今の状態）／ "
                "#router plan pro・max5・max20・api ／ #router task on・off（2行目に「やること」を書くか）／ #router lang 日本語・English")
    save_config(cfg)
    return status_text(cfg)


def set_plan_cli(arg: str) -> None:
    """初回設定で聞いたプランを保存する（Claudeがこのスクリプトを直接呼ぶ）"""
    cfg = load_config()
    if arg not in PLANS:
        print("プランは pro / max5 / max20 / api のどれかです")
        return
    cfg["plan"] = arg
    cfg["plan_set"] = True
    save_config(cfg)
    print(f"プランを {PLANS[arg]['label']} に設定しました")


FOLLOWUP = (
    "\n作業中の追加の指示：すでにバーが出ている最中に新しい指示が届いたときは、その指示を読んだらすぐ progress をもう一度呼び、"
    "steps＝新しい指示を含めた、これからの予定の回数、now＝新しい指示の作業 に直す（バーは戻らず、新しい指示に合わせて進む）。"
)

SKILL_CONTEXT = (
    "【スキル・コマンドの作業】手順はファイルで決まっているので、モデルは選び直さない。部下にも渡さず、Sonnetのまま自分で作業する。"
    "1行目に「Sonnetで作業します。」と書き、そのあと progress ツールを1回だけ呼んでバーを出す"
    "（steps＝これから使う道具の予定の回数、model＝Sonnet、now＝これから何をするか）。"
    "呼んだあとは、道具を使うたびにバーが自動で進むので、何度も呼ばない。"
)

CHAT_RE = re.compile(
    r"(こんにちは|こんにちわ|こんばんは|おはよう(ございます)?|おつかれ(さま)?(です)?|ありがとう(ございます)?|ありがと|"
    r"了解(です)?|りょうかい|ok|okay|はい|うん|いいね|なるほど|すごい|わかった|わかりました|よろしく(お願いします)?|やあ|hi|hello|thanks?)",
    re.I)


def is_chitchat(prompt: str) -> bool:
    """挨拶・相づちだけの一言。判定にも指示にも使用量を使わない"""
    t = re.sub(r"[\s、。．，,.!！?？〜~ー…w笑]+", "", prompt)
    return 0 < len(t) <= 20 and CHAT_RE.fullmatch(t) is not None


def main() -> None:
    if len(sys.argv) >= 3 and sys.argv[1] == "--set-words":
        set_words_cli(sys.argv[2])
        return
    if len(sys.argv) >= 3 and sys.argv[1] == "--set-lang":
        set_lang_cli(sys.argv[2])
        return
    if len(sys.argv) >= 3 and sys.argv[1] == "--set-plan":
        set_plan_cli(sys.argv[2].lower())
        return
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    prompt = data.get("prompt") or ""
    mark_turn_start(data.get("session_id"))
    if not prompt.strip():
        return
    head = prompt.lstrip()
    if head.startswith("/") or head.startswith("<command-message>") or head.startswith("<command-name>"):
        # スキル・スラッシュコマンド：手順がファイルで決まっているので、モデルは選ばずSonnetのまま作業する。バーは出す
        if load_config()["enabled"]:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": SKILL_CONTEXT + FOLLOWUP + lang_note(load_config())}}, ensure_ascii=False))
        return
    if head.startswith("<"):
        return  # 部下の報告・完了の知らせ・IDEの通知など、自動で届くメッセージは依頼ではない

    reply = handle_command(prompt)
    if reply is not None:
        print(json.dumps({"decision": "block", "reason": reply}, ensure_ascii=False))
        return
    cfg = load_config()
    if not cfg["enabled"]:
        return
    if is_chitchat(prompt):
        return  # 挨拶・相づちは何も足さない（使用量の節約。バーも出さない）
    cur = current_model(data.get("session_id")) or last_model_in(data.get("transcript_path"))
    if cur and "sonnet" not in cur.lower():
        # Sonnet以外を自分で選んでいるときは、そのモデルに全部任せる（振り分けしない）
        print(json.dumps({"systemMessage": f"[{cur.replace('claude-', '').split('-')[0].capitalize()} を選択中] 自動振り分けはお休み（Sonnetに戻すと再開）"},
                         ensure_ascii=False))
        return

    m = re.search(r"#(haiku|sonnet|opus|lv[123])\b", prompt.lower())
    if m:
        tag = m.group(1)
        lv = {"haiku": 1, "sonnet": 2, "opus": 3}.get(tag) or int(tag[-1])
        ctx, how = forced_context(lv, cfg.get("task_line", True)), f"手動指定 Lv{lv}"
    else:
        ctx, how = decide_context(cfg["plan"], cfg.get("task_line", True), usage_context(load_usage())), "Sonnetが判定"

    if not cfg.get("plan_set") or not cfg.get("lang_set"):
        ctx = setup_context(cfg) + ctx
    ctx += FOLLOWUP + lang_note(cfg)
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            head = prompt.strip().replace("\n", " ")[:40]
            f.write(f"{datetime.now():%Y-%m-%d %H:%M}\t{how}\t{head}\n")
    except Exception:
        pass

    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ctx}},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
