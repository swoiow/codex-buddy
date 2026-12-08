<script setup lang="ts">
import { computed, ref, watch } from "vue";
import ModelPicker from "./ModelPicker.vue";
import type { ModelSelection } from "../types/operator";
import { useOperatorStore } from "../stores/operator";
import { useObserverStore } from "../stores/observer";
import { roleLabel, shortId, threadLabel, titleOf } from "../domain/jobs";
import {
  roles,
  type Job,
  type NewJob,
  type Role,
  type TeamWorkflow,
} from "../types/operator";

const props = defineProps<{ preferredThread?: string }>();
const emit = defineEmits<{ queued: [id: string] }>();
const operator = useOperatorStore();
const selection = ref<ModelSelection>();
const selectionReady = ref(true);
const observer = useObserverStore();
const transport = ref<Job["transport"] | "workspace">("app-server");
const workspace = ref("");
const workspaces = computed(() => operator.capabilities?.workspaces ?? []);
watch(
  workspaces,
  (list) => {
    if (!list.some((item) => item.id === workspace.value))
      workspace.value = list[0]?.id ?? "";
  },
  { immediate: true },
);
const role = ref<Role>("operator");
const target = ref("");
const hookTurn = ref("");
const prompt = ref("");
const due = ref("");
const predecessors = ref<string[]>([]);
const runtimeOnly = ref(false);
const formError = ref("");
const submitting = ref(false);
const threadTargets = computed(() => {
  const bound = operator.snapshot?.role_threads[role.value];
  const configured = bound
    ? [bound]
    : (operator.snapshot?.configured_threads ?? []);
  const reusable = operator.sessions
    .filter((session) => session.available && session.thread_id)
    .map((session) => session.thread_id!);
  return [...new Set([...configured, ...reusable])];
});
const hookEnabled = computed(
  () => operator.capabilities?.features.hook_continuation === true,
);
const hookTargets = computed(() =>
  hookEnabled.value && observer.status === "connected"
    ? observer.hookTargets.filter(
        (event) =>
          !operator.snapshot?.configured_threads.includes(event.session_id) &&
          !operator.workflows.some((workflow) =>
            workflow.threads.some(
              (thread) => thread.thread_id === event.session_id,
            ),
          ) &&
          !operator.sessions.some(
            (session) => session.thread_id === event.session_id,
          ),
      )
    : [],
);
const chosenHook = computed(() =>
  hookTargets.value.find(
    (event) =>
      event.session_id === target.value && event.turn_id === hookTurn.value,
  ),
);
const chosenThread = computed(() =>
  operator.snapshot?.threads.find(
    (thread) => thread.thread_id === target.value,
  ),
);
const candidates = computed(() =>
  operator.jobs.filter(
    (job) =>
      job.session === target.value &&
      job.state === "accepted" &&
      job.kind !== "planner",
  ),
);
watch(
  [threadTargets, transport],
  () => {
    if (
      transport.value === "app-server" &&
      !threadTargets.value.length &&
      operator.dynamicEnabled
    ) {
      transport.value = "workspace";
      return;
    }
    if (
      transport.value === "app-server" &&
      !threadTargets.value.includes(target.value)
    ) {
      target.value = threadTargets.value.includes(
        operator.snapshot?.default_thread ?? "",
      )
        ? operator.snapshot!.default_thread!
        : (threadTargets.value[0] ?? "");
    }
  },
  { immediate: true },
);
watch(
  () => props.preferredThread,
  (thread) => {
    if (thread && threadTargets.value.includes(thread)) {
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
        (workspaces.value.find((item) => item.id === session.workspace_id)
          ?.label || session.workspace_id)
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
    hookTurn.value = "";
  },
  { flush: "sync" },
);
watch(hookTargets, (events) => {
  if (
    transport.value === "hook" &&
    !events.some(
      (event) =>
        event.session_id === target.value && event.turn_id === hookTurn.value,
    )
  ) {
    hookTurn.value = "";
  }
});
function chooseHook(event: Event) {
  const value = (event.target as HTMLSelectElement).value;
  const chosen = hookTargets.value.find((item) => String(item.seq) === value);
  target.value = chosen?.session_id ?? "";
  // Set after target watcher; the watcher only clears dependencies for explicit target changes.
  hookTurn.value = chosen?.turn_id ?? "";
}
const valid = computed(
  () =>
    !submitting.value &&
    operator.canMutate &&
    prompt.value.trim().length > 0 &&
    prompt.value.trim().length <= 16000 &&
    (transport.value === "workspace"
      ? selectionReady.value &&
        operator.dynamicEnabled &&
        workspaces.value.some((item) => item.id === workspace.value)
      : transport.value === "app-server"
        ? threadTargets.value.includes(target.value)
        : Boolean(chosenHook.value)),
);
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
      prompt.value = "";
      due.value = "";
      predecessors.value = [];
      runtimeOnly.value = false;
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
    ...(predecessors.value.length
      ? {
          depends_on: predecessors.value.filter((id) =>
            candidates.value.some((job) => job.id === id),
          ),
        }
      : {}),
    ...(transport.value === "hook"
      ? { after_turn: chosenHook.value!.turn_id }
      : {}),
    ...(transport.value === "app-server" &&
    role.value === "operator" &&
    runtimeOnly.value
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
    prompt.value = "";
    due.value = "";
    predecessors.value = [];
    runtimeOnly.value = false;
    emit("queued", result.id);
  }
}
</script>
<template>
  <section data-testid="task-composer" class="panel">
    <div class="mb-4">
      <h2 class="title">New task</h2>
      <p class="help mt-1">
        Describe the work. Choose an owned execution target; Buddy queues it
        with a durable identity.
      </p>
    </div>
    <form class="grid gap-4" @submit.prevent="submit">
      <fieldset
        :disabled="!operator.canMutate || submitting"
        class="grid gap-4 min-w-0"
      >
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
            >Execution target<select
              data-testid="execution-target"
              v-model="target"
              required
            >
              <option value="">Select configured thread</option>
              <option v-for="id in threadTargets" :key="id" :value="id">
                {{ displayThread(id) }}
              </option>
            </select></label
          >
          <p v-if="!threadTargets.length" class="alert">
            No available thread for this role. Create or resume a reusable
            thread.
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
                v-for="item in workspaces"
                :key="item.id"
                :value="item.id"
              >
                {{ item.label }}
              </option>
            </select></label
          >
          <ModelPicker
            v-if="operator.capabilities?.features.model_selection"
            v-model="selection"
            v-model:ready="selectionReady"
          />
          <p class="help">
            Buddy provisions a new read-only thread using the selected
            server-authorized root. The task uses the existing workflow ledger
            and requires independent review. This task thread is isolated to its
            workflow. Create a reusable thread from Threads to keep the
            conversation.
          </p>
        </template>
        <template v-else>
          <label class="field"
            >Observed CLI turn<select
              data-testid="hook-target"
              :value="chosenHook ? String(chosenHook.seq) : ''"
              @change="chooseHook"
              required
            >
              <option value="">Select an observed active turn</option>
              <option
                v-for="event in hookTargets"
                :key="event.seq"
                :value="String(event.seq)"
              >
                {{ shortId(event.session_id) }} · {{ event.kind }} ·
                {{ shortId(event.turn_id || "") }}
              </option>
            </select></label
          >
          <p class="help">
            Requires an authenticated observer and an opted-in Stop hook. Only a
            matching future Stop can claim the task. An idle CLI cannot be
            awakened.
          </p>
        </template>
        <label class="field"
          >Task instruction<textarea
            data-testid="task-instruction"
            v-model="prompt"
            rows="6"
            maxlength="16000"
            required
            placeholder="Describe the objective and acceptance criteria…"
          ></textarea
          ><span class="help text-right"
            >{{ prompt.length }} / 16000</span
          ></label
        >
        <details class="rounded-lg border border-line p-3">
          <summary
            data-testid="task-scheduling"
            class="cursor-pointer font-medium"
          >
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
            <div v-if="transport !== 'workspace' && candidates.length">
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
                /><span class="min-w-0 break-words">{{
                  titleOf(job)
                }}</span></label
              >
            </div>
            <label
              v-if="role === 'operator' && transport === 'app-server'"
              class="flex items-start gap-2 text-sm"
              ><input
                data-testid="runtime-only"
                v-model="runtimeOnly"
                type="checkbox"
              /><span
                >Allow runtime-only completion<span class="help block"
                  >No independent artifact or business acceptance; disabled by
                  default.</span
                ></span
              ></label
            >
          </div>
        </details>
        <p v-if="formError" role="alert" class="error">{{ formError }}</p>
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
