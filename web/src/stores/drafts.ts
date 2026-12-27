import { ref } from "vue";
import { defineStore } from "pinia";
import type {
  AgentSpec,
  ExecutionPlan,
  Job,
  ModelSelection,
  ProfileMeta,
  Role,
  RoleSpec,
  StageAssignment,
  Step,
} from "../types/operator";

export interface TaskDraft {
  revision: number;
  initialized: boolean;
  workspaceInitialized: boolean;
  transport: Job["transport"] | "workspace";
  workspace: string;
  role: Role;
  target: string;
  appliedPreferredThread: string;
  hookTurn: string;
  prompt: string;
  due: string;
  predecessors: string[];
  runtimeOnly: boolean;
  selection: ModelSelection | undefined;
}

export interface TeamDraft {
  workspaceInitialized: boolean;
  modeInitialized: boolean;
  mode: "static" | "dynamic";
  objective: string;
  workspace: string;
  steps: Step[];
  ordinal: number;
  selection: ModelSelection | undefined;
}

export interface CompositionDraft {
  workspaceInitialized: boolean;
  workspace: string;
  objective: string;
  failurePolicy: ExecutionPlan["failure_policy"] | "";
  roles: RoleSpec[];
  agents: AgentSpec[];
  assignments: StageAssignment[];
  criteria: Record<string, string>;
  selection: ModelSelection | undefined;
  profileKind: "role" | "team";
  profileId: string;
  profileVersion: number | null;
  draftRole: string;
  profileName: string;
  roleOrigins: Record<string, ProfileMeta>;
  teamOrigin: ProfileMeta | undefined;
  newAssetId: string;
}

export interface ThreadCreateDraft {
  workspaceInitialized: boolean;
  name: string;
  workspace: string;
  selection: ModelSelection | undefined;
}

export interface ConversationDraft {
  text: string;
  completionPolicy: Job["completion_policy"];
  revision: number;
  /** Per-turn model/effort override; undefined after init means native defaults. */
  selection: ModelSelection | undefined;
  selectionInitialized: boolean;
}

export interface TextDraft {
  text: string;
}

function newTaskDraft(): TaskDraft {
  return {
    revision: 0,
    initialized: false,
    workspaceInitialized: false,
    transport: "app-server",
    workspace: "",
    role: "operator",
    target: "",
    appliedPreferredThread: "",
    hookTurn: "",
    prompt: "",
    due: "",
    predecessors: [],
    runtimeOnly: false,
    selection: undefined,
  };
}

function newTeamDraft(): TeamDraft {
  return {
    workspaceInitialized: false,
    modeInitialized: false,
    mode: "static",
    objective: "",
    workspace: "",
    steps: [],
    ordinal: 0,
    selection: undefined,
  };
}

function newCompositionDraft(): CompositionDraft {
  return {
    workspaceInitialized: false,
    workspace: "",
    objective: "",
    failurePolicy: "",
    roles: [],
    agents: [],
    assignments: [],
    criteria: {},
    selection: undefined,
    profileKind: "role",
    profileId: "",
    profileVersion: null,
    draftRole: "",
    profileName: "",
    roleOrigins: {},
    teamOrigin: undefined,
    newAssetId: "",
  };
}

function newThreadCreateDraft(): ThreadCreateDraft {
  return { workspaceInitialized: false, name: "", workspace: "", selection: undefined };
}

/** User-authored input only: drafts never persist credentials or runtime projections. */
export const useDraftStore = defineStore("drafts", () => {
  const task = ref<TaskDraft>(newTaskDraft());
  const team = ref<TeamDraft>(newTeamDraft());
  const composition = ref<CompositionDraft>(newCompositionDraft());
  const threadCreate = ref<ThreadCreateDraft>(newThreadCreateDraft());
  const conversations = ref<Record<string, ConversationDraft>>({});
  const reviews = ref<Record<string, TextDraft>>({});
  const steeringInputs = ref<Record<string, TextDraft>>({});
  const epoch = ref(0);

  function conversation(threadId: string): ConversationDraft {
    conversations.value[threadId] ??= {
      text: "",
      completionPolicy: "runtime_completed",
      revision: 0,
      selection: undefined,
      selectionInitialized: false,
    };
    return conversations.value[threadId];
  }

  function setConversationText(threadId: string, text: string): void {
    const draft = conversation(threadId);
    if (draft.text === text) return;
    draft.text = text;
    draft.revision++;
  }

  /**
   * Seed the per-turn picker from the session default exactly once.
   * Later operator polls must never overwrite a choice the operator
   * already made in the composer (same guard as TeamBuilder mode).
   */
  function initializeConversationSelection(
    threadId: string,
    selection: ModelSelection | undefined,
  ): void {
    const draft = conversation(threadId);
    if (draft.selectionInitialized) return;
    draft.selectionInitialized = true;
    draft.selection = selection ? { ...selection } : undefined;
  }

  function setConversationSelection(threadId: string, selection: ModelSelection | undefined): void {
    const draft = conversation(threadId);
    draft.selectionInitialized = true;
    draft.selection = selection;
  }

  function setConversationPolicy(threadId: string, policy: Job["completion_policy"]): void {
    const draft = conversation(threadId);
    if (draft.completionPolicy === policy) return;
    draft.completionPolicy = policy;
    draft.revision++;
  }

  /** A response may clear only the exact input snapshot that authorized its request. */
  function completeConversation(threadId: string, revision: number, sentEpoch: number): boolean {
    const draft = conversations.value[threadId];
    if (sentEpoch !== epoch.value || !draft || draft.revision !== revision) return false;
    draft.text = "";
    draft.revision++;
    return true;
  }

  function review(jobId: string): TextDraft {
    reviews.value[jobId] ??= { text: "" };
    return reviews.value[jobId];
  }

  function steering(threadId: string, turnId: string): TextDraft {
    const key = JSON.stringify([threadId, turnId]);
    steeringInputs.value[key] ??= { text: "" };
    return steeringInputs.value[key];
  }

  function clear(): void {
    epoch.value++;
    task.value = newTaskDraft();
    team.value = newTeamDraft();
    composition.value = newCompositionDraft();
    threadCreate.value = newThreadCreateDraft();
    conversations.value = {};
    reviews.value = {};
    steeringInputs.value = {};
  }

  return {
    task,
    team,
    composition,
    threadCreate,
    epoch,
    conversation,
    setConversationText,
    initializeConversationSelection,
    setConversationSelection,
    setConversationPolicy,
    completeConversation,
    review,
    steering,
    clear,
  };
});
