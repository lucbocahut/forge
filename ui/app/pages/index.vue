<script setup lang="ts">
import { boardMoves, boardPlaces, type Board, type BoardWork } from '~/utils/board'

useHead({ title: 'Board' })

const api = useForgeApi()
const poll = useResource<Board>('/api/board', path => api.get<Board>(path))
const now = useClock(30000)
const root = ref<HTMLElement | null>(null)
const opened = ref<Record<string, boolean>>({})
const said = ref('')

// Reading and tab order must match what is drawn, so on a phone the list
// itself starts with what waits; CSS does the same before the page is live.
const phone = ref(false)
// What is drawn, held back until the old places have been measured.
const held = shallowRef<BoardWork[] | null>(null)
const shown = computed(() => held.value ?? poll.data.value?.works ?? [])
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
  const frame = active?.closest<HTMLElement>('[data-work]')?.dataset.work
  const place = frame ? [...find('work', frame)?.querySelectorAll('a,button,summary') ?? []].indexOf(active!) : -1
  held.value = next
  if (moves.said) said.value = moves.said
  await nextTick()
  if (frame && moves.works.includes(frame)) {
    const controls = find('work', frame)?.querySelectorAll<HTMLElement>('a,button,summary')
    controls?.[Math.min(place, controls.length - 1)]?.focus({ preventScroll: true })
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
const measure = () => { phone.value = !!narrow?.matches }
onMounted(() => {
  narrow = window.matchMedia('(max-width: 1023px)')
  narrow.addEventListener('change', measure)
  measure()
  held.value = poll.data.value?.works ?? null
  poll.start()
})
onBeforeUnmount(() => narrow?.removeEventListener('change', measure))

// Both by question: a new question starts clean.
const answering = ref<Record<string, string>>({})
const refused = ref<Record<string, string>>({})
async function answer(work: BoardWork, id: string) {
  const ask = work.ask?.id
  if (!ask || answering.value[ask]) return
  answering.value[ask] = id
  refused.value[ask] = ''
  try {
    await api.act(`/api/works/${encodeURIComponent(work.id)}/answer`, { ask_id: ask, answer_id: id })
  } catch (error) {
    refused.value[ask] = error instanceof Error ? error.message : 'Forge did not get the answer. Try again.'
  }
  await poll.refresh()
  answering.value[ask] = ''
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
            :open="!!opened[work.id]"
            :work="work"
            :now="now"
            :answering="answering[work.ask?.id ?? '']"
            :error="refused[work.ask?.id ?? '']"
            @update:open="value => opened[work.id] = value"
            @answer="id => answer(work, id)"
          />
        </div>
      </section>
    </div>
    <p class="sr-only" role="status" aria-live="polite">{{ said }}</p>
  </div>
</template>
