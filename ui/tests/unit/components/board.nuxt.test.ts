// @vitest-environment nuxt
import { readFileSync } from 'node:fs'
import { flushPromises } from '@vue/test-utils'
import { mockNuxtImport, mountSuspended } from '@nuxt/test-utils/runtime'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import BoardFrame from '../../../app/components/BoardFrame.vue'
import BoardPage from '../../../app/pages/index.vue'
import type { Board } from '../../../app/utils/board'

const sample = () => JSON.parse(readFileSync(`${process.cwd()}/tests/e2e/fixtures/default/board.json`, 'utf8')) as Board
const { get, act } = vi.hoisted(() => ({ get: vi.fn(), act: vi.fn() }))
mockNuxtImport('useForgeApi', () => () => ({ get, act, token: { value: '' } }))

const frame = (id: string, props = {}) => mountSuspended(BoardFrame, {
  props: { work: sample().works.find(work => work.id === id)!, now: 1790000060, ...props },
})

describe('one Work', () => {
  it('names a group, and leaves a single issue as just its box', async () => {
    const group = await frame('w-90'), single = await frame('w-1')
    expect(group.get('h3').text()).toBe('Clearer receipts')
    expect(group.findAll('a').map(link => link.attributes('href'))).toEqual(['https://github.com/example/shop/issues/52', 'https://github.com/example/shop/issues/55'])
    expect(single.find('h3').exists()).toBe(false)
    expect(single.text()).toContain('ready · setup')
  })
  it('shows the worker and checks in words, and opens to its runs and pull request', async () => {
    const wrapper = await frame('w-2')
    expect(wrapper.get('[data-frame-line]').text()).toContain('builder · 2nd run')
    expect(wrapper.get('[data-check="review"]').text()).toBe('reviewneeds changes')
    expect(wrapper.find('[data-check="mac"]').exists()).toBe(false)
    expect(wrapper.find('[data-frame-inside]').exists()).toBe(false)
    await wrapper.setProps({ open: true })
    expect(wrapper.get('[data-frame-line]').attributes('aria-expanded')).toBe('true')
    expect(wrapper.findAll('[data-frame-inside] li').map(row => row.text())).toEqual(['builder · 2nd run1 min', 'reviewerdone · 10 min', 'builderdone · 40 min'])
    expect(wrapper.get('[data-frame-inside] a').attributes('href')).toBe('https://github.com/example/shop/pull/34')
  })
  it('says Forge is fixing a missing tool, and never asks about it', async () => {
    const wrapper = await frame('w-3')
    expect(wrapper.text()).toContain('Forge is fixing this')
    expect(wrapper.text()).not.toContain('database')
    expect(wrapper.find('[data-ask]').exists()).toBe(false)
  })
  it('asks one question, the recommended answer first, details folded', async () => {
    const wrapper = await frame('w-4')
    expect(wrapper.findAll('[data-answer]').map(button => button.attributes('data-answer'))).toEqual(['new', 'old', 'drop'])
    expect(wrapper.get('[data-question]').text()).toBe('“Pause warnings at night” now also covers weekends. Build it that way?')
    expect(wrapper.findAll('[data-answer] > span:first-child').map(label => label.text()))
      .toEqual(['Yes, build the new version (recommended)', 'No, keep what I approved', 'Drop this work'])
    expect(wrapper.findAll('[data-box]').map(box => box.text().endsWith('changed'))).toEqual([false, false, true])
    expect(wrapper.get('details').attributes('open')).toBeUndefined()
    await wrapper.get('[data-answer="old"]').trigger('click')
    expect(wrapper.emitted('answer')).toEqual([['old']])
  })
})

describe('the board', () => {
  beforeEach(() => { get.mockReset(); act.mockReset(); clearNuxtData(); useResources().invalidate(() => true, true) })

  it('sends the exact question and answer once, then moves the frame', async () => {
    const after = sample()
    Object.assign(after.works.find(work => work.id === 'w-4')!, { state: 'building', ask: null })
    get.mockResolvedValueOnce(sample()).mockResolvedValue(after)
    let done = () => {}
    act.mockReturnValue(new Promise<void>(resolve => { done = resolve }))
    const wrapper = await mountSuspended(BoardPage)
    await flushPromises()
    expect(wrapper.findAll('h2').map(title => title.text())).toEqual(['Planned', 'Building', 'Checking', 'Waiting for you', 'Finished'])
    await wrapper.get('[data-answer="new"]').trigger('click')
    await wrapper.get('[data-answer="old"]').trigger('click')
    expect(act.mock.calls).toEqual([['/api/works/w-4/answer', { ask_id: 'ask-1', answer_id: 'new' }]])
    done(); await flushPromises(); await flushPromises()
    expect(wrapper.find('[data-place="building"] [data-work="w-4"]').exists()).toBe(true)
    expect(wrapper.get('[aria-live]').text()).toBe('Stock warnings: Building')
    wrapper.unmount()
  })
  it('keeps the question and says why when an answer is refused', async () => {
    get.mockResolvedValue(sample()); act.mockRejectedValue(new Error('Try again.'))
    const wrapper = await mountSuspended(BoardPage)
    await flushPromises()
    await wrapper.get('[data-answer="new"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe('Try again.')
    expect(wrapper.get('[data-answer="new"]').attributes('aria-disabled')).toBe('false')
    wrapper.unmount()
  })
})
