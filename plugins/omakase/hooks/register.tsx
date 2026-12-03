import type { Register } from 'claude-code'

import type { Info } from '../types'

const info = { plugin: 'omakase', key: 'info' } as const
const shown = { plugin: 'omakase', key: 'shown' } as const

const BAR_WIDTH = 30
const TICK_MS = 50 // 1%ずつ進める間隔。0→100で約5秒
const TOOL = 'mcp__omakase__progress'

export const register: Register = (on) => {
  on('session.start', async ($, e, next) => {
    await $.tool.register({
      name: 'progress',
      description: [
        '作業の進み具合（％）と、いまやっていることを、入力欄の上のバーに出す。',
        'モデルを選んだあと、3手以上かかる作業のときだけ呼ぶ。始めに percent=0 と model（選んだモデル名）と now（これから何をするか）、区切りごとに（多くても合計5回）、最後に percent=100。',
        'percent は残りの手数から見積もった目安でよい。一言で答えられる質問や1手で終わる作業では呼ばない（呼ぶほうが遅くなる）。',
      ].join(' '),
      inputSchema: {
        type: 'object',
        properties: {
          percent: { type: 'integer', minimum: 0, maximum: 100, description: '進み具合の目安（0〜100）' },
          now: { type: 'string', description: 'いまやっていること（20字ほど）' },
          model: { type: 'string', description: '選んだモデル名（Opus・Haiku・Sonnet）' },
        },
        required: ['percent'],
      },
      isDeferred: false,
    })

    // 表示する数字を、目標に向かって1%ずつ進める。動かすものが無いときは何も書かない
    $.clock.every(TICK_MS, async () => {
      const { value: cur = null } = await $.state.get(info)
      if (cur === null || cur.target === null) {
        return
      }
      const { value: now = 0 } = await $.state.get(shown)
      if (now < cur.target) {
        await $.state.set(shown, now + 1)
      } else if (now > cur.target) {
        await $.state.set(shown, cur.target)
      }
    })

    return next(e)
  })

  // モデルが知らせた％を、目標にする
  on('tool.call', { tool: TOOL }, async ($, e, next) => {
    const percent = Math.max(0, Math.min(100, Math.round(Number(e.percent) || 0)))
    const { value: cur = null } = await $.state.get(info)
    await $.state.set(info, {
      target: percent,
      model: typeof e.model === 'string' && e.model ? e.model : cur ? cur.model : '',
      now: typeof e.now === 'string' ? e.now : '',
      tools: cur ? cur.tools : 0,
    })
    return { result: `進み具合を${percent}%にしました` }
  })

  // 作業リスト（TodoWrite）がある環境では、完了した項目の割合を目標にする
  on('tool.call', { tool: 'TodoWrite' }, async ($, e, next) => {
    const todos = e.todos
    const total = todos.length
    const done = todos.filter((t) => t.status === 'completed').length
    const doing = todos.find((t) => t.status === 'in_progress')
    const { value: cur = null } = await $.state.get(info)
    if (total > 0) {
      await $.state.set(info, {
        target: Math.round((done / total) * 100),
        model: cur ? cur.model : '',
        now: doing ? doing.activeForm : '',
        tools: cur ? cur.tools : 0,
      })
    }
    return next(e)
  })

  // 道具を使った回数を数える（％が未報告のときの「動いている」表示に使う）
  on('tool.call', async ($, e, next) => {
    const { value: cur = null } = await $.state.get(info)
    await $.state.set(info, {
      target: cur ? cur.target : null,
      model: cur ? cur.model : '',
      now: cur ? cur.now : '',
      tools: (cur ? cur.tools : 0) + 1,
    })
    return next(e)
  })

  // 部下（Opus・Haiku）に渡した瞬間が「モデルが選ばれた」とき。ここでバーを出す
  on('tool.call', { tool: 'Agent' }, async ($, e, next) => {
    const type = String(e.subagent_type ?? '')
    const model = /opus/i.test(type) ? 'Opus' : /haiku/i.test(type) ? 'Haiku' : ''
    if (model !== '') {
      const { value: cur = null } = await $.state.get(info)
      await $.state.set(info, {
        target: cur ? cur.target : null,
        model,
        now: typeof e.description === 'string' ? e.description : '',
        tools: cur ? cur.tools : 0,
      })
    }
    return next(e)
  })

  // 新しい依頼が来たら前のバーを消す
  on('prompt.submit', async ($, e, next) => {
    await $.state.set(info, null)
    await $.state.set(shown, 0)
    return next(e)
  })

  // 作業が終わったら目標を100%にする（数字は1%ずつ追いつく。次の依頼で消える）
  on('turn.complete', async ($, e, next) => {
    const { value: cur = null } = await $.state.get(info)
    if (cur !== null && cur.target !== null) {
      await $.state.set(info, { target: 100, model: cur.model, now: '完了', tools: cur.tools })
    }
    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const { value: cur = null } = await $.state.get(info)
    if (cur === null || e.props.hasSurvey) {
      return next(e)
    }
    const { Text } = $.ui.resolve(e)
    if (cur.target === null) {
      return (
        <Text dimColor>
          作業中{cur.model ? ` [${cur.model}]` : ''}… {cur.now ? `${cur.now}（` : '（'}道具を{cur.tools}回使いました）
        </Text>
      )
    }
    const { value: pct = 0 } = await $.state.get(shown)
    const filled = Math.round((pct / 100) * BAR_WIDTH)
    // 文字ではなく背景色で塗るので、ブロック同士のすき間が出ず、つながった1本のバーになる
    return (
      <Text>
        作業{cur.model ? ` [${cur.model}]` : ''}{' '}
        <Text backgroundColor="#3fb950">{' '.repeat(filled)}</Text>
        <Text backgroundColor="#3a3f47">{' '.repeat(BAR_WIDTH - filled)}</Text> {pct}%
        {cur.now ? `  ${cur.now}` : ''}
      </Text>
    )
  })
}
