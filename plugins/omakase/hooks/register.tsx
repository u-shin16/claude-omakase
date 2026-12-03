import type { Register } from 'claude-code'

import type { Progress } from '../types'

const progress = { plugin: 'omakase', key: 'progress' } as const

const BAR_WIDTH = 20
const TOOL = 'mcp__omakase__progress'

export const register: Register = (on) => {
  on('session.start', async ($, e, next) => {
    await $.tool.register({
      name: 'progress',
      description: [
        '作業の進み具合（％）と、いまやっていることを、入力欄の上のバーに出す。',
        '3手以上かかる作業のときだけ呼ぶ。始めに percent=0 と now（これから何をするか）、区切りごとに（多くても合計5回）、最後に percent=100。',
        'percent は残りの手数から見積もった目安でよい。一言で答えられる質問や1手で終わる作業では呼ばない（呼ぶほうが遅くなる）。',
      ].join(' '),
      inputSchema: {
        type: 'object',
        properties: {
          percent: { type: 'integer', minimum: 0, maximum: 100, description: '進み具合の目安（0〜100）' },
          now: { type: 'string', description: 'いまやっていること（20字ほど）' },
        },
        required: ['percent'],
      },
      isDeferred: false,
    })
    return next(e)
  })

  // モデルが知らせた％をバーに出す
  on('tool.call', { tool: TOOL }, async ($, e, next) => {
    const percent = Math.max(0, Math.min(100, Math.round(Number(e.percent) || 0)))
    const { value = null } = await $.state.get(progress)
    const now = typeof e.now === 'string' ? e.now : ''
    const value2: Progress = { percent, now, tools: value ? value.tools : 0 }
    await $.state.set(progress, value2)
    return { result: `進み具合を${percent}%にしました` }
  })

  // 作業リスト（TodoWrite）がある環境では、％が未報告のときだけ完了数から出す
  on('tool.call', { tool: 'TodoWrite' }, async ($, e, next) => {
    const todos = e.todos
    const total = todos.length
    const done = todos.filter((t) => t.status === 'completed').length
    const doing = todos.find((t) => t.status === 'in_progress')
    const { value = null } = await $.state.get(progress)
    if (total > 0) {
      await $.state.set(progress, {
        percent: Math.round((done / total) * 100),
        now: doing ? doing.activeForm : '',
        tools: value ? value.tools : 0,
      })
    }
    return next(e)
  })

  // 道具を使った回数を数える（％が未報告のときの「動いている」表示に使う）
  on('tool.call', async ($, e, next) => {
    const { value = null } = await $.state.get(progress)
    await $.state.set(progress, {
      percent: value ? value.percent : null,
      now: value ? value.now : '',
      tools: (value ? value.tools : 0) + 1,
    })
    return next(e)
  })

  // 新しい依頼が来たら前のバーを消す
  on('prompt.submit', async ($, e, next) => {
    await $.state.set(progress, null)
    return next(e)
  })

  // 作業が終わったら100%にして「完了」を出す（次の依頼で消える）
  on('turn.complete', async ($, e, next) => {
    const { value = null } = await $.state.get(progress)
    if (value !== null && value.percent !== null) {
      await $.state.set(progress, { percent: 100, now: '完了', tools: value.tools })
    }
    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const { value = null } = await $.state.get(progress)
    if (value === null || e.props.hasSurvey) {
      return next(e)
    }
    const { Box, Text } = $.ui.resolve(e)
    if (value.percent === null) {
      return (
        <Box>
          <Text dimColor>作業中… 道具を{value.tools}回使いました</Text>
        </Box>
      )
    }
    const filled = Math.round((value.percent / 100) * BAR_WIDTH)
    const bar = '█'.repeat(filled) + '░'.repeat(BAR_WIDTH - filled)
    return (
      <Box>
        <Text>
          作業 {bar} {value.percent}%{value.now ? `  ${value.now}` : ''}
        </Text>
      </Box>
    )
  })
}
