export type Info = {
  /** モデルが知らせた進み具合（0〜100）。まだ知らせていなければ null */
  target: number | null
  /** いまやっていること */
  now: string
  /** この依頼で使った道具の回数 */
  tools: number
}

declare module 'claude-code' {
  interface PluginState {
    omakase: { info: Info | null; shown: number }
  }
}
