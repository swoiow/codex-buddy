<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import ModelPicker from "./ModelPicker.vue";
import ConversationComposer from "./ConversationComposer.vue";
import ConversationTimeline from "./ConversationTimeline.vue";
import ThreadControls from "./ThreadControls.vue";
import { useOperatorStore } from "../stores/operator";
import { useDraftStore } from "../stores/drafts";
import { formatTime, shortId } from "../domain/jobs";
import type { ManagedSession, PrunePreview } from "../types/operator";
import StatusPill from "./StatusPill.vue";

const props = defineProps<{ selected: string }>();
const emit = defineEmits<{ use: [thread: string]; select: [id: string]; task: [id: string] }>();
const { t, te } = useI18n();
const operator = useOperatorStore();
const drafts = useDraftStore();
const draft = computed(() => drafts.threadCreate);
const selectionReady = ref(!draft.value.selection);
const showRetired = ref(false);
const creating = ref(false);
const pruneState = ref<PrunePreview | null>(null);
const pruning = ref(false);
const mobileList = ref(!props.selected);
const workspaces = computed(() => operator.capabilities?.workspaces ?? []);
const visible = computed(() =>
  operator.sessions.filter((item) => showRetired.value || item.state !== "retired"),
);
const current = computed(() => operator.sessions.find((item) => item.id === props.selected));
const problems = computed(() => [
  ...(!draft.value.name.trim() ? [t("conversations.threads.nameRequired")] : []),
  ...(draft.value.name.trim().length > 100 ? [t("conversations.threads.nameTooLong")] : []),
  ...(!workspaces.value.some((item) => item.id === draft.value.workspace)
    ? [t("conversations.threads.workspaceRequired")]
    : []),
  ...(!selectionReady.value ? [t("conversations.threads.modelSelectionIncomplete")] : []),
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
    ? t("conversations.threads.recoveryHistoryUnavailable")
    : code === "runtime_unverified"
      ? t("conversations.threads.recoveryRuntimeUnverified")
      : code === "runtime_changed"
        ? t("conversations.threads.recoveryRuntimeChanged")
        : t("conversations.threads.recoveryFallback");
}
function stateLabel(state: string): string {
  return te("status." + state) ? t("status." + state) : state;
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
    t("conversations.threads.createNotice"),
    t("conversations.threads.conversationReference", { id }),
  );
  if (result && drafts.epoch === sentEpoch) {
    if (draft.value.name === sentName) draft.value.name = "";
    open(result.id);
  }
}
async function previewPrune(item: ManagedSession): Promise<void> {
  if (!operator.canMutate || !item.can_prune || pruning.value) return;
  pruning.value = true;
  try {
    pruneState.value = await operator.prunePreview(item.id);
  } catch {
    pruneState.value = null;
  } finally {
    pruning.value = false;
  }
}
async function confirmPrune(item: ManagedSession): Promise<void> {
  const preview = pruneState.value;
  if (!preview || preview.session_id !== item.id || pruning.value) return;
  pruning.value = true;
  try {
    const result = await operator.mutate<PrunePreview>(
      "sessions/" + encodeURIComponent(item.id) + "/prune",
      { source_thread_id: preview.source_thread_id },
      t("conversations.threads.prunedNotice"),
      t("conversations.threads.threadReference", { id: item.id }),
    );
    if (result) pruneState.value = null;
  } finally {
    pruning.value = false;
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
  if (action === "retire" && !window.confirm(t("conversations.threads.retireConfirm"))) return;
  await operator.mutate(
    "sessions/" + encodeURIComponent(item.id) + "/lifecycle",
    { action },
    action === "resume"
      ? t("conversations.threads.resumedNotice")
      : action === "pause"
        ? t("conversations.threads.pausedNotice")
        : t("conversations.threads.retiredNotice"),
    t("conversations.threads.threadReference", { id: item.id }),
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
          {{ $t("conversations.threads.newConversation") }}
        </button>
        <button
          class="btn"
          data-testid="threads-refresh"
          :disabled="operator.busy"
          @click="operator.refresh()"
        >
          {{ $t("common.refresh") }}
        </button>
      </div>
      <section v-if="creating || !operator.sessions.length" class="panel grid gap-3">
        <h3 class="title">{{ $t("conversations.threads.createConversation") }}</h3>
        <p v-if="!operator.capabilities?.features.reusable_threads" class="alert">
          {{ $t("conversations.threads.configureFirst") }}
        </p>
        <form class="grid gap-3" @submit.prevent="create">
          <label class="field"
            >{{ $t("conversations.threads.name")
            }}<input
              data-testid="thread-name"
              v-model="draft.name"
              required
              maxlength="100"
              autocomplete="off"
          /></label>
          <label class="field"
            >{{ $t("conversations.threads.workspace")
            }}<select data-testid="thread-workspace-select" v-model="draft.workspace">
              <option value="">{{ $t("conversations.threads.selectWorkspace") }}</option>
              <option
                v-if="draft.workspace && !workspaces.some((w) => w.id === draft.workspace)"
                :value="draft.workspace"
                disabled
              >
                {{
                  $t("conversations.threads.unavailableWorkspace", { workspace: draft.workspace })
                }}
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
            {{ $t("conversations.threads.createConversation") }}
          </button>
        </form>
        <p class="help">{{ $t("conversations.threads.createHelp") }}</p>
      </section>
      <label class="flex gap-2 items-center text-sm"
        ><input data-testid="show-retired" v-model="showRetired" type="checkbox" />{{
          $t("conversations.threads.showRetired")
        }}</label
      >
      <div v-if="!visible.length" class="empty">
        {{ $t("conversations.threads.emptyCreate") }}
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
            {{ $t("conversations.threads.useForTask") }}
          </button>
          <button
            v-if="item.state === 'ready'"
            class="btn text-xs"
            data-testid="pause-thread"
            :disabled="!operator.canMutate || !item.can_pause"
            @click="lifecycle(item, 'pause')"
          >
            {{ $t("conversations.threads.pauseManagement") }}
          </button>
          <button
            v-if="item.state === 'paused'"
            class="btn text-xs"
            data-testid="resume-thread"
            :disabled="!operator.canMutate || !item.can_resume"
            @click="lifecycle(item, 'resume')"
          >
            {{ $t("conversations.threads.resumeManagement") }}
          </button>
          <button
            v-if="['queued', 'ready', 'paused'].includes(item.state)"
            class="btn btn-danger text-xs"
            data-testid="retire-thread"
            :disabled="!operator.canMutate || !item.can_retire"
            @click="lifecycle(item, 'retire')"
          >
            {{ $t("conversations.threads.retireLocally") }}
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
          {{ $t("conversations.threads.allConversations") }}
        </button>
        <div class="flex flex-wrap justify-between items-center gap-2">
          <h3 class="title break-words">{{ current.name }}</h3>
          <StatusPill
            :state="current.connected ? 'connected' : current.state"
            :label="
              current.busy ? $t('conversations.threads.connectedBusy') : stateLabel(current.state)
            "
          />
        </div>
        <p class="help">
          {{ label(current)
          }}<span v-if="current.thread_id"> · {{ shortId(current.thread_id) }}</span>
        </p>
        <p v-if="current.selection?.model" class="help">
          {{ current.selection.provider || $t("conversations.threads.runtimeDefault") }} ·
          {{ current.selection.model }}
        </p>
        <p v-if="current.recovery_error" class="alert" data-testid="conversation-recovery-blocked">
          {{ recoveryText(current.recovery_error) }}
        </p>
        <p v-if="!current.configuration_available" class="alert">
          {{ $t("conversations.threads.bindingUnavailable") }}
        </p>
        <p v-if="current.state === 'uncertain'" class="alert">
          {{ $t("conversations.threads.creationUncertain") }}
        </p>
        <div v-if="current.can_prune" class="flex flex-wrap gap-2">
          <button
            class="btn text-xs"
            data-testid="prune-history"
            :disabled="!operator.canMutate || pruning"
            @click="previewPrune(current)"
          >
            {{ $t("conversations.threads.pruneHistory") }}
          </button>
        </div>
        <section
          v-if="pruneState && pruneState.session_id === current.id"
          class="panel grid gap-2"
          data-testid="prune-preview"
        >
          <h4 class="font-semibold">{{ $t("conversations.threads.pruneTitle") }}</h4>
          <p class="help">
            {{ $t("conversations.threads.pruneHelp", { keep: pruneState.keep_turns }) }}
          </p>
          <p class="help" data-testid="prune-stats">
            {{
              $t("conversations.threads.pruneStats", {
                pruned: pruneState.turns_pruned,
                total: pruneState.turns_total,
                tools: pruneState.tool_pairs_removed,
                reasoning: pruneState.reasoning_removed,
                commentary: pruneState.commentary_removed,
              })
            }}
          </p>
          <p class="help" data-testid="prune-estimate">
            {{
              $t("conversations.threads.pruneEstimate", {
                before: pruneState.estimated_tokens_before,
                after: pruneState.estimated_tokens_after,
                method: pruneState.estimate_method,
              })
            }}
          </p>
          <div class="flex flex-wrap gap-2">
            <button
              class="btn btn-primary text-xs"
              data-testid="prune-confirm"
              :disabled="!operator.canMutate || pruning"
              @click="confirmPrune(current)"
            >
              {{ $t("conversations.threads.pruneConfirm") }}
            </button>
            <button
              class="btn text-xs"
              data-testid="prune-cancel"
              :disabled="pruning"
              @click="pruneState = null"
            >
              {{ $t("conversations.threads.pruneCancel") }}
            </button>
          </div>
        </section>
        <p v-if="!current.thread_id" class="help" data-testid="conversation-preparing">
          {{ $t("conversations.threads.preparing") }}
        </p>
      </header>
      <ConversationTimeline :key="current.id" :session="current" @task="emit('task', $event)" />
      <details v-if="current.thread_id && current.busy" data-testid="conversation-controls">
        <summary class="cursor-pointer text-sm font-medium">
          {{ $t("conversations.threads.controlActiveTurn") }}
        </summary>
        <ThreadControls :thread-id="current.thread_id" class="mt-3" />
      </details>
      <ConversationComposer
        :key="current.thread_id ?? current.id"
        :session="current"
        @queued="operator.refresh()"
      />
    </section>
    <div v-else class="panel empty" data-testid="conversation-select">
      {{ $t("conversations.threads.selectOrCreate") }}
    </div>
  </div>
</template>
