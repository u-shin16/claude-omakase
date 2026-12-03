import type { Register } from 'claude-code'

import type { Info } from '../types'

const info = { plugin: 'omakase', key: 'info' } as const
const shown = { plugin: 'omakase', key: 'shown' } as const

const BAR_WIDTH = 24
const TICK_MS = 40 // 表示の更新間隔
const CREEP_MS = 120 // 道具を使っていない間（考え中）に、次の区切りへ向けて1%進める間隔
const TOOL = 'mcp__omakase__progress'
const DEFAULT_STEPS: Record<string, number> = { Opus: 15, Haiku: 8, Sonnet: 10 } // 予定の回数が分からないときの仮の値
const MAX_AUTO = 85 // 道具の回数・作業リストで進むのは85%まで。100%は作業が終わったとき

// 道具を使うたびにバーを進める。数字は予定の回数に対する割合なので、実際の進み具合の目安にとどまる
const targetOf = (tools: number, total: number): number => Math.min(MAX_AUTO, Math.round((tools / total) * 100))

// 表示の状態はこのモジュールの変数にも持つ（毎回 state を読むと遅いため）。書き込みは state にも反映する
let cache: Info | null = null
let now = 0
let creepAcc = 0
let mainTurn = '' // 本体（部下ではない）の、いまのターンの id
let dismissed = false // ×で閉じたか（次の本体のターンまで、出し直さない）
let ja = true // 画面の言葉：日本語か、それ以外（英語）か
// 画面の固定の言葉。日本語と英語は内蔵。ほかの言語は、導入時に選んだ言語の訳（config.json の words）を使う
const JA_WORDS: Record<string, string> = {
  work: '作業', done: '完了', reading: '読んでいる：{}', editing: '書き換えている：{}', searching: '探している',
  researching: '調べている', delegating: '部下に任せている', git: 'Gitを操作している', script: 'スクリプトを動かしている',
  fetch: 'ネットから取っている', check: '中身を確認している', command: 'コマンドを動かしている',
  matome: 'まとめときやを操作している', newtask: '新しい指示を確認している', external: '外部のツールを使っている', using: '{}を使っている', shown: 'バーを出しました（予定{}回）',
}
const EN_WORDS: Record<string, string> = {
  work: 'Work', done: 'Done', reading: 'Reading: {}', editing: 'Editing: {}', searching: 'Searching',
  researching: 'Researching', delegating: 'Delegating', git: 'Running git', script: 'Running a script',
  fetch: 'Fetching from the web', check: 'Checking contents', command: 'Running a command',
  matome: 'Using Matometokiya', newtask: 'Reading your new request', external: 'Using an external tool', using: 'Using {}', shown: 'Progress bar shown ({} steps planned)',
}
let words: Record<string, string> | null = null // 日本語・英語以外の言語の訳
const w = (key: string, arg = ''): string => {
  const table = ja ? JA_WORDS : EN_WORDS
  const text = (!ja && words && typeof words[key] === 'string' && words[key]) || table[key] || key
  return text.replace('{}', arg)
}
let finished = false // 前のターンが終わって、バーが100%になっているか

async function put($: any, value: Info | null) {
  if (dismissed && value !== null) {
    return
  }
  // 作業が終わるまでは、どこから指定されても95%まで。100%は終わったときだけ
  if (value !== null && value.target !== null && !finished && value.target > MAX_AUTO) {
    value = { ...value, target: MAX_AUTO }
  }
  cache = value
  await $.state.set(info, value)
}

// バツボタン：バーを閉じる。同じ作業の間は出し直さない
async function closeBar($: any) {
  dismissed = true
  now = 0
  creepAcc = 0
  await put($, null)
  await $.state.set(shown, 0)
}

// 次の作業が始まったとき：前のバーを消し、閉じた印も外す
async function clearBar($: any) {
  dismissed = false
  finished = false
  now = 0
  creepAcc = 0
  await put($, null)
  await $.state.set(shown, 0)
}

// 残りの使用量（5時間枠・7日枠）を、振り分けのスクリプトが読めるようにファイルへ書く
async function saveUsage($: any) {
  try {
    const home = await $.env.get('HOME')
    if (!home) {
      return
    }
    const usage = await $.session.usage()
    const at = await $.clock.now()
    await $.fs.write(`${home}/.claude/omakase/usage.json`, JSON.stringify({ at, rateLimits: usage.rateLimits }))
  } catch {
    // 使用量が読めない環境（API従量など）では、書かないだけ。バーや振り分けは止めない
  }
}

// いま使っている道具から、「いまの作業」を短い言葉にする（モデルの返事を待たずに、その場で作る）
const short = (t: string, n = 22): string => (t.length > n ? `${t.slice(0, n - 1)}…` : t)
// 表示の幅（全角は2）で切る。作業名が長くて折り返すと、×ボタンの位置が上下に動くため
const fit = (t: string, max = 28): string => {
  let width = 0
  let out = ''
  for (const ch of t.replace(/\s+/g, ' ')) {
    const cw = /[\u1100-\u115F\u2E80-\uA4CF\uAC00-\uD7A3\uF900-\uFAFF\uFE30-\uFE6F\uFF00-\uFF60\uFFE0-\uFFE6]/.test(ch) ? 2 : 1
    if (width + cw > max - 1) {
      return `${out}…`
    }
    width += cw
    out += ch
  }
  return out
}
const base = (path: unknown): string => String(path ?? '').split('/').pop() || ''

function labelOf(tool: string, input: Record<string, unknown>): string {
  switch (tool) {
    case 'Read':
      return short(w('reading', base(input.file_path)))
    case 'Edit':
    case 'Write':
    case 'NotebookEdit':
      return short(w('editing', base(input.file_path)))
    case 'Grep':
    case 'Glob':
      return w('searching')
    case 'WebFetch':
    case 'WebSearch':
      return w('researching')
    case 'Agent':
      return short(typeof input.description === 'string' && input.description ? input.description : w('delegating'))
    case 'Bash': {
      // モデルが付けた短い説明があれば、それを使う。なければ、コマンドの種類から
      if (typeof input.description === 'string' && input.description) {
        return short(input.description)
      }
      const cmd = String(input.command ?? '').trim().split(/\s+/)[0]
      if (cmd === 'git') return w('git')
      if (/^python3?$|^node$|^sh$|^bash$/.test(cmd)) return w('script')
      if (cmd === 'curl') return w('fetch')
      if (/^(ls|cat|head|tail|grep|find|sed|awk)$/.test(cmd)) return w('check')
      return w('command')
    }
    default:
      if (tool.startsWith('mcp__matometokiya')) return w('matome')
      if (tool.startsWith('mcp__')) return w('external')
      return short(w('using', tool))
  }
}

// 表示する数字を、目標に向かって1%ずつ進める。道具が止まっている間は、次の区切りに向けてゆっくり進める。
// 途中で止まっても、次のターンの始まりで作り直せるよう、タイマーは取っておく
let timer: { cancel: () => void } | null = null

function startTicker($: any) {
  if (timer !== null) {
    timer.cancel()
  }
  timer = $.clock.every(TICK_MS, async () => {
    try {
      // モジュールが読み込み直されて変数が消えていたら、state から取り戻す
      if (cache === null) {
        const { value: saved = null } = await $.state.get(info)
        if (saved === null) {
          return
        }
        cache = saved
        const { value: shownNow = 0 } = await $.state.get(shown)
        now = shownNow
      }
      const cur = cache
      if (cur === null || cur.target === null) {
        return
      }
      let moved = now
      if (now < cur.target) {
        moved = Math.min(cur.target, now + (finished ? 2 : 1)) // 終わったあとは少し速く、でも飛ばさず追いつく
        creepAcc = 0
      } else if (cur.target < 100) {
        // 目標に着いている（または目標より先に進んでいる）間も、考え中は止まらず少しずつ進める。バーは戻さない
        creepAcc += TICK_MS
        // 予定の回数がまだ分からないうちも（考え中でも）止まらず、30%までは進める
        const limit = cur.total !== null ? Math.max(30, Math.min(MAX_AUTO, targetOf(cur.tools + 1, cur.total)) - 1) : 30
        if (creepAcc >= CREEP_MS && now < limit) {
          moved = now + 1
          creepAcc = 0
        } else if (creepAcc >= (now < 80 ? 600 : 3000) && now >= limit && now < 90) {
          // 区切りに着いたあとも、長く考えている間は止まらず、ゆっくり進める（80%まで）
          moved = now + 1
          creepAcc = 0
        }
      }
      if (moved !== now) {
        now = moved
        await $.state.set(shown, now)
      }
    } catch {
      // 1回の失敗で止まらないようにする
    }
  })
}

export const register: Register = (on) => {
  on('session.start', async ($, e, next) => {
    await saveUsage($)
    // 導入時に選んだ言語を、設定ファイルから読む（読めない環境では日本語のまま。あとで progress の lang で上書きされる）
    try {
      const home = await $.env.get('HOME')
      const text = await $.fs.read(`${home}/.claude/omakase/config.json`)
      const lang = String(JSON.parse(String(text)).lang ?? '')
      ja = lang === '' || lang.startsWith('日本') || lang.toLowerCase().startsWith('ja')
      const saved = JSON.parse(String(text)).words
      words = saved && typeof saved === 'object' ? saved : null
    } catch {
      // 読めなければ、そのまま
    }
    await $.tool.register({
      name: 'progress',
      description: [
        '作業の進み具合をバーに出す。極端に短い依頼（一言で答えられる質問・1手で終わる作業・挨拶）以外は、ファイルを書き換えなくても、モデルを選んだ直後に1回呼ぶ。',
        'steps＝これから使う道具（ファイルを読む・書く・コマンドを動かす等）の予定の回数。呼んだあとは、道具を使うたびにバーが自動で進むので、何度も呼ばなくてよい。',
        '見積もりが大きくずれたときだけ、steps か percent で直す。',
      ].join(' '),
      inputSchema: {
        type: 'object',
        properties: {
          steps: { type: 'integer', minimum: 1, maximum: 60, description: 'これから使う道具の予定の回数' },
          model: { type: 'string', description: '選んだモデル名（Opus・Haiku・Sonnet）' },
          now: { type: 'string', description: 'いまやっていること（20字ほど）' },
          lang: { type: 'string', description: '画面の言葉。日本語なら ja、それ以外は en' },
          percent: { type: 'integer', minimum: 0, maximum: 100, description: '任意。進み具合を直接指定する（見積もりを直すとき）' },
        },
        required: ['steps'],
      },
      isDeferred: false,
    })

    startTicker($)

    return next(e)
  })

  // モデルが知らせた予定の回数（と、直接指定の％）を受け取る
  on('tool.call', { tool: TOOL }, async ($, e, next) => {
    if (typeof e.lang === 'string' && e.lang) {
      ja = e.lang.toLowerCase().startsWith('ja')
    }
    const steps = Math.max(1, Math.min(60, Math.round(Number(e.steps) || 1)))
    const tools = cache ? cache.tools : 0
    // steps は「これから使う回数」。すでに使った分を足して、全体の予定にする
    const total = tools + steps
    const hasPercent = e.percent !== undefined && e.percent !== null
    const percent = hasPercent ? Math.max(0, Math.min(100, Math.round(Number(e.percent) || 0))) : null
    const wanted = percent !== null ? percent : targetOf(tools, total)
    await put($, {
      // バーは戻らない。追加の指示で見積もり直しても、いまより低くはしない
      target: Math.max(cache && cache.target !== null ? cache.target : 0, wanted),
      total,
      tools,
      model: typeof e.model === 'string' && e.model ? e.model : cache ? cache.model : '',
      now: typeof e.now === 'string' && e.now ? e.now : cache ? cache.now : '',
    })
    return { result: w('shown', String(steps)) }
  })

  // 返事が流れてくる途中で見つけて、すぐにバーを出す（返事や部下への依頼文が書き終わるのを待たない）
  //  ・1行目の「Opus（または Haiku）で作業します。」が流れた瞬間に、モデル名つきで出す
  //  ・最初の道具の呼び出しが始まった瞬間にも出す（書き換え・調べものの開始）
  on('turn.step', async function* ($, e, next) {
    let seen = ''
    let chosen = ''
    for await (const c of next(e)) {
      if (cache === null) {
        if (c.kind === 'text') {
          seen += c.text
          const m = seen.match(/^[^\n]*?(Haiku|Sonnet|Opus)/)
          if (m) {
            chosen = m[1]
            // Sonnet は会話だけで終わることが多いので、ここでは出さない（最初の道具の開始で出す）
            if (chosen !== 'Sonnet') {
              await put($, { target: 0, total: DEFAULT_STEPS[chosen], tools: 0, model: chosen, now: '' })
            }
          }
        } else if (c.kind === 'tool' && c.name !== TOOL) {
          await put($, { target: 0, total: DEFAULT_STEPS[chosen || 'Sonnet'], tools: 0, model: chosen, now: labelOf(c.name, {}) })
        }
      }
      yield c
    }
  })

  // 道具を使うたびに、その場でバーを進める（モデルの返事を待たない）
  on('tool.call', async ($, e, next) => {
    if (cache !== null && cache.total !== null && e.tool !== TOOL) {
      const tools = cache.tools + 1
      // 予定より長引いたときは、予定の回数を自動で増やす（終盤でもないのに95%で止まるのを防ぐ。進み具合は最大でも約75%）
      const total = tools >= cache.total * 0.75 ? Math.ceil(tools / 0.6) : cache.total
      await put($, { ...cache, tools, total, target: targetOf(tools, total), now: labelOf(e.tool, e as Record<string, unknown>) })
    }
    return next(e)
  })

  // 作業リスト（TodoWrite）がある環境では、完了した項目の割合を目標にする
  on('tool.call', { tool: 'TodoWrite' }, async ($, e, next) => {
    const todos = e.todos
    const total = todos.length
    const done = todos.filter((t) => t.status === 'completed').length
    const doing = todos.find((t) => t.status === 'in_progress')
    if (total > 0) {
      await put($, {
        target: Math.min(MAX_AUTO, Math.round((done / total) * MAX_AUTO)),
        total: null,
        tools: cache ? cache.tools : 0,
        model: cache ? cache.model : '',
        now: doing ? doing.activeForm : '',
      })
    }
    return next(e)
  })

  // 部下（Opus・Haiku）に渡した瞬間が「モデルが選ばれた」とき。ここでバーを出す
  on('tool.call', { tool: 'Agent' }, async ($, e, next) => {
    const type = String(e.subagent_type ?? '')
    const model = /opus/i.test(type) ? 'Opus' : /haiku/i.test(type) ? 'Haiku' : ''
    if (model !== '') {
      await put($, {
        target: cache && cache.target !== null ? cache.target : 0,
        total: cache && cache.total !== null ? cache.total : DEFAULT_STEPS[model],
        tools: cache ? cache.tools : 0,
        model,
        now: typeof e.description === 'string' ? e.description : '',
      })
    }
    return next(e)
  })

  // 前の作業が終わっているなら、次の依頼を送った瞬間に消す（作業中の追加の指示では消さない）
  on('prompt.submit', async ($, e, next) => {
    if (finished || dismissed) {
      await clearBar($)
    } else if (cache !== null) {
      // 作業中に追加の指示が来た：バーの作業名を切り替える（予定の回数と作業名は、モデルが progress で直す）
      await put($, { ...cache, now: w('newtask') })
    }
    return next(e)
  })

  // 新しい作業のまとまり（ターン）が始まったときだけ、前のバーを消す。
  // ・部下（Opus・Haiku）の作業も turn.start を出すので、部下の分では消さない（消すと 0 と 1 を繰り返す）
  // ・作業中に追加の指示が来ても、前のターンが終わっていなければ、同じ作業の続きとして消さない
  on('turn.start', async ($, e, next) => {
    if (e.agentId === undefined) {
      mainTurn = e.turnId
      startTicker($)
    }
    if (e.agentId === undefined && (finished || cache === null || dismissed)) {
      await clearBar($)
    }
    return next(e)
  })

  // 作業が終わったら目標を100%にする（数字は1%ずつ追いつく。次の依頼で消える）
  on('turn.complete', async ($, e, next) => {
    await saveUsage($)
    // 部下の作業が終わっただけでは、100%にしない。本体のターンが終わったときだけ
    if (e.turnId === mainTurn && cache !== null && cache.target !== null) {
      finished = true
      now = 100 // 終わったら、一気に100%へ飛ばす
      await put($, { ...cache, target: 100, now: w('done') })
      await $.state.set(shown, 100)
    }
    return next(e)
  })

  // バーを動かすための道具の呼び出し行と結果は、会話の中に出さない（高さ0の箱で置き換える）
  on('ui.render', { component: 'ToolUse' }, ($, e, next) => {
    if (e.props.tool !== TOOL) {
      return next(e)
    }
    const { Box } = $.ui.resolve(e)
    return <Box height={0} />
  })
  on('ui.render', { component: 'ToolResult' }, ($, e, next) => {
    if (e.props.tool !== TOOL) {
      return next(e)
    }
    const { Box } = $.ui.resolve(e)
    return <Box height={0} />
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const { value: cur = null } = await $.state.get(info)
    if (cur === null || cur.target === null || e.props.hasSurvey) {
      return next(e)
    }
    const { Box, Text, Button } = $.ui.resolve(e)
    const { value: shownNow = 0 } = await $.state.get(shown)
    const pct = cur.now === w('done') ? 100 : shownNow
    const filled = Math.round((pct / 100) * BAR_WIDTH)
    // 文字ではなく背景色で塗るので、ブロック同士のすき間が出ず、つながった1本のバーになる
    return (
      <Box justifyContent="space-between">
        <Text>
          {w('work')}{cur.model ? ` [${cur.model}]` : ''}{' '}
          <Text backgroundColor="#3fb950">{' '.repeat(filled)}</Text>
          <Text backgroundColor="#3a3f47">{' '.repeat(BAR_WIDTH - filled)}</Text> {pct}%
          {cur.now ? `  ${fit(cur.now)}` : ''}
        </Text>
        <Button key="close" label="✗" onPress={() => closeBar($)}>
          <Text backgroundColor="#3a3f47"> ✗ </Text>
        </Button>
      </Box>
    )
  })
}
