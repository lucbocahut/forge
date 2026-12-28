import { describe, it, expect } from 'vitest'
import { approverDraft, parseLogins, sameLogins } from '../../app/utils/approvers'

describe('approver list', () => {
  it('parses logins separated by commas, spaces or lines', () => {
    expect(parseLogins('@octocat, hubot\nOctocat  forge-bot')).toEqual({ logins: ['octocat', 'hubot', 'forge-bot'], invalid: [] })
    expect(parseLogins('ok, bad_name, a.b')).toEqual({ logins: ['ok'], invalid: ['bad_name', 'a.b'] })
  })
  it('saves an empty list for anyone, and refuses an empty or invalid allowlist', () => {
    expect(approverDraft('anyone', 'ignored')).toEqual({ logins: [], error: '' })
    expect(approverDraft('list', 'octocat')).toEqual({ logins: ['octocat'], error: '' })
    expect(approverDraft('list', '  ').error).toBe('Add at least one GitHub login.')
    expect(approverDraft('list', 'octo_cat').error).toBe('Not a GitHub login: octo_cat')
  })
  it('compares lists in order', () => {
    expect(sameLogins(['a', 'b'], ['a', 'b'])).toBe(true)
    expect(sameLogins(['a', 'b'], ['b', 'a'])).toBe(false)
    expect(sameLogins([], ['a'])).toBe(false)
  })
})
