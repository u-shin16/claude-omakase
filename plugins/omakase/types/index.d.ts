export type Progress = {
  /** 0〜100。モデルが知らせた値。まだ知らせていなければ null */
  percent: number | null
  /** いまやっていること */
  now: string
  /** この依頼で使った道具の回数 */
  tools: number
}

declare module 'claude-code' {
  interface PluginState {
    omakase: { progress: Progress | null }
  }
}
