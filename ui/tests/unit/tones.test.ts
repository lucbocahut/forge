import { describe, it, expect } from 'vitest'
import { TONE_BADGE } from '../../app/utils/tones'

describe('tone maps', () => {
  it('pair each tone with a badge colour', () => {
    expect(TONE_BADGE).toEqual({ ok: 'primary', warn: 'warning', muted: 'neutral' })
  })
})
