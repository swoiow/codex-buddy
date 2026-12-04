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
