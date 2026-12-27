<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useOperatorStore } from "../stores/operator";
import { useDraftStore } from "../stores/drafts";
import { operatorBlockReason, requiredTextError, textLength } from "../domain/validation";
import ModelPicker from "./ModelPicker.vue";
import type { Job, ManagedSession, ModelSelection, NewJob } from "../types/operator";

const props = defineProps<{ session: ManagedSession }>();
const emit = defineEmits<{ queued: [job: Job] }>();
const { t } = useI18n();
const operator = useOperatorStore();
const drafts = useDraftStore();
const inputId = useId();
const input = ref<HTMLTextAreaElement | null>(null);
const submitting = ref(false);
const composing = ref(false);
const threadId = computed(() => props.session.thread_id ?? "");
const text = computed({
  get: () => (threadId.value ? drafts.conversation(threadId.value).text : ""),
  set: (value: string) => {
    if (threadId.value) drafts.setConversationText(threadId.value, value);
  },
});
const policy = computed({
  get: () =>
    threadId.value
      ? drafts.conversation(threadId.value).completionPolicy
      : ("runtime_completed" as const),
  set: (value: Job["completion_policy"]) => {
    if (threadId.value) drafts.setConversationPolicy(threadId.value, value);
  },
});
const selectionReady = ref(true);
const selection = computed<ModelSelection | undefined>({
  get: () => (threadId.value ? drafts.conversation(threadId.value).selection : undefined),
  set: (value) => {
    if (threadId.value) drafts.setConversationSelection(threadId.value, value);
  },
});
const pickerVisible = computed(
  () => operator.capabilities?.features.model_selection === true || Boolean(selection.value),
);
// Seed once from the session default; polls afterwards never clobber
// an operator choice (draft store owns the once-only guard).
watch(
  [threadId, () => props.session.selection],
  () => {
    if (!threadId.value) return;
    const inherited = props.session.selection;
    drafts.initializeConversationSelection(
      threadId.value,
      inherited?.model
        ? {
            model: inherited.model,
            provider: inherited.provider ?? null,
            effort: inherited.effort ?? null,
          }
        : undefined,
    );
  },
  { immediate: true },
);
const sessionAvailable = computed(() =>
  operator.sessions.some(
    (session) =>
      session.id === props.session.id &&
      session.thread_id === threadId.value &&
      session.available &&
      session.configuration_available,
  ),
);
const runtimeBusy = computed(() =>
  operator.snapshot?.threads.some((thread) => thread.thread_id === threadId.value && thread.busy),
);
const messageError = computed(() =>
  requiredTextError(text.value, t("conversations.composer.messageLabel"), 16000),
);
const blocked = computed(
  () =>
    operatorBlockReason(operator) ||
    (!threadId.value || !sessionAvailable.value ? t("conversations.composer.unavailable") : "") ||
    (submitting.value ? t("conversations.composer.submittingDraft") : "") ||
    (pickerVisible.value && !selectionReady.value
      ? t("conversations.model.modelUnavailableError")
      : "") ||
    messageError.value,
);
function resizeInput(): void {
  if (!input.value) return;
  input.value.style.height = "auto";
  input.value.style.height = Math.min(240, Math.max(72, input.value.scrollHeight)) + "px";
}
watch([text, threadId], () => void nextTick(resizeInput), { immediate: true });
function keydown(event: KeyboardEvent): void {
  if (
    event.key !== "Enter" ||
    event.shiftKey ||
    event.isComposing ||
    composing.value ||
    event.keyCode === 229
  )
    return;
  event.preventDefault();
  void submit();
}
async function submit(): Promise<void> {
  if (blocked.value || submitting.value || composing.value) return;
  const thread = threadId.value;
  const draft = drafts.conversation(thread);
  const revision = draft.revision;
  const epoch = drafts.epoch;
  const body: NewJob = {
    id: crypto.randomUUID(),
    session: thread,
    transport: "app-server",
    role: "operator",
    prompt: text.value.trim(),
    completion_policy: policy.value,
    // Picker hidden (selection feature off): omit and inherit the
    // session default server-side. Visible: the draft is the exact
    // per-turn choice, {} meaning native defaults for this turn.
    ...(pickerVisible.value ? { selection: selection.value ?? {} } : {}),
  };
  submitting.value = true;
  try {
    const result = await operator.mutate<Job>(
      "jobs",
      body,
      t("conversations.composer.queuedNotice"),
      t("conversations.composer.messageReference", { id: body.id }),
    );
    if (result && drafts.epoch === epoch) {
      drafts.completeConversation(thread, revision, epoch);
      emit("queued", result);
    }
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <form class="panel grid gap-3" data-testid="conversation-composer" @submit.prevent="submit">
    <label class="field" :for="inputId">{{
      $t("conversations.composer.messageTo", { name: session.name })
    }}</label>
    <textarea
      :id="inputId"
      ref="input"
      v-model="text"
      data-testid="conversation-instruction"
      rows="3"
      maxlength="16000"
      :placeholder="$t('conversations.composer.continuePlaceholder')"
      :aria-invalid="Boolean(text.trim() && messageError)"
      :aria-describedby="inputId + '-help ' + inputId + '-status'"
      :disabled="!threadId"
      @keydown="keydown"
      @compositionstart="composing = true"
      @compositionend="composing = false"
    ></textarea>
    <div :id="inputId + '-help'" class="flex flex-wrap justify-between gap-2 help">
      <span>{{ $t("conversations.composer.enterHint") }}</span>
      <span data-testid="conversation-counter">{{
        $t("conversations.composer.counter", { count: textLength(text) })
      }}</span>
    </div>
    <ModelPicker
      v-if="pickerVisible"
      v-model="selection"
      v-model:ready="selectionReady"
      :help="$t('conversations.model.perTurnHelp')"
    />
    <div class="flex flex-wrap items-end justify-between gap-3">
      <label class="field min-w-0 flex-1">
        {{ $t("conversations.composer.completionPolicy") }}
        <select v-model="policy" data-testid="conversation-policy">
          <option value="runtime_completed">
            {{ $t("conversations.composer.policyRuntime") }}
          </option>
          <option value="manual">{{ $t("conversations.composer.policyManual") }}</option>
        </select>
      </label>
      <button
        class="btn btn-primary"
        type="submit"
        data-testid="conversation-send"
        :disabled="Boolean(blocked)"
      >
        {{
          submitting
            ? $t("conversations.composer.submitting")
            : runtimeBusy
              ? $t("conversations.composer.queueNext")
              : $t("conversations.composer.sendMessage")
        }}
      </button>
    </div>
    <p :id="inputId + '-status'" class="help" data-testid="conversation-blocked" role="status">
      {{
        blocked ||
        (runtimeBusy
          ? $t("conversations.composer.statusBusy")
          : policy === "manual"
            ? $t("conversations.composer.statusManual")
            : $t("conversations.composer.statusRuntime"))
      }}
    </p>
    <p
      v-if="!operator.snapshot?.capture_text"
      class="alert"
      data-testid="conversation-capture-warning"
    >
      {{ $t("conversations.composer.captureDisabled") }}
    </p>
  </form>
</template>
