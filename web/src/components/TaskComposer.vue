<script setup lang="ts">
import { computed, ref, toRefs, watch } from "vue";
import ModelPicker from "./ModelPicker.vue";
import { useDraftStore } from "../stores/drafts";
import { useOperatorStore } from "../stores/operator";
import { useObserverStore } from "../stores/observer";
import { roleLabel, shortId, threadLabel, titleOf } from "../domain/jobs";
import { operatorBlockReason, requiredTextError, textLength } from "../domain/validation";
import { roles, type Job, type NewJob, type TeamWorkflow } from "../types/operator";

const props = defineProps<{ preferredThread?: string }>();
const emit = defineEmits<{ queued: [id: string] }>();
const operator = useOperatorStore();
const drafts = useDraftStore();
const draft = drafts.task;
const {
  selection,
  transport,
  workspace,
  role,
  target,
  hookTurn,
  prompt,
  due,
  predecessors,
  runtimeOnly,
} = toRefs(draft);
const selectionReady = ref(true);
const observer = useObserverStore();
const workspaces = computed(() => operator.capabilities?.workspaces ?? []);
watch(
  [workspaces, () => operator.status],
  ([list, status]) => {
    if (draft.workspaceInitialized || status !== "ready") return;
    workspace.value = list[0]?.id ?? "";
    draft.workspaceInitialized = true;
  },
  { immediate: true },
);
// Set by chooseHook while it retargets: the target watcher must not clear
// the hook turn that chooseHook is about to assign for that same target.
let suppressHookTurnClear = false;
const formError = ref("");
const submitting = ref(false);
const threadTargets = computed(() => {
  const bound = operator.snapshot?.role_threads[role.value];
  const configured = bound ? [bound] : (operator.snapshot?.configured_threads ?? []);
  const reusable = operator.sessions
    .filter((session) => session.available && session.thread_id)
    .map((session) => session.thread_id!);
  return [...new Set([...configured, ...reusable])];
});
const hookEnabled = computed(() => operator.capabilities?.features.hook_continuation === true);
const hookTargets = computed(() =>
  hookEnabled.value && observer.status === "connected"
    ? observer.hookTargets.filter(
        (event) =>
          !operator.snapshot?.configured_threads.includes(event.session_id) &&
          !operator.workflows.some((workflow) =>
            workflow.threads.some((thread) => thread.thread_id === event.session_id),
          ) &&
          !operator.sessions.some((session) => session.thread_id === event.session_id),
      )
    : [],
);
const chosenHook = computed(() =>
  hookTargets.value.find(
    (event) => event.session_id === target.value && event.turn_id === hookTurn.value,
  ),
);
const chosenThread = computed(() =>
  operator.snapshot?.threads.find((thread) => thread.thread_id === target.value),
);
const candidates = computed(() =>
  operator.jobs.filter(
    (job) => job.session === target.value && job.state === "accepted" && job.kind !== "planner",
  ),
);
watch(
  [threadTargets, () => operator.dynamicEnabled, () => operator.status],
  () => {
    if (draft.initialized || operator.status !== "ready") return;
    draft.initialized = true;
    if (!threadTargets.value.length && operator.dynamicEnabled) {
      transport.value = "workspace";
      return;
    }
    target.value = threadTargets.value.includes(operator.snapshot?.default_thread ?? "")
      ? operator.snapshot!.default_thread!
      : (threadTargets.value[0] ?? "");
  },
  { immediate: true },
);
watch(
  () => props.preferredThread,
  (thread) => {
    if (thread && thread !== draft.appliedPreferredThread) {
      draft.appliedPreferredThread = thread;
      transport.value = "app-server";
      target.value = thread;
    }
  },
  { immediate: true },
);
function displayThread(id: string) {
  const session = operator.sessions.find((item) => item.thread_id === id);
  return session
    ? session.name +
        " · " +
        (workspaces.value.find((item) => item.id === session.workspace_id)?.label ||
          session.workspace_id)
    : threadLabel(id, operator.snapshot);
}
watch([transport, role], () => {
  runtimeOnly.value = false;
});
watch(
  transport,
  (value) => {
    if (value === "hook") {
      target.value = "";
      hookTurn.value = "";
      predecessors.value = [];
    }
  },
  { flush: "sync" },
);
watch(
  target,
  () => {
    predecessors.value = [];
    if (!suppressHookTurnClear) hookTurn.value = "";
  },
  { flush: "sync" },
);
function chooseHook(event: Event) {
  const value = (event.target as HTMLSelectElement).value;
  const chosen = hookTargets.value.find((item) => String(item.seq) === value);
  // Explicit suppression, not watcher-flush ordering: retargeting to the
  // hook's session is not an explicit target change, so the target watcher
  // must keep the hook turn assigned below.
  suppressHookTurnClear = true;
  try {
    target.value = chosen?.session_id ?? "";
  } finally {
    suppressHookTurnClear = false;
  }
  hookTurn.value = chosen?.turn_id ?? "";
}
watch(
  [transport, workspace, role, target, hookTurn, prompt, due, predecessors, runtimeOnly, selection],
  () => draft.revision++,
  { deep: true, flush: "sync" },
);
const instructionError = computed(() => requiredTextError(prompt.value, "Task instruction", 16000));
const missingPredecessors = computed(() =>
  predecessors.value.filter((id) => !candidates.value.some((job) => job.id === id)),
);
const targetError = computed(() => {
  if (transport.value === "workspace") {
    if (!operator.dynamicEnabled) return "New workspace threads are unavailable on this backend.";
    if (!workspaces.value.some((item) => item.id === workspace.value))
      return workspace.value
        ? "The selected workspace is unavailable. Choose a workspace explicitly; your instruction is retained."
        : "Choose an authorized workspace.";
    if (!selectionReady.value)
      return "Resolve the runtime model selection before queuing this task.";
  } else if (transport.value === "app-server") {
    if (!threadTargets.value.includes(target.value))
      return target.value
        ? "The selected thread is unavailable. Choose another thread explicitly; your instruction is retained."
        : "Choose an available execution thread.";
  } else {
    if (!hookEnabled.value) return "CLI continuation is unavailable on this backend.";
    if (!chosenHook.value)
      return "Select an available observed CLI turn. The original turn is never replaced automatically.";
  }
  return "";
});
const blockedReason = computed(
  () =>
    operatorBlockReason(operator) ||
    targetError.value ||
    instructionError.value ||
    (due.value && !Number.isFinite(new Date(due.value).getTime())
      ? "Choose a valid local date and time."
      : "") ||
    (transport.value !== "workspace" && missingPredecessors.value.length
      ? "A selected predecessor is no longer in the accepted snapshot. Inspect or remove it before submitting."
      : ""),
);
const valid = computed(() => !submitting.value && !blockedReason.value);
function clearSubmittedInput(revision: number, epoch: number): void {
  if (drafts.epoch !== epoch || drafts.task !== draft || draft.revision !== revision) return;
  prompt.value = "";
  due.value = "";
  predecessors.value = [];
  runtimeOnly.value = false;
}
async function submit() {
  if (!valid.value) return;
  submitting.value = true;
  try {
    await submitTask();
  } finally {
    submitting.value = false;
  }
}
async function submitTask() {
  formError.value = "";
  let iso: string | undefined;
  if (due.value) {
    const time = new Date(due.value);
    if (!Number.isFinite(time.getTime())) {
      formError.value = "Choose a valid local date and time.";
      return;
    }
    iso = time.toISOString();
  }
  const id = crypto.randomUUID();
  const revision = draft.revision;
  const epoch = drafts.epoch;
  if (transport.value === "workspace") {
    const result = await operator.mutate<TeamWorkflow>(
      "teams/dynamic",
      {
        id,
        workspace_id: workspace.value,
        ...(selection.value ? { selection: selection.value } : {}),
        steps: [
          {
            id: "task",
            role: role.value,
            prompt: prompt.value.trim(),
            ...(iso ? { due: iso } : {}),
          },
        ],
      },
      "Fresh thread preparation queued.",
      "Workflow " + id,
    );
    if (result) {
      clearSubmittedInput(revision, epoch);
      emit("queued", result.id);
    }
    return;
  }
  const body: NewJob = {
    id,
    session: target.value,
    transport: transport.value,
    role: role.value,
    prompt: prompt.value.trim(),
    ...(iso ? { due: iso } : {}),
    ...(predecessors.value.length ? { depends_on: [...predecessors.value] } : {}),
    ...(transport.value === "hook" ? { after_turn: chosenHook.value!.turn_id } : {}),
    ...(transport.value === "app-server" && role.value === "operator" && runtimeOnly.value
      ? { completion_policy: "runtime_completed" as const }
      : {}),
  };
  const result = await operator.mutate<Job>(
    "jobs",
    body,
    "Task queued. Execution is tracked by the ledger.",
    "Task " + id,
  );
  if (result) {
    clearSubmittedInput(revision, epoch);
    emit("queued", result.id);
  }
}
</script>
<template>
  <section data-testid="task-composer" class="panel">
    <div class="mb-4">
      <h2 class="title">New task</h2>
      <p class="help mt-1">
        Describe the work. Choose an owned execution target; Buddy queues it with a durable
        identity.
      </p>
    </div>
    <form class="grid gap-4" @submit.prevent="submit">
      <fieldset :disabled="!operator.canMutate || submitting" class="grid gap-4 min-w-0">
        <div
          class="flex flex-wrap gap-1 rounded-lg bg-canvas p-1"
          role="group"
          aria-label="Execution mode"
        >
          <button
            type="button"
            class="flex-1 rounded-md px-2 py-2 text-xs font-medium"
            :class="transport === 'app-server' ? 'bg-white shadow-sm' : ''"
            data-testid="mode-existing"
            :aria-pressed="transport === 'app-server'"
            :disabled="!threadTargets.length"
            @click="transport = 'app-server'"
          >
            Existing thread
          </button>
          <button
            type="button"
            class="flex-1 rounded-md px-2 py-2 text-xs font-medium"
            :class="transport === 'workspace' ? 'bg-white shadow-sm' : ''"
            data-testid="mode-workspace"
            :aria-pressed="transport === 'workspace'"
            :disabled="!operator.dynamicEnabled"
            @click="transport = 'workspace'"
          >
            New workspace thread
          </button>
          <button
            type="button"
            class="flex-1 rounded-md px-2 py-2 text-xs font-medium"
            :class="transport === 'hook' ? 'bg-white shadow-sm' : ''"
            :aria-pressed="transport === 'hook'"
            data-testid="mode-hook"
            :disabled="!hookEnabled"
            @click="transport = 'hook'"
          >
            CLI continuation
          </button>
        </div>
        <label class="field"
          >Role<select data-testid="task-role" v-model="role">
            <option v-for="r in roles" :key="r" :value="r">
              {{ roleLabel[r] }}
            </option>
          </select></label
        >
        <template v-if="transport === 'app-server'">
          <label class="field"
            >Execution target<select data-testid="execution-target" v-model="target" required>
              <option value="">Select configured thread</option>
              <option v-if="target && !threadTargets.includes(target)" :value="target" disabled>
                {{ displayThread(target) }} (unavailable)
              </option>
              <option v-for="id in threadTargets" :key="id" :value="id">
                {{ displayThread(id) }}
              </option>
            </select></label
          >
          <p v-if="!threadTargets.length" class="alert">
            No available thread for this role. Create or resume a reusable thread.
          </p>
          <p v-else class="help">
            {{
              chosenThread
                ? chosenThread.busy
                  ? "Thread busy; task waits until the session is eligible."
                  : "Thread connected."
                : "Thread not connected; queued work waits for the runtime."
            }}
          </p>
        </template>
        <template v-else-if="transport === 'workspace'">
          <label class="field"
            >Workspace<select
              data-testid="task-workspace-select"
              aria-label="Workspace"
              v-model="workspace"
              required
            >
              <option value="">Select workspace</option>
              <option
                v-if="workspace && !workspaces.some((item) => item.id === workspace)"
                :value="workspace"
                disabled
              >
                {{ workspace }} (unavailable)
              </option>
              <option v-for="item in workspaces" :key="item.id" :value="item.id">
                {{ item.label }}
              </option>
            </select></label
          >
          <ModelPicker
            v-if="operator.capabilities?.features.model_selection || selection"
            v-model="selection"
            v-model:ready="selectionReady"
          />
          <p class="help">
            Buddy provisions a new read-only thread using the selected server-authorized root. The
            task uses the existing workflow ledger and requires independent review. This task thread
            is isolated to its workflow. Create a reusable thread from Threads to keep the
            conversation.
          </p>
        </template>
        <template v-else>
          <label class="field"
            >Observed CLI turn<select
              data-testid="hook-target"
              :value="chosenHook ? String(chosenHook.seq) : hookTurn ? 'unavailable' : ''"
              @change="chooseHook"
              required
            >
              <option value="">Select an observed active turn</option>
              <option v-if="hookTurn && !chosenHook" value="unavailable" disabled>
                {{ shortId(target) }} · {{ shortId(hookTurn) }} (unavailable)
              </option>
              <option v-for="event in hookTargets" :key="event.seq" :value="String(event.seq)">
                {{ shortId(event.session_id) }} · {{ event.kind }} ·
                {{ shortId(event.turn_id || "") }}
              </option>
            </select></label
          >
          <p class="help">
            Requires an authenticated observer and an opted-in Stop hook. Only a matching future
            Stop can claim the task. An idle CLI cannot be awakened.
          </p>
        </template>
        <label class="field"
          >Task instruction<textarea
            data-testid="task-instruction"
            v-model="prompt"
            rows="6"
            maxlength="16000"
            :aria-invalid="Boolean(prompt && instructionError)"
            :aria-describedby="
              prompt && instructionError
                ? 'task-instruction-count task-instruction-feedback'
                : 'task-instruction-count'
            "
            required
            placeholder="Describe the objective and acceptance criteria…"
          ></textarea
          ><span id="task-instruction-count" class="help text-right"
            >{{ textLength(prompt) }} / 16000</span
          ></label
        >
        <p
          id="task-instruction-feedback"
          v-if="prompt && instructionError"
          class="error"
          role="alert"
        >
          {{ instructionError }}
        </p>
        <p v-if="targetError" data-testid="task-target-error" class="alert" role="status">
          {{ targetError }}
        </p>
        <details class="rounded-lg border border-line p-3">
          <summary data-testid="task-scheduling" class="cursor-pointer font-medium">
            Scheduling & dependencies
          </summary>
          <div class="mt-3 grid gap-3">
            <label class="field"
              >Not before (local time)<input
                data-testid="task-due"
                v-model="due"
                type="datetime-local"
              /><span class="help"
                >Empty means eligible immediately. The ledger stores UTC.</span
              ></label
            >
            <div
              v-if="transport !== 'workspace' && (candidates.length || missingPredecessors.length)"
            >
              <p class="section-title mb-2">Accepted predecessors</p>
              <label
                v-for="job in candidates.slice(0, 20)"
                :key="job.id"
                class="mb-2 flex items-start gap-2 text-xs"
                ><input
                  :data-testid="'predecessor-' + job.id"
                  v-model="predecessors"
                  type="checkbox"
                  :value="job.id"
                /><span class="min-w-0 break-words">{{ titleOf(job) }}</span></label
              >
              <label
                v-for="id in missingPredecessors"
                :key="id"
                class="mb-2 flex items-start gap-2 text-xs"
                ><input v-model="predecessors" type="checkbox" :value="id" /><span
                  >{{ shortId(id) }} · unavailable in the accepted snapshot</span
                ></label
              >
            </div>
            <label
              v-if="role === 'operator' && transport === 'app-server'"
              class="flex items-start gap-2 text-sm"
              ><input data-testid="runtime-only" v-model="runtimeOnly" type="checkbox" /><span
                >Allow runtime-only completion<span class="help block"
                  >No independent artifact or business acceptance; disabled by default.</span
                ></span
              ></label
            >
          </div>
        </details>
        <p v-if="formError" role="alert" class="error">{{ formError }}</p>
        <p
          v-if="
            blockedReason &&
            blockedReason !== targetError &&
            (!prompt || blockedReason !== instructionError)
          "
          data-testid="task-blocked"
          class="help"
          role="status"
        >
          {{ blockedReason }}
        </p>
        <button
          data-testid="queue-task"
          class="btn btn-primary w-full"
          type="submit"
          :disabled="!valid"
        >
          {{ submitting || operator.busy ? "Submitting…" : "Queue task" }}
        </button>
      </fieldset>
    </form>
  </section>
</template>
