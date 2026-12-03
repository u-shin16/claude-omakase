export type Info = {
  /** バーが向かう先（0〜100）。まだ決まっていなければ null */
  target: number | null
  /** モデルが見積もった、これから使う道具の回数。分からなければ null */
  total: number | null
  /** この依頼で使った道具の回数（progress 自身は数えない） */
  tools: number
  /** 選ばれたモデル名（Opus・Haiku・Sonnet など）。分からなければ空 */
  model: string
  /** いまやっていること */
  now: string
}

declare module 'claude-code' {
  interface PluginState {
    omakase: { info: Info | null; shown: number }
  }
}
