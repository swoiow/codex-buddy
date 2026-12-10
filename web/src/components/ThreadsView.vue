<script setup lang="ts">
import { computed, ref, watch } from "vue";
import ModelPicker from "./ModelPicker.vue";
import ConversationComposer from "./ConversationComposer.vue";
import ConversationTimeline from "./ConversationTimeline.vue";
import ThreadControls from "./ThreadControls.vue";
import { useOperatorStore } from "../stores/operator";
import { useDraftStore } from "../stores/drafts";
import { formatTime, shortId } from "../domain/jobs";
import type { ManagedSession } from "../types/operator";
import StatusPill from "./StatusPill.vue";

const props = defineProps<{ selected: string }>();
const emit = defineEmits<{ use: [thread: string]; select: [id: string]; task: [id: string] }>();
const operator = useOperatorStore();
const drafts = useDraftStore();
const draft = computed(() => drafts.threadCreate);
const selectionReady = ref(!draft.value.selection);
const showRetired = ref(false);
const creating = ref(false);
const mobileList = ref(!props.selected);
const workspaces = computed(() => operator.capabilities?.workspaces ?? []);
const visible = computed(() =>
  operator.sessions.filter((item) => showRetired.value || item.state !== "retired"),
);
const current = computed(() => operator.sessions.find((item) => item.id === props.selected));
const problems = computed(() => [
  ...(!draft.value.name.trim() ? ["Enter a conversation name."] : []),
  ...(draft.value.name.trim().length > 100 ? ["Use at most 100 characters for the name."] : []),
  ...(!workspaces.value.some((item) => item.id === draft.value.workspace)
    ? ["Select an available workspace."]
    : []),
  ...(!selectionReady.value ? ["Complete the model selection."] : []),
]);
const valid = computed(
  () =>
    operator.canMutate &&
    operator.capabilities?.features.reusable_threads &&
    !problems.value.length,
);
watch(
  workspaces,
  (items) => {
    if (!draft.value.workspaceInitialized && items.length) {
      draft.value.workspace = items[0]!.id;
      draft.value.workspaceInitialized = true;
    }
  },
  { immediate: true },
);
function recoveryText(code: string): string {
  return code === "history_unavailable"
    ? "Native thread history is unavailable (no rollout found). Run a turn for this thread in Codex first; new messages are blocked on this binding until it recovers."
    : code === "runtime_unverified"
      ? "Original runtime is unverified. New messages are blocked on this binding."
      : code === "runtime_changed"
        ? "App Server endpoint changed. New messages are blocked on this binding."
        : "Native history unavailable. New messages are blocked on this binding.";
}
function open(id: string): void {
  emit("select", id);
  mobileList.value = false;
  creating.value = false;
}
function label(item: ManagedSession): string {
  return workspaces.value.find((w) => w.id === item.workspace_id)?.label ?? item.workspace_id;
}
async function create(): Promise<void> {
  if (!valid.value) return;
  const sentName = draft.value.name;
  const sentEpoch = drafts.epoch;
  const id = crypto.randomUUID();
  const result = await operator.mutate<ManagedSession>(
    "sessions",
    {
      id,
      name: sentName.trim(),
      workspace_id: draft.value.workspace,
      ...(draft.value.selection ? { selection: draft.value.selection } : {}),
    },
    "Conversation preparation queued.",
    "Conversation " + id,
  );
  if (result && drafts.epoch === sentEpoch) {
    if (draft.value.name === sentName) draft.value.name = "";
    open(result.id);
  }
}
async function lifecycle(
  item: ManagedSession,
  action: "pause" | "resume" | "retire",
): Promise<void> {
  if (
    !operator.canMutate ||
    !{ pause: item.can_pause, resume: item.can_resume, retire: item.can_retire }[action]
  )
    return;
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
  <div class="grid gap-4 xl:grid-cols-[minmax(250px,300px)_minmax(0,1fr)]">
    <aside
      class="min-w-0 grid content-start gap-3"
      :class="!mobileList && current ? 'hidden xl:grid' : ''"
    >
      <div class="flex flex-wrap justify-between gap-2">
        <button
          class="btn btn-primary"
          data-testid="new-conversation"
          :aria-expanded="creating"
          @click="creating = !creating"
        >
          New conversation
        </button>
        <button
          class="btn"
          data-testid="threads-refresh"
          :disabled="operator.busy"
          @click="operator.refresh()"
        >
          Refresh
        </button>
      </div>
      <section v-if="creating || !operator.sessions.length" class="panel grid gap-3">
        <h3 class="title">Create conversation</h3>
        <p v-if="!operator.capabilities?.features.reusable_threads" class="alert">
          Configure an authorized workspace and App Server first.
        </p>
        <form class="grid gap-3" @submit.prevent="create">
          <label class="field"
            >Name<input
              data-testid="thread-name"
              v-model="draft.name"
              required
              maxlength="100"
              autocomplete="off"
          /></label>
          <label class="field"
            >Workspace<select data-testid="thread-workspace-select" v-model="draft.workspace">
              <option value="">Select workspace</option>
              <option
                v-if="draft.workspace && !workspaces.some((w) => w.id === draft.workspace)"
                :value="draft.workspace"
                disabled
              >
                Unavailable · {{ draft.workspace }}
              </option>
              <option v-for="item in workspaces" :key="item.id" :value="item.id">
                {{ item.label }}
              </option>
            </select></label
          >
          <ModelPicker
            v-if="operator.capabilities?.features.model_selection || draft.selection"
            v-model="draft.selection"
            v-model:ready="selectionReady"
          />
          <ul
            v-if="problems.length"
            class="help list-disc pl-4"
            data-testid="conversation-create-validation"
          >
            <li v-for="problem in problems" :key="problem">{{ problem }}</li>
          </ul>
          <button
            data-testid="create-thread"
            class="btn btn-primary"
            :disabled="!valid"
            type="submit"
          >
            Create conversation
          </button>
        </form>
        <p class="help">
          Model and workspace bind this conversation. It becomes available after preparation
          succeeds.
        </p>
      </section>
      <label class="flex gap-2 items-center text-sm"
        ><input data-testid="show-retired" v-model="showRetired" type="checkbox" />Show retired
        conversations</label
      >
      <div v-if="!visible.length" class="empty">
        Create a conversation to keep context across messages.
      </div>
      <article
        v-for="item in visible"
        :key="item.id"
        :data-testid="'managed-thread-' + item.id"
        class="panel grid gap-3"
        :class="selected === item.id ? 'ring-2 ring-accent' : ''"
      >
        <button
          class="text-left min-w-0"
          data-testid="open-conversation"
          :aria-pressed="selected === item.id"
          @click="open(item.id)"
        >
          <h3 class="font-semibold break-words">{{ item.name }}</h3>
          <p class="help">{{ label(item) }} · {{ formatTime(item.created) }}</p>
          <StatusPill class="mt-2" :state="item.state" />
        </button>
        <p v-if="item.recovery_error" class="alert" data-testid="session-recovery-blocked">
          {{ recoveryText(item.recovery_error) }}
        </p>
        <div class="flex flex-wrap gap-2">
          <button
            v-if="item.state === 'ready'"
            class="btn text-xs"
            data-testid="use-thread"
            :disabled="!operator.canMutate || !item.available || !item.thread_id"
            @click="item.thread_id && emit('use', item.thread_id)"
          >
            Use for task
          </button>
          <button
            v-if="item.state === 'ready'"
            class="btn text-xs"
            data-testid="pause-thread"
            :disabled="!operator.canMutate || !item.can_pause"
            @click="lifecycle(item, 'pause')"
          >
            Pause management
          </button>
          <button
            v-if="item.state === 'paused'"
            class="btn text-xs"
            data-testid="resume-thread"
            :disabled="!operator.canMutate || !item.can_resume"
            @click="lifecycle(item, 'resume')"
          >
            Resume management
          </button>
          <button
            v-if="['queued', 'ready', 'paused'].includes(item.state)"
            class="btn btn-danger text-xs"
            data-testid="retire-thread"
            :disabled="!operator.canMutate || !item.can_retire"
            @click="lifecycle(item, 'retire')"
          >
            Retire locally
          </button>
        </div>
      </article>
    </aside>
    <section
      v-if="current"
      class="panel min-w-0 grid content-start gap-4"
      :class="mobileList ? 'hidden xl:grid' : ''"
      data-testid="conversation-workspace"
    >
      <header class="grid gap-2 border-b border-line pb-3">
        <button
          class="btn xl:hidden justify-self-start"
          data-testid="conversation-back"
          @click="mobileList = true"
        >
          All conversations
        </button>
        <div class="flex flex-wrap justify-between items-center gap-2">
          <h3 class="title break-words">{{ current.name }}</h3>
          <StatusPill
            :state="current.connected ? 'connected' : current.state"
            :label="current.busy ? 'Connected · busy' : current.state"
          />
        </div>
        <p class="help">
          {{ label(current)
          }}<span v-if="current.thread_id"> · {{ shortId(current.thread_id) }}</span>
        </p>
        <p v-if="current.selection?.model" class="help">
          {{ current.selection.provider || "Runtime default" }} · {{ current.selection.model }}
        </p>
        <p v-if="current.recovery_error" class="alert" data-testid="conversation-recovery-blocked">
          {{ recoveryText(current.recovery_error) }}
        </p>
        <p v-if="!current.configuration_available" class="alert">
          Workspace or App Server binding is unavailable. Select a different conversation
          explicitly.
        </p>
        <p v-if="current.state === 'uncertain'" class="alert">
          Creation outcome is uncertain. Inspect the runtime before reconciliation.
        </p>
        <p v-if="!current.thread_id" class="help" data-testid="conversation-preparing">
          Preparing the conversation. Sending becomes available once the thread is allocated.
        </p>
      </header>
      <ConversationTimeline :key="current.id" :session="current" @task="emit('task', $event)" />
      <details v-if="current.thread_id && current.busy" data-testid="conversation-controls">
        <summary class="cursor-pointer text-sm font-medium">Control the active turn</summary>
        <ThreadControls :thread-id="current.thread_id" class="mt-3" />
      </details>
      <ConversationComposer
        :key="current.thread_id ?? current.id"
        :session="current"
        @queued="operator.refresh()"
      />
    </section>
    <div v-else class="panel empty" data-testid="conversation-select">
      Select a conversation or create one to begin.
    </div>
  </div>
</template>
