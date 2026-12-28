import { describe, it, expect } from 'vitest'
import { destination, warnings } from '../../app/utils/runtime'

const now = 1_000_000

describe('warnings', () => {
  const runtime = (errors: any[], actions: any[] = []) => ({ active: true, observation: { at: now - 10, errors }, actions }) as any

  it('maps each observation phase to its remediation destination', () => {
    const errors = [
      { issue: '1:824', phase: 'github', reason: 'GitHub observation or publication is unconfirmed' },
      { phase: 'capacity', reason: 'Memory headroom is too low' },
      { phase: 'runner', reason: 'The supervisor has not reported' },
      { phase: 'reconciliation', reason: 'The ledger needs reconciling' },
      { phase: 'sandbox', reason: 'Something else went wrong' },
    ]
    expect(warnings({ runtime: runtime(errors) }, now, '/')).toEqual([
      { kind: 'github', text: 'GitHub observation or publication is unconfirmed', to: '/settings/github', label: 'Open GitHub access' },
      { kind: 'capacity', text: 'Memory headroom is too low', to: '/settings', label: 'Open worker capacity' },
      { kind: 'runner', text: 'The supervisor has not reported', to: '/setup-help#host-installation', label: 'Check service setup' },
      { kind: 'reconciliation', text: 'The ledger needs reconciling', to: '/setup-help#configuration-and-recovery', label: 'Open help' },
      { kind: 'other', text: 'Something else went wrong', to: '/setup-help', label: 'Open help' },
    ])
  })

  it('never points a warning at the route it is displayed on', () => {
    const out = warnings({ runtime: runtime([{ phase: 'capacity', reason: 'Memory headroom is too low' }]) }, now, '/settings')
    expect(out[0]).toMatchObject({ to: '/settings#worker-capacity', label: 'Open worker capacity' })
    expect(destination('other', '/setup-help')).toEqual({ to: '', label: '' })
  })

  it('explains missing and invalid planning evidence as distinct failures', () => {
    const errors = [
      { phase: 'planning', reason: 'triage_result_missing' },
      { phase: 'planning', reason: 'triage_result_invalid' },
      { phase: 'planning', reason: 'triage_worker_unsuccessful' },
    ]
    expect(warnings({ runtime: runtime(errors) }, now, '/').map(item => item.text)).toEqual([
      'The planning worker finished without a result.',
      'The planning worker returned an invalid result.',
      'The planning worker could not complete its proposal.',
    ])
  })

  it('dedupes identical reasons and surfaces rejected actions', () => {
    const errors = [
      { phase: 'github', reason: 'GitHub observation or publication is unconfirmed' },
      { phase: 'github', reason: 'GitHub observation or publication is unconfirmed' },
    ]
    const actions = [
      { id: 'r1', action: 'stop', target: 'job-1', reason: 'Stuck', status: 'rejected', error: 'Worker already stopped' },
      { id: 'r2', action: 'stop', target: 'job-1', reason: 'Stuck', status: 'pending' },
    ]
    const out = warnings({ runtime: runtime(errors, actions) }, now, '/')
    expect(out).toHaveLength(2)
    expect(out[1]).toEqual({ kind: 'other', text: 'Action could not be applied: Worker already stopped', to: '/setup-help', label: 'Open help' })
  })

  it('surfaces a failed onboarding check as a runner warning', () => {
    const out = warnings({ runtime: null, onboarding: { error: 'Sandbox verification failed', checks: { runner: 'failed' } } as any }, now, '/')
    expect(out).toEqual([{ kind: 'runner', text: 'Sandbox verification failed', to: '/settings/harnesses', label: 'Open coding accounts' }])
  })
})
