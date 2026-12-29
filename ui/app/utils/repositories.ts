// Pure view logic for Settings · GitHub access (contracts §3.5) and Settings ·
// Repository setup (contracts §3.6). Every sentence the two pages can show is
// either a map in this file or is produced by a function here, so the pages
// only bind values and post actions.
import { ago, shortCommit } from './format'

export type AppRole = 'build' | 'review' | 'audit' | 'controller'
const APP_ROLES: AppRole[] = ['build', 'review', 'audit', 'controller']

type AccessStatus = 'ok' | 'unknown' | 'not_configured' | 'stale' | 'missing_permissions'
type RepoAccessStatus = 'ready' | 'missing_access' | 'name_changed' | 'archived' | AccessStatus
type ProtectionStatus = 'unchecked' | 'checking' | 'unknown' | 'stale' | 'ready' | 'needs_setup' | 'access_needed'

interface EnvironmentRequirements { services: string[]; evidence: string[]; head: string }
export interface RepositoryEnvironment {
  worker_capabilities?: { os: 'linux'; xcode: boolean; ios_simulator: boolean }
  external_verification?: { capability: 'xcode'; head: string; evidence: string[] } | null
  profile: (EnvironmentRequirements & { confirmed_at: number }) | null
  proposal: (EnvironmentRequirements & { revision: string }) | null
  status: 'idle' | 'running' | 'complete' | 'failed'
  error: string | null
  full_available: boolean
  revision: string
}

export interface RoleAccess {
  status: AccessStatus
  missing_permissions: string[]
  required_permissions: Record<string, 'read' | 'write'>
  reason: string | null
  observed_at: number | null
  installation_url: string | null
  app_slug: string | null
  install_url?: string | null      // only on RepositoriesView.connections
  // A grant Forge uses when it has it and works without when it does not
  // (today: `deployments: read` on the Controller). It is a recommendation,
  // never part of `status`.
  recommended_permissions?: Record<string, 'read' | 'write'>
  missing_recommended?: string[]
}

// Deployment tracking (contracts §2, DeploymentRow). The strategist's reading
// is a proposal until an operator confirms it; the confirmed profile lives in
// factory.json and the observation of it on the factory view.
type DeploymentStrategy = 'github_deployments' | 'health' | 'header' | 'unobservable'
type DeploymentStatus = 'idle' | 'running' | 'proposed' | 'confirmed' | 'rejected' | 'failed'
interface DeploymentDeploy { workflow: string | null; environment: string | null; trigger: string | null }
interface DeploymentExposure { kind: 'health' | 'header' | 'none'; path: string | null; field: string | null; header: string | null }

export interface DeploymentProposal {
  strategy: DeploymentStrategy
  deploy: DeploymentDeploy
  domain: { value: string | null; source: 'workflow' | 'docs' | 'config' | 'none'; confidence: 'high' | 'low' | 'none' }
  exposure: DeploymentExposure
  commit_source: string
  // Non-null means an issue is filed on the repository when the operator confirms.
  proposal: { title: string; body: string } | null
}

export interface DeploymentProfile {
  strategy: DeploymentStrategy
  deploy: DeploymentDeploy
  domain: string | null                 // a bare host, never a URL
  exposure: DeploymentExposure
  workflows_digest: string; confirmed_at: number
  exposure_issue: number | null
}

export interface DeploymentRow {
  status: DeploymentStatus
  summary: string | null                // the strategist's sentence, or Forge's failure reason
  proposal: DeploymentProposal | null
  profile: DeploymentProfile | null
  observation: { at: number; logs: string; execution: object } | null   // while status === 'running'
  error: string | null
  reason: string | null                 // the operator's rejection reason
  exposure_issue: number | null
  reread_requested: boolean
}

// GET /api/factory `deployments[repo_id]` — what the supervisor last observed.
export interface FactoryDeployment {
  name: string
  live: { commit: string; at: number } | null
  deploy: { sha: string; state: string; at: string | null; run_url: string | null } | null
  error: string | null
}

export interface ProtectionSource {
  kind: 'classic' | 'ruleset'; name: string; url: string; id?: number | null; source_type?: string | null
}
export interface ProtectionRequirement { id: 'readable' | 'reviews' | 'stale'; label: string; passed: boolean; detail: string; sources: ProtectionSource[] }
export interface ProtectionReport {
  repo_id: number; branch: string | null; observed_at: number; available: boolean
  requirements: ProtectionRequirement[]
  sources: ProtectionSource[]
  errors: { source?: 'classic' | 'rulesets' | 'reviews'; detail: string }[]
  additional_rules: { type: string; source?: ProtectionSource }[]
  code_owner_reviews: boolean
  required_approvals?: number
  edit_url?: string
}

export interface MirrorDeniedRepository { canonical_name: string; repository_id?: number }

export interface RepositoryRow {
  mirror_denied_repositories?: MirrorDeniedRepository[]
  id: number; name: string; enabled: boolean; configured: boolean
  access: Record<AppRole, RepoAccessStatus>
  access_ready: boolean; dispatch_allowed: boolean
  protection_status: ProtectionStatus; protection_ready: boolean
  protection: ProtectionReport | null
  protection_previous_status: 'ready' | 'needs_setup' | null
  protection_last_known: ProtectionReport | null
  rules_url: string; setup_url: string
  merge_policy?: 'auto' | 'human'
  merge_check_scope?: 'all' | 'forge'
  merge_check_revision?: string
  deployment?: DeploymentRow
  environment?: RepositoryEnvironment
}

type SyncState =
  | { status: 'never' }
  | { status: 'running'; started_at: number }
  | { status: 'complete'; finished_at: number }
  | { status: 'interrupted'; started_at: number }

interface FactoryConnection { app_id: number; private_key_env: string; installation_id?: number; installation_ids?: number[] }
interface FactoryConfig {
  version: 1; sync_interval_seconds: number; access_max_age_seconds: number
  connections: Partial<Record<AppRole, FactoryConnection>>
  repositories: { id: number; name: string; enabled: boolean; deployment?: DeploymentProfile }[]
}

export interface SettingsView {
  ok: true; controls_token: string
  config: FactoryConfig; revision: string; configured: boolean; config_file: 'factory.json'
  roles: Record<AppRole, RoleAccess>
  repositories: RepositoryRow[]
  sync: SyncState
}

export interface RepositoriesView {
  ok: true; controls_token: string; revision: string
  repositories: RepositoryRow[]
  connections: Record<AppRole, RoleAccess>
  sync: SyncState
  activation_available: boolean
  continue_url: string
}

interface OnboardingRole { status?: string; registered?: boolean; app_id?: number | null; install_url?: string | null }
export interface OnboardingSummary { phase: string; roles?: Partial<Record<AppRole, OnboardingRole>> }

export const ROLE_LABELS_APP: Record<AppRole, string> = {
  build: 'Builder', review: 'Reviewer', audit: 'Auditor', controller: 'Controller',
}

export const ROLE_PURPOSES: Record<AppRole, string> = {
  build: 'Writes code and opens pull requests.',
  review: 'Reviews proposed changes.',
  audit: 'Checks changes for security issues.',
  controller: 'Coordinates issues and merges approved pull requests.',
}

// Badge text on GitHub access (§3.5). Keys cover both RoleAccess.status and
// the per-repository access values, which share this vocabulary.
export const ACCESS_STATUS_NAMES: Record<string, string> = {
  ready: 'Access verified', ok: 'Connected', unknown: 'Access unknown', not_configured: 'Not connected',
  stale: 'Refresh needed', missing_permissions: 'Permissions missing', missing_access: 'No access',
  name_changed: 'Repository renamed', archived: 'Archived or disabled',
}
const UNVERIFIED_INSTALLATION = 'Installation unverified'

// Per-role sentences in the repository setup App access panel (§3.6).
export const ACCESS_LABELS: Record<string, string> = {
  missing_access: 'Needs repository access', not_configured: 'Not connected',
  missing_permissions: 'The GitHub App lacks a permission. Forge does not work here until you grant it on GitHub.', unknown: 'Refresh to check access',
  stale: 'Refresh to check access', archived: 'Repository is archived or disabled',
  name_changed: 'Repository was renamed',
}
const ACCESS_FALLBACK = 'Choose the repository in GitHub’s access settings.'

// Status pill on repository setup (§3.6).
export const PROTECTION_LABELS: Record<ProtectionStatus, string> = {
  ready: 'Ready to enable', needs_setup: 'Setup needed', unknown: 'Check unavailable',
  unchecked: 'Checking setup…', stale: 'Check setup again', checking: 'Checking setup…',
  access_needed: 'App access needed',
}

const INSTALLATION_URL = /^https:\/\/github\.com\/(?:organizations\/[A-Za-z0-9_.-]+\/)?settings\/installations\/[0-9]+$/
const INSTALL_URL = /^https:\/\/github\.com\/apps\/([A-Za-z0-9-]+)\/installations\/new$/

interface ConnectionLink { label: string; href: string; external: boolean }

// A re-check keeps the previous verdict on screen: `checking` is not a state
// the operator has to act on, so every status-derived sentence reads through
// this.
export function displayStatus(row: RepositoryRow | null | undefined): ProtectionStatus | undefined {
  if (!row) return undefined
  return row.protection_status === 'checking' ? (row.protection_previous_status ?? 'checking') : row.protection_status
}

// The report to render: the fresh one when GitHub answered, else the last
// known one, so a failed check still shows what was verified before.
export function protectionReport(row: RepositoryRow | null | undefined): ProtectionReport | null {
  if (!row) return null
  return (row.protection?.available ? row.protection : row.protection_last_known ?? row.protection) ?? null
}

export function rowState(row: RepositoryRow): { icon: 'attention' | 'enabled' | 'off'; label: string } {
  const ready = row.protection_ready || (row.protection_status === 'checking' && row.protection_previous_status === 'ready')
  if (row.enabled && (!row.access_ready || !ready)) return { icon: 'attention', label: 'Needs attention' }
  if (row.enabled) return { icon: 'enabled', label: 'Enabled' }
  return { icon: 'off', label: 'Not enabled' }
}

export function statusPillText(row: RepositoryRow, live: boolean): string {
  const shown = displayStatus(row)
  const base = shown === 'ready'
    ? (live ? (row.enabled ? 'Enabled' : 'Ready to enable') : 'Ready to continue')
    : (PROTECTION_LABELS[shown as ProtectionStatus] ?? PROTECTION_LABELS.unknown)
  const refreshing = row.protection_status === 'checking' && row.protection_previous_status
  return refreshing ? base + ' · Refreshing…' : base
}

export function repoDescription(row: RepositoryRow, live: boolean): string {
  if (displayStatus(row) === 'ready') {
    if (live && !row.enabled) return 'Setup is complete. Enable automation to let Forge pick up eligible issues in this repository.'
    if (live) return 'Setup is complete and automation is enabled. No action is needed here.'
    return 'Repository setup is complete. Continue to finish setting up Forge.'
  }
  if (row.protection_status === 'needs_setup') return 'Check repository access and merge policy before enabling Forge.'
  if (row.protection_status === 'access_needed') return 'Connect the Forge App before continuing.'
  return 'Forge checks repository access and observes existing GitHub rules before enabling automation.'
}

export function hintText(row: RepositoryRow): string {
  const status = row.protection_status
  if (status === 'access_needed') return 'Finish connecting the Forge App above to continue.'
  if (status === 'stale') return 'Check again to confirm the current GitHub settings before continuing.'
  if (status === 'unknown') {
    const detail = row.protection?.errors?.[0]?.detail ?? 'GitHub could not be reached. Try checking again.'
    return detail + (row.protection_last_known ? ' Showing the last checked requirements.' : '')
  }
  if (status === 'checking') return 'This usually takes a few seconds. Automation stays unchanged.'
  return ''
}

// Only server-generated, canonical GitHub links are actionable. `registration`
// carries the App id Forge actually holds credentials for (factory.json
// `connections`), not merely a registered App, plus the onboarding install URL.
export function connectionAction(
  role: AppRole,
  roleAccess: RoleAccess,
  registration: OnboardingRole | null | undefined,
): ConnectionLink | null {
  void role
  const manage = roleAccess.installation_url ?? ''
  if (INSTALLATION_URL.test(manage)) return { label: 'Manage access ↗', href: manage, external: true }
  if (registration?.app_id) return null
  const install = registration?.install_url ?? ''
  if (INSTALL_URL.test(install)) return { label: 'Install App ↗', href: install, external: true }
  return { label: 'Connect in setup →', href: '/onboarding', external: false }
}

// The repository setup panel offers the same three links with its own last
// label (§3.6) and reads the install URL off the connection itself.
function repoAccessAction(connection: RoleAccess | undefined): ConnectionLink {
  const manage = connection?.installation_url ?? ''
  if (INSTALLATION_URL.test(manage)) return { label: 'Manage access ↗', href: manage, external: true }
  const install = connection?.install_url ?? ''
  if (INSTALL_URL.test(install)) return { label: 'Install App ↗', href: install, external: true }
  return { label: 'Connect App →', href: '/onboarding', external: false }
}

type DateFormatter = (at: number, timeOnly?: boolean) => string
const utcTime: DateFormatter = at => new Date(at * 1000).toISOString()

export function lastRefreshText(settings: SettingsView, format: DateFormatter = utcTime): string {
  const sync = settings.sync
  const finished = sync.status === 'complete' ? sync.finished_at : 0
  const observed = Math.max(0, ...APP_ROLES.map(role => settings.roles[role]?.observed_at ?? 0))
  const checked = finished || observed
  const base = checked ? 'Last refresh ' + format(checked) : 'Access has not been refreshed yet.'
  return base + (sync.status === 'interrupted' ? ' · Refresh interrupted; the previous data is shown.' : '')
}

export function checkedAtText(report: ProtectionReport | null | undefined, format: DateFormatter = utcTime): string {
  if (!report?.observed_at) return ''
  return 'Last checked ' + format(report.observed_at, true)
}

export interface ConnectionCardModel {
  role: AppRole; label: string; purpose: string; identity: string
  status: string; ready: boolean; observation: string
  action: ConnectionLink | null; errors: string[]
  // A grant Forge would use if it had it. It sits under the required list and
  // never turns the row red, because nothing is blocked without it.
  recommendation: string
}

// Roles remain independent, but several roles can share one GitHub App.
export interface AppAccessSummary {
  ok?: boolean
  config?: { connections?: Partial<Record<AppRole, { app_id: number }>> }
  roles?: Partial<Record<AppRole, { status: string; reason?: string | null }>>
}

export function appConnectionGroups(settings: AppAccessSummary, onboarding?: OnboardingSummary | null): AppRole[][] {
  const groups = new Map<string, AppRole[]>()
  for (const role of APP_ROLES) {
    const id = settings.config?.connections?.[role]?.app_id ?? onboarding?.roles?.[role]?.app_id
    const key = id ? String(id) : 'unconfigured'
    groups.set(key, [...(groups.get(key) ?? []), role])
  }
  return [...groups.values()]
}

export function appAccessRole(settings: AppAccessSummary, roles: AppRole[]): AppRole {
  // Keep every role's requirement: the shared App is ready only when all are.
  return roles.find(role => settings.roles?.[role]?.status !== 'ok') ?? roles[0]!
}

export function connectionCards(settings: SettingsView, onboarding: OnboardingSummary | null | undefined, format: DateFormatter = utcTime): ConnectionCardModel[] {
  return appConnectionGroups(settings, onboarding).map((roles) => {
    const role = appAccessRole(settings, roles)
    const roleAccess = settings.roles[role]
    const connection = settings.config.connections?.[role]
    const registered = onboarding?.roles?.[role]
    const slug = roleAccess.app_slug || INSTALL_URL.exec(registered?.install_url ?? '')?.[1]
    // Credentials, not registration: an App can exist on GitHub while
    // factory.json holds no app_id for it, which is what "unverified" means.
    const unverified = !connection?.app_id && !!registered?.registered
    const count = settings.repositories.filter(repo => roles.every(role => repo.access?.[role] === 'ready')).length
    const observation = roleAccess.status === 'ok'
      ? `${count} ${count === 1 ? 'repository' : 'repositories'} with verified access`
      : roleAccess.observed_at
        ? 'Last checked ' + format(roleAccess.observed_at)
        : 'Access has not been verified.'
    return {
      role,
      label: roles.length > 1 ? 'Forge App' : ROLE_LABELS_APP[role],
      purpose: roles.map(role => ROLE_PURPOSES[role]).join(' '),
      identity: slug || (connection?.app_id ? `App ${connection.app_id}` : 'No App connected'),
      status: unverified ? UNVERIFIED_INSTALLATION : (ACCESS_STATUS_NAMES[roleAccess.status] ?? roleAccess.status),
      ready: !unverified && ['ok', 'ready'].includes(roleAccess.status),
      observation,
      action: connectionAction(role, roleAccess, { ...registered, app_id: connection?.app_id ?? null }),
      errors: [...new Set(roles.flatMap(role => {
        const access = settings.roles[role]
        return [
          ...(access.reason ? [access.reason] : []),
          ...(access.missing_permissions?.length ? ['Missing ' + access.missing_permissions.join(', ')] : []),
        ]
      }))],
      recommendation: [...new Set(roles.flatMap(role => settings.roles[role].missing_recommended ?? []))]
        .map(permission => 'Recommended ' + permission).join(', '),
    }
  })
}

export interface RepositoryRowModel {
  id: number; name: string; to: string
  state: { icon: 'attention' | 'enabled' | 'off'; label: string }
  note: string
  action: 'continue' | 'disable' | 'setup'
  resolve: string
}

export function repositoryRows(rows: RepositoryRow[], settingUp: boolean): RepositoryRowModel[] {
  return rows.map((row) => {
    const state = rowState(row)
    const needsAttention = state.icon === 'attention'
    const to = '/settings/repositories/' + row.id + (needsAttention || !row.enabled ? '?setup=1' : '')
    return {
      id: row.id,
      name: row.name,
      to,
      state,
      note: needsAttention ? 'Needs attention' : '',
      action: settingUp ? 'continue' : row.enabled ? 'disable' : 'setup',
      resolve: !settingUp && row.enabled && needsAttention ? to : '',
    }
  })
}

export interface AccessRowModel { role: AppRole; label: string; ready: boolean; message: string; action: ConnectionLink }

export function accessRows(connections: Partial<Record<AppRole, RoleAccess>> | undefined, row: RepositoryRow | null): AccessRowModel[] {
  return APP_ROLES.map((role) => {
    const connection = connections?.[role]
    const status = row?.access?.[role] ?? connection?.status
    return {
      role,
      label: ROLE_LABELS_APP[role],
      ready: row ? status === 'ready' : false,
      message: ACCESS_LABELS[status as string] ?? ACCESS_FALLBACK,
      action: repoAccessAction(connection),
    }
  })
}

export function branchText(report: ProtectionReport | null): string {
  return report?.branch ? 'Default branch · ' + report.branch : 'Repository checks'
}

// `useForgeApi` substitutes its own generic sentence when the API answered
// without a reason; in that case the caller's own sentence is the one the
// operator should read.
const GENERIC_FAILURES = ['', 'Request failed', 'Forge did not accept the action.']
export function actionMessage(error: unknown, fallback: string): string {
  const message = error instanceof Error ? error.message : ''
  return GENERIC_FAILURES.includes(message) ? fallback : message
}

// ---------------------------------------------------------------------------
// The Deployment card on Settings · Repository setup (spec "Operator UI").
// One card, three shapes: a proposal the operator decides on, a confirmed
// profile with what Forge last observed, and one sentence for every other
// state. Every sentence it can show is produced here.
// ---------------------------------------------------------------------------

const STRATEGY_LABELS: Record<DeploymentStrategy, string> = {
  github_deployments: 'GitHub deployments',
  health: 'Health endpoint',
  header: 'Response header',
  unobservable: 'No deployment found',
}

// GitHub's own deployment states, said in words.
const DEPLOY_STATE_WORDS: Record<string, string> = {
  success: 'succeeded', failure: 'failed', error: 'errored',
  in_progress: 'in progress', queued: 'queued', pending: 'pending', inactive: 'inactive',
}

const DEPLOYMENT_BADGES: Record<DeploymentStatus, string> = {
  idle: 'Not read yet', running: 'Reading…', proposed: 'Proposal ready',
  confirmed: 'Tracked', rejected: 'Rejected', failed: 'Could not read',
}

const DEPLOYMENT_SENTENCES: Record<DeploymentStatus, string> = {
  idle: 'Forge has not read how this repository deploys yet.',
  running: 'Forge is reading how this repository deploys.',
  proposed: 'Forge read this repository and proposes how to follow its deployments. Nothing is saved until you confirm.',
  confirmed: '',
  rejected: 'The last proposal was rejected. Re-read to look again.',
  failed: 'Forge could not work out how this repository deploys.',
}

// Where the deployed commit is read from — or why it cannot be, and what
// Forge does about it.
function exposureText(
  exposure: DeploymentExposure | null | undefined,
  issue: number | null,
  willFile: boolean,
): string {
  if (exposure?.kind === 'health') return `Commit read from ${exposure.path || '/health'} \`${exposure.field || 'commit'}\``
  if (exposure?.kind === 'header') return `Commit read from header \`${exposure.header || 'X-Build-Commit'}\``
  if (issue) return `Not exposed — issue #${issue} filed`
  return willFile ? 'Not exposed — an issue is filed when you confirm' : 'Not exposed — no commit can be read'
}

function deployText(deploy: DeploymentDeploy | null | undefined): string {
  if (!deploy?.workflow) return 'Deploy · no workflow found'
  return 'Deploy · ' + deploy.workflow + (deploy.environment ? ' → ' + deploy.environment : '')
}

// A confirmed profile is settled, so it is one compact line rather than a list.
function profileText(profile: DeploymentProfile): string {
  return [
    STRATEGY_LABELS[profile.strategy] ?? profile.strategy,
    profile.deploy?.workflow ? 'workflow ' + profile.deploy.workflow : '',
    profile.deploy?.environment ? 'environment ' + profile.deploy.environment : '',
    profile.domain || '',
  ].filter(Boolean).join(' · ')
}

// What the supervisor last saw: the commit the domain serves, and the state of
// the newest GitHub deployment. `deploy.at` is GitHub's ISO string, not a
// number, and `now` is 0 until the page is mounted.
function observationText(observed: FactoryDeployment | null | undefined, now: number): string {
  const parts: string[] = []
  if (observed?.live?.commit) parts.push('live commit ' + shortCommit(observed.live.commit))
  const deploy = observed?.deploy
  if (deploy) {
    const at = deploy.at ? Date.parse(deploy.at) : NaN
    const when = now && Number.isFinite(at) ? ' ' + ago(now - Math.floor(at / 1000)) : ''
    parts.push('deploy ' + (DEPLOY_STATE_WORDS[deploy.state] ?? deploy.state) + when)
  }
  return parts.join(' · ')
}

export interface DeploymentCardModel {
  state: DeploymentStatus
  status: string            // the badge
  sentence: string          // the one sentence about this state, '' when confirmed
  lines: string[]           // what the strategist read, or the confirmed profile
  exposure: string
  domain: string            // the candidate the domain box starts from
  showDomain: boolean
  unavailable: boolean
  actions: { confirm: boolean; reject: boolean; reread: boolean }
  observation: string
  error: string
  note: string
}

export function deploymentCard(
  row: RepositoryRow | null | undefined,
  observed: FactoryDeployment | null | undefined,
  now: number,
): DeploymentCardModel | null {
  const deployment = row?.deployment
  if (!deployment) return null
  const status = deployment.status
  const proposal = status === 'proposed' ? deployment.proposal : null
  const profile = status === 'confirmed' ? deployment.profile : null
  const unavailable = (proposal?.strategy === 'unobservable' && !proposal.proposal) || profile?.strategy === 'unobservable'
  const lines = proposal
    ? ['Strategy · ' + (STRATEGY_LABELS[proposal.strategy] ?? proposal.strategy), deployText(proposal.deploy)]
    : profile ? [profileText(profile)] : []
  const exposure = proposal
    ? exposureText(proposal.exposure, deployment.exposure_issue, !!proposal.proposal)
    : profile ? exposureText(profile.exposure, deployment.exposure_issue, false) : ''
  const sentence = profile
    ? ''
    : status === 'rejected' && deployment.reason
      ? 'Rejected · ' + deployment.reason
      : deployment.summary || DEPLOYMENT_SENTENCES[status] || ''
  return {
    state: status,
    status: unavailable ? 'Tracking unavailable' : DEPLOYMENT_BADGES[status] ?? status,
    sentence,
    lines,
    exposure,
    domain: proposal?.domain?.value ?? '',
    showDomain: !!proposal && !unavailable,
    unavailable,
    actions: { confirm: !!proposal && !unavailable, reject: !!proposal, reread: status !== 'running' },
    // An observation is only meaningful against a confirmed profile: nothing
    // is read from a domain Forge was never told to watch.
    observation: profile && !unavailable ? (observationText(observed, now) || 'Nothing observed yet.') : '',
    error: [deployment.error, profile ? observed?.error : null].filter(Boolean).join(' · '),
    note: deployment.reread_requested ? 'A re-read is queued for the next cycle.' : '',
  }
}
