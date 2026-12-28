import { describe, it, expect } from 'vitest'
import { TONE_BADGE, TONE_TEXT } from '../../app/utils/tones'

describe('tone maps', () => {
  it('pair each tone with a text class and a badge colour', () => {
    expect(Object.keys(TONE_TEXT).sort()).toEqual(Object.keys(TONE_BADGE).sort())
    expect(TONE_BADGE).toEqual({ ok: 'primary', warn: 'warning', muted: 'neutral' })
  })
})
