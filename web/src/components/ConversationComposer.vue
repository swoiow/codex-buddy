<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from "vue";
import { useOperatorStore } from "../stores/operator";
import { useDraftStore } from "../stores/drafts";
import { operatorBlockReason, requiredTextError, textLength } from "../domain/validation";
import type { Job, ManagedSession, NewJob } from "../types/operator";

const props = defineProps<{ session: ManagedSession }>();
const emit = defineEmits<{ queued: [job: Job] }>();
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
const messageError = computed(() => requiredTextError(text.value, "Message", 16000));
const blocked = computed(
  () =>
    operatorBlockReason(operator) ||
    (!threadId.value || !sessionAvailable.value
      ? "This conversation is unavailable. Resume or restore it before sending; the draft stays with this conversation."
      : "") ||
    (submitting.value ? "Submitting this message. You can keep editing the next draft." : "") ||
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
  };
  submitting.value = true;
  try {
    const result = await operator.mutate<Job>(
      "jobs",
      body,
      "Message queued. Execution is tracked by the ledger.",
      "Message " + body.id,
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
    <label class="field" :for="inputId">Message to {{ session.name }}</label>
    <textarea
      :id="inputId"
      ref="input"
      v-model="text"
      data-testid="conversation-instruction"
      rows="3"
      maxlength="16000"
      placeholder="Continue this conversation…"
      :aria-invalid="Boolean(text.trim() && messageError)"
      :aria-describedby="inputId + '-help ' + inputId + '-status'"
      :disabled="!threadId"
      @keydown="keydown"
      @compositionstart="composing = true"
      @compositionend="composing = false"
    ></textarea>
    <div :id="inputId + '-help'" class="flex flex-wrap justify-between gap-2 help">
      <span>Enter to send · Shift+Enter for a new line</span>
      <span data-testid="conversation-counter">{{ textLength(text) }} / 16000</span>
    </div>
    <div class="flex flex-wrap items-end justify-between gap-3">
      <label class="field min-w-0 flex-1">
        Completion policy
        <select v-model="policy" data-testid="conversation-policy">
          <option value="runtime_completed">
            Continuous chat · continue after runtime completion
          </option>
          <option value="manual">Independent review · wait for operator acceptance</option>
        </select>
      </label>
      <button
        class="btn btn-primary"
        type="submit"
        data-testid="conversation-send"
        :disabled="Boolean(blocked)"
      >
        {{ submitting ? "Submitting…" : runtimeBusy ? "Queue next message" : "Send message" }}
      </button>
    </div>
    <p :id="inputId + '-status'" class="help" data-testid="conversation-blocked" role="status">
      {{
        blocked ||
        (runtimeBusy
          ? "The next message waits for this conversation's current work to finish."
          : policy === "manual"
            ? "Each response requires your independent review before the next message can run."
            : "Runtime completion lets the next message run; it is not independent artifact verification.")
      }}
    </p>
    <p
      v-if="!operator.snapshot?.capture_text"
      class="alert"
      data-testid="conversation-capture-warning"
    >
      Text capture is disabled. You can queue work, but assistant replies cannot be displayed here.
      Enable capture in the backend configuration to read future replies.
    </p>
  </form>
</template>
