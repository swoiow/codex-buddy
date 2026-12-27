export interface ThreadState {
  thread_id: string;
  busy: boolean;
  active_turn: string | null;
}
export interface ApprovalRequest {
  id: string;
  thread_id: string;
  turn_id: string;
  method: string;
  digest: string;
  params: Record<string, unknown>;
  expires_in: number;
  allowed_decisions: ("accept" | "decline")[];
  accept_error: string | null;
}
export interface ApprovalRecord {
  id: string;
  method: string;
  thread_id: string;
  state: string;
  decision: string | null;
}
export interface TeamWorkflow {
  id: string;
  selection?: Partial<ModelSelection>;
  workspace_id?: string | null;
  execution_mode?: "native" | "read-only";
  runtime_available?: boolean;
  plan_revision?: number;
  held?: boolean;
  state: string;
  threads: {
    step: string;
    state: string;
    thread_id: string | null;
    recovery_error?: string | null;
    agent_id?: string;
    role_name?: string;
    assignments?: string[];
    selection?: Partial<ModelSelection>;
  }[];
}
export interface TurnEvidence {
  thread_id: string;
  turn_id: string;
  turn_status: string;
  state: string;
  selection: string | null;
  text: string | null;
  digest: string | null;
  truncated: boolean;
}

export const roles = [
  "operator",
  "architect",
  "analyst",
  "backend",
  "frontend",
  "auditor",
] as const;
export type Role = (typeof roles)[number];
export type JobState =
  | "queued"
  | "dispatching"
  | "running"
  | "verifying"
  | "uncertain"
  | "accepted"
  | "failed"
  | "cancelled";
export interface Job {
  id: string;
  kind?: "task" | "summary" | "planner" | "superseded";
  assignment?: string | null;
  session: string;
  transport: "app-server" | "hook";
  role: Role;
  prompt: string;
  state: JobState;
  turn: string | null;
  evidence: string | null;
  error_message?: string | null;
  error_info?: string | null;
  /** Per-turn model choice: absent/null inherits, {} is native default. */
  selection?: Partial<ModelSelection> | null;
  workflow: string | null;
  dependencies: string;
  due: string;
  created: string;
  after_turn: string | null;
  completion_policy: "manual" | "runtime_completed";
}
export interface NewJob {
  id: string;
  session: string;
  transport: Job["transport"];
  role: Role;
  prompt: string;
  depends_on?: string[];
  due?: string;
  after_turn?: string;
  completion_policy?: Job["completion_policy"];
  /** Absent inherits the session selection; {} clears to native defaults. */
  selection?: ModelSelection | Record<string, never>;
}
export interface Step {
  id: string;
  role: Role;
  prompt: string;
  depends_on: string[];
}
export interface WorkflowManifest {
  id: string;
  selection?: ModelSelection;
  workspace_id?: string;
  steps: Step[];
}
export interface ThreadSnapshot {
  threads: ThreadState[];
  /** Dedicated threads parked by supervision, mapped to the operator-actionable reason. */
  blocked_threads?: Record<string, string>;
  configured_threads: string[];
  role_threads: Partial<Record<Role, string>>;
  default_thread: string | null;
  capture_text: boolean;
  approvals_enabled: boolean;
}
export interface Provider {
  name: string;
  tool: string;
}
export interface FactEvidence {
  provider: string;
  tool: string;
  retrieved_at: string;
  sha256: string;
  data: unknown;
}
export interface Health {
  status: "ok";
  mode: "read-only" | "write-enabled";
  managed_threads: string[];
  /** Count only; which threads are blocked stays on the authenticated threads projection. */
  blocked_threads?: number;
  /** App Server version lock verdict; null until first connection initializes. */
  codex?: {
    version: string | null;
    platform_os: string | null;
    verified: boolean | null;
    level: string | null;
  } | null;
}
export interface EventRow {
  seq: number;
  id?: string;
  source: string;
  session_id: string;
  kind: string;
  at: string;
  turn_id?: string;
  error_message?: string;
  error_info?: string;
  error_will_retry?: boolean;
  agent_id?: string;
  agent_type?: string;
  tool_name?: string;
  status?: string;
  item_type?: string;
  prompt?: string;
  last_assistant_message?: string;
  delta?: string;
}

export interface WorkspaceOption {
  id: string;
  label: string;
  policy: "read-only";
}
export interface Capabilities {
  contract: 1;
  features: {
    static_jobs: boolean;
    hook_continuation: boolean;
    interactive_stop?: boolean;
    web_push?: boolean;
    static_teams: boolean;
    dynamic_teams: boolean;
    manual_composition?: boolean;
    agent_lifecycle?: boolean;
    profile_assets?: boolean;
    ai_planning?: boolean;
    plan_revisions?: boolean;
    manual_approvals: boolean;
    runtime_text: boolean;
    facts: boolean;
    model_selection: boolean;
    provider_selection: boolean;
    reusable_threads: boolean;
    schedule_editing: boolean;
    automatic_summary: boolean;
    workflow_reports?: boolean;
    summary_jobs?: boolean;
  };
  workspaces: WorkspaceOption[];
  model_providers?: string[];
}

export interface ManagedSession {
  id: string;
  recovery_error?: string | null;
  selection?: Partial<ModelSelection>;
  name: string;
  workspace_id: string;
  thread_id: string | null;
  state: "queued" | "creating" | "ready" | "paused" | "uncertain" | "retired";
  created: string;
  updated: string;
  available: boolean;
  configuration_available: boolean;
  connected: boolean;
  busy: boolean;
  can_pause: boolean;
  can_resume: boolean;
  can_retire: boolean;
  can_prune?: boolean;
}

export interface ModelSelection {
  model: string;
  provider: string | null;
  /** Reasoning level for turns under this selection; null inherits Codex config. */
  effort?: string | null;
}
export interface RuntimeModel {
  model: string;
  label: string;
  default: boolean;
  efforts?: string[];
  default_effort?: string | null;
}
export interface ModelCatalog {
  provider: string | null;
  models: RuntimeModel[];
}

export interface ReportEntry {
  job: Job;
  dependencies: string[];
  unaccepted_dependencies: string[];
  runtime: TurnEvidence | null;
}
export interface WorkflowReport {
  workflow_id: string;
  source_state: string;
  source_counts: Partial<Record<JobState, number>>;
  source_total: number;
  failure_policy?: FailurePolicy | null;
  preparation: TeamWorkflow | null;
  sources: ReportEntry[];
  summary: ReportEntry | null;
  summary_targets: { session: string; label: string }[];
  can_summarize: boolean;
}

export interface RoleSpec {
  id: string;
  name: string;
  base_prompt: string;
}
export interface AgentSpec {
  id: string;
  role_id: string;
  selection?: ModelSelection;
}
export interface StageAssignment {
  id: string;
  agent_id: string;
  stage: string;
  task: string;
  acceptance: string[];
  depends_on: string[];
  completion_policy?: Job["completion_policy"];
}
export type FailurePolicy = "continue_independent" | "stop_pending";
export interface ExecutionPlan {
  id: string;
  version: 2;
  workspace_id: string;
  objective: string;
  failure_policy?: FailurePolicy;
  roles: RoleSpec[];
  agents: AgentSpec[];
  assignments: StageAssignment[];
  selection?: ModelSelection;
}

export type RoleContent = Omit<RoleSpec, "id">;
export type TeamContent = {
  roles: RoleSpec[];
  agents: Omit<AgentSpec, "selection">[];
  assignments: StageAssignment[];
};
export interface ProfileMeta {
  id: string;
  revision: number;
  kind: "role" | "team";
  name: string;
  updated: string;
}
export type Profile =
  | (ProfileMeta & { kind: "role"; content: RoleContent })
  | (ProfileMeta & { kind: "team"; content: TeamContent });
export type ProfileSave = {
  id: string;
  expected_revision: number;
  name: string;
} & ({ kind: "role"; content: RoleContent } | { kind: "team"; content: TeamContent });

export interface PlanningRequest {
  id: string;
  session: string;
  workspace_id: string;
  objective: string;
  max_agents: number;
  max_stages: number;
  profiles: { id: string; revision: number }[];
}
export type PlanningProposal = TeamContent & { rationale: string };
export interface PlanningResult {
  request: PlanningRequest;
  state: JobState | "projecting" | "proposed" | "invalid" | "unavailable";
  proposal: PlanningProposal | null;
  digest: string | null;
}

export interface RevisionState {
  plan: ExecutionPlan;
  revision: number;
  held: boolean;
  boundary: string;
  can_revise: boolean;
  can_resume: boolean;
  stages: {
    id: string;
    job_id: string;
    state: JobState;
    turn: string | null;
    evidence: string | null;
  }[];
  history: { revision: number; created: string; reason: string }[];
}
export interface RevisionSnapshot {
  revision: number;
  plan: ExecutionPlan;
  evidence: unknown[];
  request: RevisionRequest | null;
}
export interface ConversationEntry {
  job: Job;
  runtime: TurnEvidence | null;
}
export interface ConversationHistory {
  session_id: string;
  thread_id: string | null;
  capture_text: boolean;
  entries: ConversationEntry[];
  next_cursor: string | null;
}

export interface RevisionRequest {
  id: string;
  expected_revision: number;
  boundary: string;
  reason: string;
  assignments: StageAssignment[];
}

export interface StopInteraction {
  id: string;
  session_id: string;
  turn_id: string;
  expires_at: string;
  /** Exact observation event this window is bound to; match its text by id only. */
  observation_id: string;
  context_digest: string;
  /** Dispatch path that completed the turn: native hook or App Server. */
  source: "hook" | "app-server";
  /** Continuation chain depth of the completed job. */
  chain: number;
}

export interface PrunePreview {
  session_id: string;
  source_thread_id: string;
  new_thread_id?: string;
  keep_turns: number;
  estimate_method: string;
  turns_total: number;
  turns_pruned: number;
  tool_pairs_removed: number;
  reasoning_removed: number;
  commentary_removed: number;
  records_before: number;
  records_after: number;
  estimated_tokens_before: number;
  estimated_tokens_after: number;
}
