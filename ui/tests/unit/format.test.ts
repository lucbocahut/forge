import { describe, it, expect } from 'vitest'
import { formatAge } from '../../app/utils/format'
describe('format', () => {
  it('ages', () => { expect(formatAge(5)).toBe('just now'); expect(formatAge(130)).toBe('2 min'); expect(formatAge(7200)).toBe('2 h'); expect(formatAge(200000)).toBe('2 d') })
})
