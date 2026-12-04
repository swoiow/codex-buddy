export interface ThreadState {
  thread_id: string
  busy: boolean
  active_turn: string | null
}
export interface ApprovalRequest {
  id: string
  thread_id: string
  turn_id: string
  method: string
  digest: string
  params: Record<string, unknown>
  expires_in: number
}
export interface ApprovalRecord {
  id: string
  method: string
  thread_id: string
  state: string
  decision: string | null
}
export interface TeamWorkflow {
  id: string
  state: string
  threads: { step: string; state: string; thread_id: string | null }[]
}
export interface TurnEvidence {
  thread_id: string
  turn_id: string
  turn_status: string
  state: string
  selection: string | null
  text: string | null
  digest: string | null
  truncated: boolean
}

export const roles = ['operator', 'architect', 'analyst', 'backend', 'frontend', 'auditor'] as const
export type Role = typeof roles[number]
export type JobState = 'queued' | 'dispatching' | 'running' | 'verifying' | 'uncertain' | 'accepted' | 'failed' | 'cancelled'
export interface Job {
  id: string
  session: string
  transport: 'app-server' | 'hook'
  role: Role
  prompt: string
  state: JobState
  turn: string | null
  evidence: string | null
  workflow: string | null
  dependencies: string
  due: string
  created: string
  after_turn: string | null
  completion_policy: 'manual' | 'runtime_completed'
}
export interface NewJob {
  id: string
  session: string
  transport: Job['transport']
  role: Role
  prompt: string
  depends_on?: string[]
  due?: string
  after_turn?: string
  completion_policy?: Job['completion_policy']
}
export interface Step {
  id: string
  role: Role
  prompt: string
  depends_on: string[]
}
export interface WorkflowManifest {
  id: string
  steps: Step[]
}
export interface ThreadSnapshot {
  threads: ThreadState[]
  configured_threads: string[]
  role_threads: Partial<Record<Role, string>>
  default_thread: string | null
  capture_text: boolean
  approvals_enabled: boolean
}
export interface Provider { name: string; tool: string }
export interface Health { status: 'ok'; mode: 'read-only' | 'write-enabled'; managed_threads: string[] }
export interface EventRow {
  seq: number
  source: string
  session_id: string
  kind: string
  at: string
  turn_id?: string
  agent_id?: string
  agent_type?: string
  tool_name?: string
  status?: string
  item_type?: string
  prompt?: string
  last_assistant_message?: string
  delta?: string
}
