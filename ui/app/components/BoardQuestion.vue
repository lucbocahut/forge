<script setup lang="ts">
import type { BoardAsk } from '~/utils/board'
import { heldPress } from '~/utils/press'

// Keyed by the question's id: a new question is a new dialog, closed, so a tap
// begun on one question can never answer the next.
const props = defineProps<{ ask: BoardAsk; work: string; answering?: string; error?: string }>()
const emit = defineEmits<{ answer: [ask: string, id: string] }>()
const asked = props.ask.id
const open = ref(false)
const title = ref<HTMLElement | null>(null)
let before = 0
let since = 0
function show() {
  before = heldPress()
  since = performance.now()
  open.value = true
}
function choose(id: string) {
  const press = heldPress()
  // Neither the press that opened the dialog nor the second half of a double click is an answer.
  if (press && (press === before || performance.now() - since < 400)) return
  emit('answer', asked, id)
}
// The keyboard starts on the question, never on an answer.
const content = {
  'data-answers': props.work,
  onOpenAutoFocus: (event: Event) => { event.preventDefault(); title.value?.focus() },
}
</script>

<template>
  <section :aria-label="ask.question" data-ask class="mt-2.5">
    <p class="mb-2.5 text-base font-semibold leading-snug outline-none [overflow-wrap:anywhere]" tabindex="-1" data-question>{{ ask.question }}</p>
    <p v-if="error && !open" role="alert" class="mb-2 text-sm text-rose-200">{{ error }}</p>
    <UButton block class="min-h-11" data-open-answers aria-haspopup="dialog" @click="show">Answer</UButton>
    <UModal v-model:open="open" :close="false" :content="content">
      <template #title>
        <span ref="title" tabindex="-1" data-dialog-question class="outline-none [overflow-wrap:anywhere]">{{ ask.question }}</span>
      </template>
      <template #description>{{ ask.about }}</template>
      <template #body>
        <div class="grid gap-2">
          <button
            v-for="(answer, index) in ask.answers"
            :key="answer.id"
            type="button"
            :data-answer="answer.id"
            :aria-disabled="!!answering"
            :aria-busy="answering === answer.id"
            class="min-h-11 w-full cursor-pointer rounded-xl border px-3 py-2.5 text-left focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-mint-200 aria-disabled:cursor-default"
            :class="[index ? 'border-line bg-bg hover:border-muted' : 'border-mint-200 bg-mint-200 text-inverted', answering && answering !== answer.id && 'opacity-50']"
            @keydown="event => { if (event.repeat) event.preventDefault() }"
            @click="choose(answer.id)"
          >
            <span class="block text-sm font-semibold">{{ answer.label }}{{ index ? '' : ' (recommended)' }}</span>
            <span class="block text-[13px] leading-snug" :class="index ? 'text-muted' : ''">{{ answer.then }}</span>
          </button>
        </div>
        <p v-if="error" role="alert" class="mt-2 text-sm text-rose-200">{{ error }}</p>
        <p class="mt-2.5 text-[13px] text-muted">{{ ask.if_silent }}</p>
        <details v-if="ask.details" class="text-[13px] text-muted">
          <summary class="min-h-11 cursor-pointer py-3">Details</summary>
          <p data-details class="whitespace-pre-wrap [overflow-wrap:anywhere]">{{ ask.details }}</p>
        </details>
      </template>
      <template #footer>
        <DialogFooter>
          <template #secondary><UButton color="neutral" variant="ghost" @click="open = false">Not now</UButton></template>
        </DialogFooter>
      </template>
    </UModal>
  </section>
</template>
