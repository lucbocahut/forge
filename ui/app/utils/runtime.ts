// GET and POST /api/runtime: what the header, the settings and the setup
// screens need to know of Forge itself. The board's work is in utils/board.ts.
import type { CodingAccount } from './accounts'
import type { OnboardingView } from './onboarding'
import type { FactoryDeployment } from './repositories'

export interface ObservationError { attempt?: string; issue?: string; phase: string; reason: string }
export interface OperatorStatus { title: string; detail: string; action_url: string | null; action_label: string | null; empty?: true }
export interface OperatorRequest { id: string; action: string; target: string; reason: string; status: 'pending' | 'applied' | 'rejected'; error?: string }

export interface RuntimeView {
  ok?: boolean; active: boolean
  runtime: { enabled: boolean; slots: Record<string, number>; cycle_seconds: number; [key: string]: unknown }
  // Sent back with a change, so that an outdated page cannot overwrite a newer one.
  runtime_revision: string
  coding_accounts?: CodingAccount[]
  observation?: { at?: number | null; errors?: ObservationError[] }
  operator?: OperatorStatus | null
  actions?: OperatorRequest[]
  // One entry per repository the supervisor has observed, keyed by id as a string.
  deployments?: Record<string, FactoryDeployment>
}

export function maxAge(runtime: { cycle_seconds?: number } | null | undefined): number {
  return Math.max(120, (Number(runtime?.cycle_seconds) || 30) * 3)
}

type WarningKind = 'github' | 'capacity' | 'runner' | 'reconciliation' | 'other'
export interface Warning { kind: WarningKind; text: string; to: string; label: string }

const PLANNING_WARNING_TEXT = new Map([
  ['triage_result_missing', 'The planning worker finished without a result.'],
  ['triage_result_invalid', 'The planning worker returned an invalid result.'],
  ['triage_worker_unsuccessful', 'The planning worker could not complete its proposal.'],
  ['triage_proposal_invalid', 'The planning proposal could not be validated.'],
  ['triage_capture_invalid', 'The planning worker’s evidence could not be saved.'],
  ['triage_worker_unavailable', 'The planning worker or its GitHub access is unavailable.'],
  ['triage_inputs_changed', 'Repository information changed before planning could start.'],
])

// [primary, fallback-when-primary-is-the-current-route]
const WARNING_DESTINATIONS: Record<WarningKind, [[string, string], [string, string]]> = {
  github: [['/settings/github', 'Open GitHub access'], ['/setup-help#github-repository-protection', 'Open help']],
  capacity: [['/settings', 'Open worker capacity'], ['/settings#worker-capacity', 'Open worker capacity']],
  runner: [['/setup-help#host-installation', 'Check service setup'], ['/setup-help', 'Open help']],
  reconciliation: [['/setup-help#configuration-and-recovery', 'Open help'], ['/setup-help', 'Open help']],
  other: [['/setup-help', 'Open help'], ['', '']],
}

export function destination(kind: WarningKind, currentPath: string): { to: string; label: string } {
  const [primary, fallback] = WARNING_DESTINATIONS[kind]
  const [to, label] = primary[0] === currentPath ? fallback : primary
  return { to, label }
}

export function warnings(
  // warnings() reads error/checks, statusRows() (utils/status.ts) reads
  // phase/harnesses/qualification_fresh/service: both take the one
  // OnboardingView that utils/onboarding.ts owns, so no second name for the
  // same payload shadows it in Nuxt's auto-import registry.
  view: { runtime: RuntimeView | null; onboarding?: OnboardingView | null },
  now: number,
  currentPath: string,
): Warning[] {
  const out: Warning[] = []
  const seen = new Set<string>()
  for (const error of view.runtime?.observation?.errors ?? []) {
    if (seen.has(error.reason)) continue
    seen.add(error.reason)
    const kind: WarningKind = (['github', 'capacity', 'runner', 'reconciliation'] as string[])
      .includes(error.phase) ? (error.phase as WarningKind) : 'other'
    const text = PLANNING_WARNING_TEXT.get(error.reason) ?? error.reason
    out.push({ kind, text, ...destination(kind, currentPath) })
  }
  for (const action of view.runtime?.actions ?? []) {
    if (action.status !== 'rejected' || !action.error) continue
    const text = 'Action could not be applied: ' + action.error
    if (seen.has(text)) continue
    seen.add(text)
    out.push({ kind: 'other', text, ...destination('other', currentPath) })
  }
  if (view.onboarding?.error && (view.onboarding.checks?.provider === 'failed' || view.onboarding.checks?.runner === 'failed'))
    out.push({ kind: 'runner', text: view.onboarding.error, to: '/settings/harnesses', label: 'Open coding accounts' })
  return out
}
