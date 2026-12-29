<script setup lang="ts">
import { followPresses } from '~/utils/press'
import { boardMoves, boardPlaces, severalRepositories, type Board, type BoardWork } from '~/utils/board'

useHead({ title: 'Board' })

const api = useForgeApi()
const poll = useResource<Board>('/api/board', path => api.get<Board>(path), { interval: 5000 })
const now = useClock(30000)
const root = ref<HTMLElement | null>(null)
const opened = reactive(new Map<string, boolean>())
const said = ref('')

// Reading and tab order must match what is drawn, so on a phone the list
// itself starts with what waits; CSS does the same before the page is live.
const phone = ref(false)
// What is drawn, held back until the old places have been measured.
const held = shallowRef<BoardWork[] | null>(null)
const shown = computed(() => held.value ?? poll.data.value?.works ?? [])
const several = computed(() => severalRepositories(shown.value))
const places = computed(() => boardPlaces(shown.value, phone.value))

// A frame glides only when its Work changed state, a box only when it changed
// frame. Everything else is simply where it is.
async function show(next: BoardWork[]) {
  const board = root.value
  const moves = boardMoves(shown.value, next)
  const find = (kind: 'work' | 'box', id: string) => board?.querySelector<HTMLElement>(`[data-${kind}="${CSS.escape(id)}"]`)
  const targets = [...moves.works.map(id => ['work', id] as const), ...moves.boxes.map(id => ['box', id] as const)]
  const from = targets.map(([kind, id]) => find(kind, id)?.getBoundingClientRect())
  const active = document.activeElement as HTMLElement | null
  const dialog = active?.closest<HTMLElement>('[data-answers]')?.dataset.answers  // Drawn outside its frame.
  const frame = dialog ?? active?.closest<HTMLElement>('[data-work]')?.dataset.work
  const asked = !!dialog || !!active?.closest('[data-ask]')
  const controls = () => [...find('work', frame!)?.querySelectorAll<HTMLElement>('a,button,summary') ?? []].filter(control => !control.closest('[data-ask]'))
  const place = frame && !asked ? controls().indexOf(active!) : -1
  held.value = next
  if (moves.said) said.value = moves.said
  await nextTick()
  // Keep the keyboard with its frame, but never on an answer: a key still held
  // down would give it. After a question comes the next question's own text.
  if (frame && !active!.isConnected) {
    const question = asked ? find('work', frame)?.querySelector<HTMLElement>('[data-question]') : null
    const left = controls()
    ;(question ?? left[Math.max(0, Math.min(place, left.length - 1))])?.focus({ preventScroll: true })
  }
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
  targets.forEach(([kind, id], index) => {
    const element = find(kind, id), old = from[index]
    if (!element?.animate || !old) return
    const rect = element.getBoundingClientRect()
    element.style.zIndex = '5'
    const glide = element.animate([{ transform: `translate(${old.left - rect.left}px, ${old.top - rect.top}px)` }, { transform: 'none' }],
      { duration: 500, easing: 'cubic-bezier(.2,.7,.2,1)' })
    glide.onfinish = glide.oncancel = () => { element.style.zIndex = '' }
  })
}
watch(() => poll.data.value, value => { if (value) void show(value.works) }, { flush: 'post' })

let narrow: MediaQueryList | undefined
let unfollow = () => {}
const measure = () => { phone.value = !!narrow?.matches }
onMounted(() => {
  narrow = window.matchMedia('(max-width: 1023px)')
  narrow.addEventListener('change', measure)
  measure()
  unfollow = followPresses()
  held.value = poll.data.value?.works ?? null
  poll.start()
})
onBeforeUnmount(() => { narrow?.removeEventListener('change', measure); unfollow() })

// By Work and question. An answer that was sent stays locked: the next board
// that arrives no longer holds its question.
const key = (work: string, ask?: string) => JSON.stringify([work, ask])
const answering = reactive(new Map<string, string>())
const refused = reactive(new Map<string, string>())
async function answer(work: string, ask: string, id: string) {
  const question = key(work, ask)
  if (shown.value.find(item => item.id === work)?.ask?.id !== ask || answering.has(question)) return
  answering.set(question, id)
  refused.delete(question)
  try {
    await api.act(`/api/works/${encodeURIComponent(work)}/answer`, { ask_id: ask, answer_id: id })
  } catch (error) {
    answering.delete(question)
    refused.set(question, error instanceof Error ? error.message : 'Your answer was not saved. Try again.')
  }
  void poll.refresh()
}
</script>

<template>
  <div>
    <h1 class="sr-only">Board</h1>
    <p v-if="poll.error.value" role="status" class="mb-3 text-sm text-amber-200">{{ poll.data.value ? 'Connection lost. This is how the board last looked.' : poll.error.value }}</p>
    <div v-if="poll.data.value" ref="root" class="grid items-start gap-1.5 lg:grid-cols-[1fr_1fr_1fr_1.35fr_1fr] lg:gap-3.5">
      <section
        v-for="column in places"
        :key="column.state"
        :data-place="column.state"
        :aria-labelledby="`place-${column.state}`"
        class="min-w-0 rounded-2xl bg-well p-2.5 lg:min-h-[60vh] lg:p-3"
        :class="{ 'max-lg:order-first': column.state === 'waiting' && column.works.length }"
      >
        <h2 :id="`place-${column.state}`" class="text-[13px] font-semibold" :class="[column.state === 'waiting' && column.works.length ? 'text-amber-200' : 'text-muted', column.works.length ? 'mb-2.5' : 'lg:mb-2.5']">{{ column.name }}</h2>
        <div v-if="column.works.length" class="grid gap-3">
          <BoardFrame
            v-for="work in column.works"
            :key="work.id"
            :open="opened.get(work.id) ?? false"
            :work="work"
            :now="now"
            :answering="answering.get(key(work.id, work.ask?.id))"
            :error="refused.get(key(work.id, work.ask?.id))"
            :repository="several"
            @update:open="value => opened.set(work.id, value)"
            @answer="(ask, id) => answer(work.id, ask, id)"
          />
        </div>
      </section>
    </div>
    <p class="sr-only" role="status" aria-live="polite">{{ said }}</p>
  </div>
</template>
