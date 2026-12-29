// @vitest-environment nuxt
import { describe, it, expect, vi } from 'vitest'
import { ref, computed } from 'vue'
import { mountSuspended } from '@nuxt/test-utils/runtime'
import RepositorySetupWizard from '../../../app/components/RepositorySetupWizard.vue'
const state = vi.hoisted(() => ({ current: null as any, repository: null as any }))
vi.mock('../../../app/composables/useRepository', () => ({ useRepository: () => state.repository }))
vi.mock('../../../app/composables/useInstallation', () => ({ useInstallation: () => state.current }))
function setup() {
  const now = Date.now() / 1000
  const view = ref({ available: true, complete: false, generation: 'one', started_at: now - 600, updated_at: now - 90, observed_at: now, source: 'server',
    stages: [{ id: 'environment', label: 'Build environment', status: 'complete' }, { id: 'smoke', label: 'First merge test', status: 'blocked', reason: 'The test needs another build attempt.' }],
    smoke: { status: 'pending', phase: 'review', reason: 'Review is waiting for a worker.', issue_url: 'https://github.com/example/smoke/issues/1', pull_url: 'https://github.com/example/smoke/pull/2' },
    operation: null, actions: [{ id: 'retry', label: 'Retry first merge test' }],
  })
  state.current = { view, pending: computed(() => !view.value.complete), headline: ref('Review is waiting for a worker.'), busy: ref(false), actionError: ref(''), act: vi.fn(),
    poll: { error: ref(null), stale: ref(false), refresh: vi.fn() } }
}
describe('unfinished installation', () => {
  it('blocks repository activation', async () => {
    setup()
    state.repository = Object.fromEntries(['view', 'live', 'row', 'report', 'shown', 'displayReady', 'ready', 'prepared', 'pickerRows', 'connections', 'accessDescription', 'accessNote', 'syncing', 'failed', 'hint', 'editUrl', 'downloadHref', 'downloaded', 'busy', 'checking', 'enabling', 'error', 'query'].map(key => [key, ref(null)]))
    Object.assign(state.repository, { live: ref(true), ready: ref(true), row: ref({ id: 1, name: 'example/project', enabled: false, access_ready: true, protection_ready: true, protection_status: 'ready' }), enable: vi.fn() })
    const wrapper = await mountSuspended(RepositorySetupWizard, { props: { initialRepoId: 1 }, global: { stubs: { UModal: { template: '<div><slot name="body" /><slot name="footer" /></div>' } } } })
    expect(wrapper.text()).toContain('Finish installation before enabling automation.')
    const enable = wrapper.findAll('button').find(button => button.text() === 'Enable automation')!
    expect(enable.attributes('disabled')).toBeDefined()
    await enable.trigger('click')
    expect(state.repository.enable).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
