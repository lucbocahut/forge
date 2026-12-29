// @vitest-environment nuxt
import { readFileSync } from 'node:fs'
import { DOMWrapper, enableAutoUnmount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { mockNuxtImport, mountSuspended } from '@nuxt/test-utils/runtime'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import BoardFrame from '../../../app/components/BoardFrame.vue'
import BoardPage from '../../../app/pages/index.vue'
import type { Board } from '../../../app/utils/board'

const sample = () => JSON.parse(readFileSync(`${process.cwd()}/tests/e2e/fixtures/default/board.json`, 'utf8')) as Board
const { get, act } = vi.hoisted(() => ({ get: vi.fn(), act: vi.fn() }))
mockNuxtImport('useForgeApi', () => () => ({ get, act, token: { value: '' } }))

const frame = (id: string, props = {}) => mountSuspended(BoardFrame, {
  props: { work: sample().works.find(work => work.id === id)!, now: 1790000060, ...props },
})

// The dialog is drawn at the end of the page, outside its frame.
const page = () => new DOMWrapper(document.body)
async function ask(wrapper: VueWrapper<any>) {
  await wrapper.get('[data-open-answers]').trigger('click')
  await flushPromises()
}
enableAutoUnmount(afterEach)

describe('one Work', () => {
  it('names a group, and leaves a single issue as just its box', async () => {
    const group = await frame('w-90'), single = await frame('w-1')
    expect(group.get('h3').text()).toBe('Clearer receipts')
    expect(group.findAll('a').map(link => link.attributes('href'))).toEqual(['https://github.com/example/shop/issues/52', 'https://github.com/example/shop/issues/55'])
    expect(single.find('h3').exists()).toBe(false)
    expect(single.text()).toContain('approved at setup')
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
  it('says in words, never as a passed check, that GitHub runs no tests', async () => {
    const work = sample().works.find(work => work.id === 'w-2')!
    const note = 'No tests on GitHub; the <b>reviewer</b> ran them'
    const without = await frame('w-2', { open: true, work: { ...work, checks: { ...work.checks, tests: null }, tests_note: note } })
    expect(without.find('[data-check="tests"]').exists()).toBe(false)
    expect(without.get('[data-untested]').text()).toBe('no tests on GitHub')
    expect(without.get('[data-untested]').element.nextElementSibling!.getAttribute('data-check')).toBe('review')
    expect(without.get('[data-tests-note]').text()).toBe(note)
    for (const shown of ['[data-untested]', '[data-tests-note]']) expect(without.get(shown).html()).not.toMatch(/mint|<b>/)
    const tested = await frame('w-2', { open: true })
    expect(tested.get('[data-check="tests"]').text()).toBe('testspassed')
    expect(tested.find('[data-untested], [data-tests-note]').exists()).toBe(false)
  })
  it('says Forge is fixing a missing tool, and never asks about it', async () => {
    const wrapper = await frame('w-3')
    expect(wrapper.text()).toContain('Forge is fixing this')
    expect(wrapper.text()).not.toContain('database')
    expect(wrapper.find('[data-ask]').exists()).toBe(false)
  })
  it('asks one question, the recommended answer first, details folded', async () => {
    const wrapper = await frame('w-4')
    expect(page().find('[data-answer]').exists()).toBe(false)
    await ask(wrapper)
    expect(page().get('[role="dialog"]').text()).toContain('“Pause warnings at night” now also covers weekends. Build it that way?')
    expect(page().findAll('[data-answer]').map(button => button.attributes('data-answer'))).toEqual(['new', 'old', 'drop'])
    expect(wrapper.get('[data-question]').text()).toBe('“Pause warnings at night” now also covers weekends. Build it that way?')
    expect(page().findAll('[data-answer] > span:first-child').map(label => label.text()))
      .toEqual(['Yes, build the new version (recommended)', 'No, keep what I approved', 'Drop this work'])
    expect(wrapper.findAll('[data-box]').map(box => box.text().endsWith('changed'))).toEqual([false, false, true])
    expect(page().get('details').attributes('open')).toBeUndefined()
    await page().get('[data-answer="old"]').trigger('click')
    expect(wrapper.emitted('answer')).toEqual([['ask-1', 'old']])
  })
  it('closes without an answer', async () => {
    const wrapper = await frame('w-4')
    await ask(wrapper)
    expect(document.activeElement).toBe(page().get('[data-dialog-question]').element)
    await page().get('[data-dialog-footer] button').trigger('click'); await flushPromises()
    expect(page().find('[data-answer]').exists()).toBe(false)
    expect(wrapper.emitted('answer')).toBeUndefined()
  })
})

describe('what a Work is about', () => {
  const work = (changes: object) => ({ ...sample().works.find(work => work.id === 'w-1')!, ...changes })
  it('says what a planned Work needs', async () => {
    expect((await frame('w-90', { work: work({ needs: ['mac'], approved: null }) })).text()).toContain('Builds on the Mac')
  })
  it('shows the goal without issues, or when the title does not say it', async () => {
    expect((await frame('w-1', { work: work({ issues: [] }) })).get('h3').text()).toBe('Say hello on the first page')
    expect((await frame('w-1', { work: work({ goal: 'Greet people' }) })).get('h3').text()).toBe('Greet people')
  })
  it('says how it was approved in plain words', async () => {
    for (const [approved, words] of [['ready', 'ready'], ['board', 'approved'], ['setup', 'approved at setup']])
      expect((await frame('w-1', { work: work({ approved }) })).get('[data-frame-line]').text()).toBe(words)
  })
  it('keeps the spaces of the details', async () => {
    await ask(await frame('w-4'))
    expect(page().get('[data-details]').classes()).toContain('whitespace-pre-wrap')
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
    await ask(wrapper)
    await page().get('[data-answer="new"]').trigger('click')
    await page().get('[data-answer="old"]').trigger('click')
    expect(act.mock.calls).toEqual([['/api/works/w-4/answer', { ask_id: 'ask-1', answer_id: 'new' }]])
    done(); await flushPromises(); await flushPromises()
    expect(wrapper.find('[data-place="building"] [data-work="w-4"]').exists()).toBe(true)
    expect(wrapper.get('[aria-live]').text()).toBe('Stock warnings: Building')
  })
  it('names the repository only when there are several', async () => {
    const two = sample(); two.works[0]!.repository = 'example/other'
    get.mockResolvedValueOnce(sample()).mockResolvedValue(two)
    const wrapper = await mountSuspended(BoardPage)
    await flushPromises()
    expect(wrapper.findAll('[data-repository]')).toHaveLength(0)
    await useResources().load('/api/board', async () => two); await flushPromises()
    expect(wrapper.findAll('[data-repository]').map(name => name.text())).toHaveLength(two.works.length)
    expect(wrapper.get('[data-work="w-90"] [data-repository]').text()).toBe('example/other')
  })
  it('never lets a tap begun on one question answer the next', async () => {
    const next = sample(); next.works.find(work => work.id === 'w-4')!.ask!.id = 'constructor'
    get.mockResolvedValue(sample()); act.mockResolvedValue({ ok: true })
    const wrapper = await mountSuspended(BoardPage)
    await flushPromises()
    await ask(wrapper)
    const old = page().get('[data-answer="new"]').element as HTMLElement
    await useResources().load('/api/board', async () => next); await flushPromises()
    expect(old.isConnected).toBe(false)
    old.click()
    expect(act).not.toHaveBeenCalled()
    // An id that every plain object already has must work like any other.
    expect(page().find('[data-answer]').exists()).toBe(false)
    await ask(wrapper)
    await page().get('[data-answer="new"]').trigger('click')
    expect(act.mock.calls).toEqual([['/api/works/w-4/answer', { ask_id: 'constructor', answer_id: 'new' }]])
  })
  it('reads the next question to the keyboard instead of offering its answer', async () => {
    for (const state of ['waiting', 'building'] as const) {
      const now = sample(), next = sample()
      now.works.find(work => work.id === 'w-4')!.state = state // The frame may move as well.
      next.works.find(work => work.id === 'w-4')!.ask!.id = 'ask-2'
      get.mockResolvedValue(now)
      useResources().invalidate(() => true, true)
      const wrapper = await mountSuspended(BoardPage, { attachTo: document.body })
      await flushPromises()
      await ask(wrapper)
      ;(page().get('[data-answer="new"]').element as HTMLElement).focus()
      await useResources().load('/api/board', async () => next); await flushPromises()
      expect(document.activeElement).toBe(wrapper.get('[data-question]').element)
      wrapper.unmount()
    }
  })
  it('ignores a repeating key, and a press begun before the question was shown', async () => {
    const next = sample(); next.works.find(work => work.id === 'w-4')!.ask!.id = 'ask-2'
    get.mockResolvedValue(sample()); act.mockResolvedValue({ ok: true })
    const wrapper = await mountSuspended(BoardPage, { attachTo: document.body })
    await flushPromises()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }))
    wrapper.get('a').element.dispatchEvent(new FocusEvent('blur')) // Focus moving is no release.
    await useResources().load('/api/board', async () => next); await flushPromises()
    ;(wrapper.get('[data-open-answers]').element as HTMLElement).click(); await flushPromises()
    const button = page().get('[data-answer="new"]').element as HTMLElement
    const repeat = new KeyboardEvent('keydown', { key: 'Enter', repeat: true, bubbles: true, cancelable: true })
    button.dispatchEvent(repeat)
    expect(repeat.defaultPrevented).toBe(true)
    button.click()
    expect(act).not.toHaveBeenCalled()
    window.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter' }))
    await new Promise(resolve => setTimeout(resolve, 5))
    button.click()
    expect(act).toHaveBeenCalledTimes(1)
  })
  it('keeps a sent answer locked while an old board still shows its question', async () => {
    get.mockResolvedValue(sample()); act.mockResolvedValue({ ok: true })
    const wrapper = await mountSuspended(BoardPage)
    await flushPromises()
    await ask(wrapper)
    await page().get('[data-answer="new"]').trigger('click'); await flushPromises()
    expect(page().get('[data-answer="old"]').attributes('aria-disabled')).toBe('true')
    await page().get('[data-answer="old"]').trigger('click')
    expect(act).toHaveBeenCalledTimes(1)
  })
  it('reads the board every five seconds', async () => {
    get.mockResolvedValue(sample())
    const timer = vi.spyOn(globalThis, 'setTimeout')
    const wrapper = await mountSuspended(BoardPage)
    await flushPromises()
    expect(timer.mock.calls.map(call => call[1])).toContain(5000)
    timer.mockRestore(); wrapper.unmount()
  })
  it('keeps the question and says why when an answer is refused', async () => {
    get.mockResolvedValue(sample()); act.mockRejectedValue(new Error('Try again.'))
    const wrapper = await mountSuspended(BoardPage)
    await flushPromises()
    await ask(wrapper)
    await page().get('[data-answer="new"]').trigger('click')
    await flushPromises()
    expect(page().get('[role="dialog"] [role="alert"]').text()).toBe('Try again.')
    expect(page().get('[data-answer="new"]').attributes('aria-disabled')).toBe('false')
  })
})
