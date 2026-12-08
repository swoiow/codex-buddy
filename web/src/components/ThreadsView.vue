<script setup lang="ts">
import { computed, ref, watch } from "vue";
import ModelPicker from "./ModelPicker.vue";
import type { ModelSelection } from "../types/operator";
import { useOperatorStore } from "../stores/operator";
import { formatTime, shortId } from "../domain/jobs";
import type { ManagedSession } from "../types/operator";
import StatusPill from "./StatusPill.vue";

const emit = defineEmits<{ use: [thread: string] }>();
const operator = useOperatorStore();
const selection = ref<ModelSelection>();
const selectionReady = ref(true);
const name = ref("");
const workspace = ref("");
const showRetired = ref(false);
const workspaces = computed(() => operator.capabilities?.workspaces ?? []);
const visible = computed(() =>
  operator.sessions.filter(
    (item) => showRetired.value || item.state !== "retired",
  ),
);
const valid = computed(
  () =>
    selectionReady.value &&
    operator.canMutate &&
    operator.capabilities?.features.reusable_threads &&
    name.value.trim().length > 0 &&
    name.value.trim().length <= 100 &&
    workspaces.value.some((w) => w.id === workspace.value),
);
watch(
  workspaces,
  (list) => {
    if (!list.some((item) => item.id === workspace.value))
      workspace.value = list[0]?.id ?? "";
  },
  { immediate: true },
);
function label(item: ManagedSession) {
  return (
    workspaces.value.find((w) => w.id === item.workspace_id)?.label ??
    item.workspace_id
  );
}
async function create() {
  if (!valid.value) return;
  const id = crypto.randomUUID();
  const result = await operator.mutate<ManagedSession>(
    "sessions",
    {
      id,
      name: name.value.trim(),
      workspace_id: workspace.value,
      ...(selection.value ? { selection: selection.value } : {}),
    },
    "Thread preparation queued. Select it after allocation succeeds.",
    "Thread " + id,
  );
  if (result) name.value = "";
}
async function lifecycle(
  item: ManagedSession,
  action: "pause" | "resume" | "retire",
) {
  const allowed = {
    pause: item.can_pause,
    resume: item.can_resume,
    retire: item.can_retire,
  };
  if (!operator.canMutate || !allowed[action]) return;
  if (
    action === "retire" &&
    !window.confirm(
      "Retire this Buddy-managed thread? Its Codex history will not be deleted, but Buddy will not reuse it.",
    )
  )
    return;
  await operator.mutate(
    "sessions/" + encodeURIComponent(item.id) + "/lifecycle",
    { action },
    action === "resume"
      ? "Thread management resumed. Connection is supervised separately."
      : action === "pause"
        ? "Thread management paused."
        : "Thread retired locally; runtime history retained.",
    "Thread " + item.id,
  );
}
</script>
<template>
  <div class="grid gap-5 xl:grid-cols-[minmax(270px,340px)_minmax(0,1fr)]">
    <section class="panel self-start grid gap-4">
      <div>
        <h3 class="title">Create reusable thread</h3>
        <p class="help mt-1">
          A named, independent read-only conversation for multiple sequential
          tasks in the same workspace.
        </p>
      </div>
      <p v-if="!operator.capabilities?.features.reusable_threads" class="alert">
        Configure an authorized workspace and local App Server to create
        threads.
      </p>
      <form class="grid gap-4" @submit.prevent="create">
        <label class="field"
          >Thread name<input
            data-testid="thread-name"
            v-model="name"
            aria-label="Thread name"
            required
            maxlength="100"
            placeholder="e.g. Architecture review"
            :disabled="!operator.canMutate"
        /></label>
        <label class="field"
          >Workspace<select
            data-testid="thread-workspace-select"
            v-model="workspace"
            aria-label="Workspace"
            required
            :disabled="!operator.canMutate"
          >
            <option value="">Select workspace</option>
            <option v-for="item in workspaces" :key="item.id" :value="item.id">
              {{ item.label }}
            </option>
          </select></label
        >
        <ModelPicker
          v-if="operator.capabilities?.features.model_selection"
          v-model="selection"
          v-model:ready="selectionReady"
        />
        <button
          data-testid="create-thread"
          class="btn btn-primary"
          :disabled="!valid"
          type="submit"
        >
          {{ operator.busy ? "Submitting…" : "Create thread" }}
        </button>
      </form>
      <p class="help">
        Model selection is immutable for this thread; no permission escalation.
        The backend creates the Codex thread and retains its identity across
        Buddy restarts.
      </p>
    </section>
    <section class="panel grid gap-4">
      <div class="flex items-center justify-between flex-wrap gap-2">
        <div>
          <h3 class="title">Managed threads</h3>
          <p class="help">
            Lifecycle and connection are separate. Pausing does not interrupt a
            running Codex turn.
          </p>
        </div>
        <button
          class="btn"
          :disabled="operator.busy"
          data-testid="threads-refresh"
          @click="operator.refresh()"
        >
          Refresh
        </button>
      </div>
      <label class="flex gap-2 items-center text-sm"
        ><input
          data-testid="show-retired"
          v-model="showRetired"
          type="checkbox"
        />Show retired threads</label
      >
      <div v-if="!visible.length" class="empty">
        No reusable threads. Create one to keep conversation context between
        tasks.
      </div>
      <article
        v-for="item in visible"
        :key="item.id"
        :data-testid="'managed-thread-' + item.id"
        class="rounded-lg border border-line p-4 grid gap-3"
      >
        <div class="flex flex-wrap gap-2 items-start justify-between">
          <div class="min-w-0">
            <h4 class="font-semibold break-words">{{ item.name }}</h4>
            <p class="help">
              {{ label(item) }} · {{ formatTime(item.created) }}
            </p>
          </div>
          <div class="flex gap-1 flex-wrap">
            <StatusPill :state="item.state" /><StatusPill
              :state="item.connected ? 'connected' : 'idle'"
              :label="
                item.connected
                  ? item.busy
                    ? 'Connected · busy'
                    : 'Connected · idle'
                  : 'Disconnected'
              "
            />
          </div>
        </div>
        <p v-if="item.selection?.model" class="help">
          {{ item.selection.provider || "Runtime default" }} ·
          {{ item.selection.model }}
        </p>
        <p class="help mono" v-if="item.thread_id">
          Thread {{ shortId(item.thread_id) }}
        </p>
        <p
          v-if="item.recovery_error"
          data-testid="session-recovery-blocked"
          class="alert"
        >
          Native history unavailable. No new tasks can use this binding.
        </p>
        <p
          v-if="!item.configuration_available && item.state !== 'retired'"
          class="alert"
        >
          Workspace or App Server binding no longer matches. New work is
          blocked.
        </p>
        <p v-if="item.state === 'uncertain'" class="alert">
          Creation outcome is uncertain. No automatic retry or reassignment.
          Inspect the runtime before reconciliation.
        </p>
        <p v-if="item.state === 'ready' && !item.can_pause" class="help">
          Active or unreviewed work prevents pausing and retirement.
        </p>
        <div class="flex flex-wrap gap-2">
          <button
            v-if="item.state === 'ready'"
            class="btn btn-primary"
            :disabled="
              !operator.canMutate || !item.available || !item.thread_id
            "
            data-testid="use-thread"
            @click="item.thread_id && emit('use', item.thread_id)"
          >
            Use for task
          </button>
          <button
            v-if="item.state === 'ready'"
            class="btn"
            :disabled="!operator.canMutate || !item.can_pause"
            data-testid="pause-thread"
            @click="lifecycle(item, 'pause')"
          >
            Pause management
          </button>
          <button
            v-if="item.state === 'paused'"
            class="btn"
            :disabled="!operator.canMutate || !item.can_resume"
            data-testid="resume-thread"
            @click="lifecycle(item, 'resume')"
          >
            Resume management
          </button>
          <button
            v-if="['queued', 'ready', 'paused'].includes(item.state)"
            class="btn btn-danger"
            :disabled="!operator.canMutate || !item.can_retire"
            data-testid="retire-thread"
            @click="lifecycle(item, 'retire')"
          >
            Retire locally
          </button>
        </div>
      </article>
    </section>
  </div>
</template>
