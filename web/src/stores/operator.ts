import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { ApiError, describeError, operatorRequest } from '../api/client'
import { useConnectionStore } from './connection'
import type { ApprovalRecord, ApprovalRequest, Capabilities, Job, ManagedSession, ModelCatalog, ModelSelection, Provider, TeamWorkflow, ThreadSnapshot, TurnEvidence, WorkflowReport } from '../types/operator'

export const useOperatorStore = defineStore('operator', () => {
  const connection = useConnectionStore()
  const status = ref<'locked' | 'checking' | 'ready' | 'stale'>('locked')
  const jobs = ref<Job[]>([])
  const snapshot = ref<ThreadSnapshot | null>(null)
  const capabilities = ref<Capabilities | null>(null)
  const providers = ref<Provider[]>([])
  const approvals = ref<ApprovalRequest[]>([])
  const history = ref<ApprovalRecord[]>([])
  const workflows = ref<TeamWorkflow[]>([])
  const sessions = ref<ManagedSession[]>([])
  const dynamicEnabled = ref(false)
  const busy = ref(false)
  const error = ref('')
  const notice = ref('')
  const uncertain = ref('')
  const lastSync = ref<number | null>(null)
  const canMutate = computed(() => connection.writeEnabled && status.value === 'ready' && !busy.value && !uncertain.value)
  const hasSession = computed(() => status.value !== 'locked')
  let credential = ''
  let generation = 0
  let read: AbortController | undefined

  function resetData() {
    jobs.value = []
    snapshot.value = null
    capabilities.value = null
    providers.value = []
    approvals.value = []
    history.value = []
    workflows.value = []
    sessions.value = []
    dynamicEnabled.value = false
    lastSync.value = null
  }
  function lock(reason = '') {
    generation++
    read?.abort()
    read = undefined
    credential = ''
    resetData()
    status.value = 'locked'
    busy.value = false
    uncertain.value = ''
    notice.value = ''
    error.value = reason
  }
  async function unlock(token: string) {
    if (!connection.writeEnabled || !token.trim()) return
    lock()
    credential = token
    status.value = 'checking'
    await refresh()
  }
  async function refresh() {
    if (!connection.writeEnabled || !credential || read || busy.value) return false
    const current = generation
    const controller = new AbortController()
    read = controller
    const valid = () => generation === current && read === controller
    const get = <T>(path: string) => operatorRequest<T>(credential, path, undefined, controller.signal)
    try {
      // Authenticate once before retrieving any additional protected snapshot.
      const catalog = await get<Capabilities>('capabilities')
      if (catalog.contract !== 1 || !catalog.features || !Array.isArray(catalog.workspaces)) throw new Error('Unsupported capability contract')
      if (!valid() || !connection.writeEnabled) return false
      const threads = await get<ThreadSnapshot>('threads')
      if (!valid() || !connection.writeEnabled) return false
      const [queue, facts, inbox, teams, managed] = await Promise.all([
        get<{ jobs: Job[] }>('jobs'),
        get<{ providers: Provider[] }>('facts'),
        get<{ pending: ApprovalRequest[]; history: ApprovalRecord[] }>('approvals'),
        get<{ enabled: boolean; workflows: TeamWorkflow[] }>('teams/dynamic'),
        get<{ sessions: ManagedSession[] }>('sessions'),
      ])
      if (!valid() || !connection.writeEnabled) return false
      capabilities.value = catalog
      snapshot.value = threads
      jobs.value = queue.jobs
      providers.value = facts.providers
      approvals.value = inbox.pending
      history.value = inbox.history
      workflows.value = teams.workflows
      sessions.value = managed.sessions
      dynamicEnabled.value = catalog.features.dynamic_teams && teams.enabled
      lastSync.value = Date.now()
      if (status.value !== 'ready') error.value = ''
      status.value = 'ready'
      return true
    } catch (cause) {
      if (!valid()) return false
      if (cause instanceof ApiError && [401, 403].includes(cause.status)) lock(describeError(cause))
      else {
        status.value = 'stale'
        approvals.value = []
        error.value = describeError(cause)
      }
      return false
    } finally {
      if (read === controller) read = undefined
    }
  }

  async function mutate<T>(path: string, body: object, message: string, reference = ''): Promise<T | undefined> {
    if (!canMutate.value) return
    const current = generation
    read?.abort()
    read = undefined
    busy.value = true
    error.value = ''
    notice.value = ''
    let sent = false
    try {
      const plan = body as { selection?: ModelSelection; agents?: { selection?: ModelSelection }[] }
      const selections = [plan.selection, ...(path === 'plans' ? (plan.agents ?? []).map(agent=>agent.selection) : [])]
      const catalogs = new Map<string | null, ModelCatalog>()
      for (const selection of selections) {
        if (!selection) continue
        let catalog = catalogs.get(selection.provider)
        if (!catalog) {
          catalog = await operatorRequest<ModelCatalog>(credential, 'models/discover', { provider: selection.provider })
          if (current !== generation || !connection.writeEnabled) return
          catalogs.set(selection.provider, catalog)
        }
        if (catalog.provider !== selection.provider || !catalog.models.some(model => model.model === selection.model)) {
          error.value = 'Selected model is no longer in the runtime catalog. Refresh the selection.'
          return
        }
      }
      sent = true
      const result = await operatorRequest<T>(credential, path, body)
      if (current !== generation) return
      notice.value = message
      return result
    } catch (cause) {
      if (current !== generation) return
      if (cause instanceof ApiError && [401, 403].includes(cause.status)) lock(describeError(cause))
      else if (!sent) error.value = describeError(cause)
      else if (cause instanceof ApiError && cause.status >= 400 && cause.status < 500 && cause.status !== 408) {
        error.value = describeError(cause) + ' Refresh and inspect the current state.'
      } else {
        uncertain.value = (reference ? reference + ': ' : '') + 'Delivery was not confirmed. Inspect the refreshed ledger before any new command.'
        error.value = describeError(cause)
      }
      return undefined
    } finally {
      if (current === generation) {
        busy.value = false
        await refresh()
      }
    }
  }
  async function readRevision<T>(workflow: string, signal?: AbortSignal) {
    if (!credential || !connection.writeEnabled || status.value !== 'ready' || !capabilities.value?.features.plan_revisions) return null
    const current = generation
    try {
      const value = await operatorRequest<T>(credential, 'plans/'+encodeURIComponent(workflow)+'/revision', undefined, signal)
      return current === generation && connection.writeEnabled && status.value === 'ready' ? value : null
    } catch (cause) {
      if (current === generation && cause instanceof ApiError && [401,403].includes(cause.status)) lock(describeError(cause))
      throw cause
    }
  }
  async function readPlanning<T>(id?: string, signal?: AbortSignal) {
    if (!credential || !connection.writeEnabled || status.value !== 'ready' || !capabilities.value?.features.ai_planning) return null
    const current = generation
    try {
      const value = await operatorRequest<T>(credential, 'planning' + (id ? '/'+encodeURIComponent(id) : ''), undefined, signal)
      return current === generation && connection.writeEnabled && status.value === 'ready' ? value : null
    } catch (cause) {
      if (current === generation && cause instanceof ApiError && [401,403].includes(cause.status)) lock(describeError(cause))
      throw cause
    }
  }
  async function readProfiles<T>(id?: string, signal?: AbortSignal) {
    if (!credential || !connection.writeEnabled || status.value !== 'ready' || !capabilities.value?.features.profile_assets) return null
    const current = generation
    try {
      const value = await operatorRequest<T>(credential, 'profiles' + (id ? '/'+encodeURIComponent(id) : ''), undefined, signal)
      return current === generation && connection.writeEnabled && status.value === 'ready' ? value : null
    } catch (cause) {
      if (current === generation && cause instanceof ApiError && [401,403].includes(cause.status)) lock(describeError(cause))
      throw cause
    }
  }
  async function readReport(workflow: string, signal?: AbortSignal) {
    if (!credential || !connection.writeEnabled || status.value !== 'ready' || !capabilities.value?.features.workflow_reports) return null
    const current = generation
    try {
      const value = await operatorRequest<WorkflowReport>(credential, 'workflows/' + encodeURIComponent(workflow) + '/report', undefined, signal)
      if (current !== generation || !connection.writeEnabled || status.value !== 'ready') return null
      if (value.workflow_id !== workflow || !Array.isArray(value.sources)) throw new Error('Invalid report')
      return value
    } catch (cause) {
      if (current === generation && cause instanceof ApiError && [401,403].includes(cause.status)) lock(describeError(cause))
      throw cause
    }
  }
  async function readModels(provider: string | null, signal?: AbortSignal) {
    if (!credential || !connection.writeEnabled || status.value !== 'ready' || !capabilities.value?.features.model_selection) return null
    const current = generation
    const value = await operatorRequest<ModelCatalog>(credential, 'models/discover', { provider }, signal)
    if (current !== generation || !connection.writeEnabled) return null
    if (value.provider !== provider || !Array.isArray(value.models)) throw new Error('Invalid model catalog')
    return value
  }
  async function readEvidence(job: Job, signal?: AbortSignal) {
    if (!credential || !connection.writeEnabled || status.value !== 'ready' || !job.turn) return null
    const current = generation
    const value = await operatorRequest<TurnEvidence>(credential, 'turns/evidence',
      { thread_id: job.session, turn_id: job.turn }, signal)
    return current === generation ? value : null
  }
  async function readFact(provider: string, args: object) {
    if (!credential || !connection.writeEnabled || status.value !== 'ready') return null
    const current = generation
    const value = await operatorRequest<Record<string, unknown>>(credential, 'facts/' + encodeURIComponent(provider), args)
    return current === generation ? value : null
  }
  async function reconcile() {
    const current = generation
    read?.abort()
    read = undefined
    const fresh = await refresh()
    if (fresh && current === generation && status.value === 'ready' &&
      window.confirm('Have you inspected the ledger and runtime? This only clears the UI warning; it does not retry or resolve a server job.')) uncertain.value = ''
  }
  return { status, jobs, snapshot, capabilities, providers, approvals, history, workflows, sessions, dynamicEnabled,
    busy, error, notice, uncertain, lastSync, canMutate, hasSession, unlock, lock, refresh, mutate,
    readRevision, readPlanning, readProfiles, readReport, readModels, readEvidence, readFact, reconcile }
})
