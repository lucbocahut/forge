import { describe, expect, it } from 'vitest'
import { accountNeedsOperator, installationHeadline, installationPending, type InstallationView } from '../../app/utils/installation'
const base: InstallationView = { available: true, complete: false, observed_at: 100, updated_at: 80, source: 'cli', stages: [], smoke: null, operation: null, actions: [] }
describe('installation status', () => {
  it('keeps repository activation blocked until the server confirms completion', () => {
    expect(installationPending(base)).toBe(true)
    expect(installationPending({ ...base, complete: true })).toBe(false)
    expect(installationPending({ ...base, available: false })).toBe(false)
  })
  it('prioritizes a failed stage over an older pending smoke report or future steps', () => {
    expect(installationHeadline({ ...base, stages: [
      { id: 'repo', label: 'Repositories', status: 'pending' },
      { id: 'environment', label: 'Build environment', status: 'failed', error: 'Image build failed.' },
    ], smoke: { status: 'pending', reason: 'Waiting for test.' } })).toBe('Image build failed.')
  })
  it('distinguishes operator consent and repository decisions from running work', () => {
    const account = { ...base, actions: [{ id: 'connect_account' as const, label: 'Connect Codex' }] }
    expect(accountNeedsOperator(account)).toBe(true)
    expect(installationHeadline(account)).toBe('Waiting for you to connect Codex')
    expect(installationHeadline({ ...base, preparation: { status: 'waiting', stages: [], providers: [], ready: false,
      needs_operator: [{ repository: { id: 1, name: 'owner/project' }, reason: 'Rules need updating', path: '/settings/repositories' }] } })).toBe('Waiting for you to finish repository setup')
  })
})
