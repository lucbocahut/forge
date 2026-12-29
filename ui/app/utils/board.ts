// GET /api/board (forge/core/board.py): every value is a field of a Work, a
// Run or a Check. Nothing here works out a status of its own.
export type WorkState = 'planned' | 'building' | 'checking' | 'waiting' | 'finished'
export type Verdict = 'pending' | 'pass' | 'changes' | 'ask'
export type CheckName = 'tests' | 'review' | 'security' | 'mac'

export interface BoardRun { template: string; ordinal: number; ending: string | null; started_at: number; ended_at: number | null }
export interface BoardAsk {
  id: string; about: string; question: string; if_silent: string; details: string
  answers: { id: string; label: string; then: string }[]
}
export interface BoardWork {
  id: string; goal: string; repository: string; state: WorkState
  approved: 'ready' | 'board' | 'setup' | null
  needs: string[]
  issues: { number: number; title: string; url: string; changed: boolean }[]
  run: Pick<BoardRun, 'template' | 'ordinal' | 'started_at'> | null
  runs: BoardRun[]
  checks: Record<CheckName, Verdict | null>
  tests_note: string | null // Stands in for checks.tests where GitHub runs none.
  why?: string | null
  problem: string | null
  ask: BoardAsk | null
  pull_url: string | null
  outcome: 'merged' | 'dropped' | null
  moved_at: number
}
export interface Board { version: number; works: BoardWork[] }

const PLACES: { state: WorkState; name: string }[] = [
  { state: 'planned', name: 'Planned' },
  { state: 'building', name: 'Building' },
  { state: 'checking', name: 'Checking' },
  { state: 'waiting', name: 'Waiting for you' },
  { state: 'finished', name: 'Finished' },
]

export const VERDICT_WORDS: Record<Verdict, string> = {
  pending: 'not finished', pass: 'passed', changes: 'needs changes', ask: 'needs a decision',
}

// The five places, in order. On a phone the list starts with what waits for a person.
export function boardPlaces(works: BoardWork[], waitingFirst = false) {
  const places = PLACES.map(place => ({ ...place, works: works.filter(work => work.state === place.state) }))
  const waiting = places[3]!
  return waitingFirst && waiting.works.length ? [waiting, ...places.filter(place => place !== waiting)] : places
}

export function runName(run: Pick<BoardRun, 'template' | 'ordinal'>): string {
  if (run.ordinal < 2) return run.template
  const tens = run.ordinal % 100
  const suffix = tens > 10 && tens < 14 ? 'th' : ['th', 'st', 'nd', 'rd'][run.ordinal % 10] ?? 'th'
  return `${run.template} · ${run.ordinal}${suffix} run`
}

export function boxKey(work: BoardWork, number: number): string {
  return `${work.repository}#${number}`
}

// Only a board with several repositories needs to say which one.
export function severalRepositories(works: BoardWork[]): boolean {
  return new Set(works.map(work => work.repository)).size > 1
}

// What really changed place since the last look: a Work in another state, or
// an issue the planner put in another Work. A new Work has not moved.
export function boardMoves(before: BoardWork[], after: BoardWork[]) {
  const states = new Map(before.map(work => [work.id, work.state]))
  const homes = new Map(before.flatMap(work => work.issues.map(issue => [boxKey(work, issue.number), work.id] as const)))
  const works = after.filter(work => states.has(work.id) && states.get(work.id) !== work.state)
  const boxes = after.flatMap(work => work.issues.map(issue => ({ key: boxKey(work, issue.number), work: work.id })))
    .filter(box => homes.has(box.key) && homes.get(box.key) !== box.work).map(box => box.key)
  const place = (state: WorkState) => PLACES.find(item => item.state === state)!.name
  return { works: works.map(work => work.id), boxes, said: works.map(work => `${work.goal}: ${place(work.state)}`).join('. ') }
}
