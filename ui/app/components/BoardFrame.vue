<script setup lang="ts">
import { VERDICT_WORDS, boxKey, runName, type BoardRun, type BoardWork, type CheckName, type Verdict } from '~/utils/board'

// One Work. Several issues sit in a named frame; a single one is just its box.
const props = defineProps<{ work: BoardWork; now: number; answering?: string; error?: string }>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ answer: [id: string] }>()

const group = computed(() => props.work.issues.length > 1)
const unapproved = computed(() => props.work.state === 'planned' && !props.work.approved)
const marks = computed(() => props.work.pull_url && props.work.state !== 'finished'
  ? (Object.entries(props.work.checks) as [CheckName, Verdict | null][]).filter((entry): entry is [CheckName, Verdict] => !!entry[1])
  : [])
const line = computed(() => {
  if (props.work.outcome) return props.work.outcome
  if (props.work.run) return runName(props.work.run)
  if (props.work.state !== 'planned' || !props.work.approved) return ''
  return props.work.approved === 'ready' ? 'ready' : `ready · ${props.work.approved}`
})
const inside = computed(() => !!props.work.problem || !!props.work.runs.length || !!props.work.pull_url)
const ICONS: Record<Verdict, { icon: string; color: string }> = {
  pass: { icon: 'i-lucide-check', color: 'text-mint-200' },
  changes: { icon: 'i-lucide-x', color: 'text-rose-200' },
  ask: { icon: 'i-lucide-circle-help', color: 'text-amber-200' },
  pending: { icon: 'i-lucide-ellipsis', color: '' },
}
function minutes(run: BoardRun) {
  const end = run.ended_at ?? props.now
  return end ? `${Math.max(1, Math.round((end - run.started_at) / 60))} min` : ''
}
</script>

<template>
  <article
    :data-work="work.id"
    :aria-label="work.goal"
    class="relative min-w-0"
    :class="group && ['rounded-xl border p-2.5', unapproved ? 'border-dashed' : 'bg-panel', work.ask ? 'border-amber-200' : 'border-line']"
  >
    <h3 v-if="group" class="mb-2 text-sm font-semibold leading-snug [overflow-wrap:anywhere]">{{ work.goal }}</h3>
    <ul class="grid gap-1.5">
      <li v-for="issue in work.issues" :key="issue.number" :data-box="boxKey(work, issue.number)" class="relative min-w-0">
        <a
          :href="issue.url"
          target="_blank"
          rel="noopener noreferrer"
          class="flex min-h-11 items-baseline gap-2 rounded-lg border px-2.5 py-2.5 text-sm leading-snug hover:border-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-mint-200"
          :class="[issue.changed || (work.ask && !group) ? 'border-amber-200' : 'border-line', unapproved && !group ? 'border-dashed' : group ? 'bg-bg' : 'bg-panel']"
        >
          <b class="font-semibold tabular-nums text-muted">{{ issue.number }}</b>
          <span class="min-w-0 flex-1 [overflow-wrap:anywhere]">{{ issue.title }}</span>
          <span v-if="issue.changed" class="text-xs font-semibold text-amber-200">changed</span>
        </a>
      </li>
    </ul>

    <component
      :is="inside ? 'button' : 'div'"
      v-if="line || work.problem || marks.length || inside"
      :type="inside ? 'button' : undefined"
      :aria-expanded="inside ? open : undefined"
      data-frame-line
      class="mt-1 flex min-h-11 w-full items-center gap-2 rounded-lg px-1 py-1.5 text-left text-[13px] text-muted focus-visible:outline-2 focus-visible:outline-mint-200"
      :class="inside && 'cursor-pointer'"
      @click="inside && (open = !open)"
    >
      <span class="min-w-0 flex-1">
        <span v-if="work.problem" class="block font-semibold text-amber-200">Forge is fixing this</span>
        <span v-if="line" class="block text-default">{{ line }}</span>
        <span v-if="marks.length" class="flex flex-wrap gap-x-2.5">
          <span v-for="[name, verdict] in marks" :key="name" :data-check="name" :data-verdict="verdict" class="inline-flex items-center gap-1 whitespace-nowrap">
            {{ name }}<UIcon :name="ICONS[verdict].icon" class="size-3.5" :class="ICONS[verdict].color" aria-hidden="true" /><span class="sr-only">{{ VERDICT_WORDS[verdict] }}</span>
          </span>
        </span>
        <span v-if="!line && !work.problem && !marks.length" class="block">Runs</span>
      </span>
      <UIcon v-if="inside" name="i-lucide-chevron-down" class="size-4 shrink-0 motion-safe:transition-transform" :class="open && 'rotate-180'" aria-hidden="true" />
    </component>

    <div v-if="open && inside" data-frame-inside class="px-1 pb-1.5 text-[13px] text-muted">
      <p v-if="work.problem" class="mb-1.5">{{ work.problem }}</p>
      <ol v-if="work.runs.length" aria-label="Runs">
        <li v-for="run in work.runs" :key="run.template + run.ordinal + run.started_at" class="flex justify-between gap-2 py-0.5">
          <span>{{ runName(run) }}</span><span class="text-right tabular-nums">{{ [run.ending, minutes(run)].filter(Boolean).join(' · ') }}</span>
        </li>
      </ol>
      <a v-if="work.pull_url" :href="work.pull_url" target="_blank" rel="noopener noreferrer" class="inline-flex min-h-11 items-center text-mint-200 underline underline-offset-4">Pull request</a>
    </div>

    <section v-if="work.ask" :aria-label="work.ask.question" data-ask class="mt-2.5">
      <p class="mb-1 text-[13px] text-muted">{{ work.ask.about }}</p>
      <p class="mb-2.5 text-base font-semibold leading-snug [overflow-wrap:anywhere]" data-question>{{ work.ask.question }}</p>
      <div class="grid gap-2">
        <button
          v-for="(answer, index) in work.ask.answers"
          :key="answer.id"
          type="button"
          :data-answer="answer.id"
          :aria-disabled="!!answering"
          :aria-busy="answering === answer.id"
          class="min-h-11 w-full cursor-pointer rounded-xl border px-3 py-2.5 text-left focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-mint-200 aria-disabled:cursor-default"
          :class="[index ? 'border-line bg-bg hover:border-muted' : 'border-mint-200 bg-mint-200 text-inverted', answering && answering !== answer.id && 'opacity-50']"
          @click="emit('answer', answer.id)"
        >
          <span class="block text-sm font-semibold">{{ answer.label }}{{ index ? '' : ' (recommended)' }}</span>
          <span class="block text-[13px] leading-snug" :class="index ? 'text-muted' : ''">{{ answer.then }}</span>
        </button>
      </div>
      <p v-if="error" role="alert" class="mt-2 text-sm text-rose-200">{{ error }}</p>
      <p class="mt-2.5 text-[13px] text-muted">{{ work.ask.if_silent }}</p>
      <details v-if="work.ask.details" class="text-[13px] text-muted">
        <summary class="min-h-11 cursor-pointer py-3">Details</summary>
        <p class="whitespace-pre-line [overflow-wrap:anywhere]">{{ work.ask.details }}</p>
      </details>
    </section>
  </article>
</template>
