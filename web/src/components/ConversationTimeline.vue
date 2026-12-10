<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { useConversationStore } from "../stores/conversations";
import { useOperatorStore } from "../stores/operator";
import { formatTime, jobRoleLabel } from "../domain/jobs";
import type { ManagedSession } from "../types/operator";
import StatusPill from "./StatusPill.vue";
import TaskDetail from "./TaskDetail.vue";

const props = defineProps<{ session: ManagedSession }>();
const emit = defineEmits<{ task: [id: string] }>();
const history = useConversationStore();
const operator = useOperatorStore();
const viewport = ref<HTMLElement>();
const review = ref("");
const unseen = ref(false);
const captured = computed(
  () => operator.status === "ready" && operator.snapshot?.capture_text && history.captureText,
);
function atBottom(): boolean {
  const element = viewport.value;
  return !element || element.scrollHeight - element.scrollTop - element.clientHeight < 80;
}
function saveScroll(): void {
  if (viewport.value) history.rememberScroll(props.session.id, viewport.value.scrollTop);
  if (atBottom()) unseen.value = false;
}
function bottom(): void {
  if (viewport.value) viewport.value.scrollTop = viewport.value.scrollHeight;
  unseen.value = false;
  saveScroll();
}
async function refresh(older = false): Promise<void> {
  const element = viewport.value;
  const id = props.session.id;
  const height = element?.scrollHeight ?? 0;
  const top = element?.scrollTop ?? 0;
  const follow = atBottom();
  const count = history.entries.length;
  await history.load(older);
  await nextTick();
  if (id !== props.session.id || !viewport.value) return;
  if (older) viewport.value.scrollTop = top + viewport.value.scrollHeight - height;
  else if (follow) bottom();
  else if (history.entries.length > count) unseen.value = true;
}
watch(
  () => props.session.id,
  async (id, previous) => {
    if (previous && viewport.value) history.rememberScroll(previous, viewport.value.scrollTop);
    history.select(id);
    review.value = "";
    unseen.value = false;
    await history.load();
    await nextTick();
    if (props.session.id !== id || !viewport.value) return;
    const saved = history.restoreScroll(id);
    if (saved !== undefined) viewport.value.scrollTop = saved;
    else bottom();
  },
  { immediate: true },
);
watch(
  () => operator.lastSync,
  () => void refresh(),
);
onBeforeUnmount(() => {
  saveScroll();
  history.stop();
});
</script>
<template>
  <section
    class="min-w-0 grid gap-3"
    aria-label="Conversation history"
    data-testid="conversation-history"
  >
    <div class="flex flex-wrap items-center justify-between gap-2">
      <p class="help">Buddy-managed work · chronological · all roles</p>
      <button
        class="btn"
        data-testid="history-refresh"
        :disabled="history.loading || operator.status !== 'ready'"
        @click="refresh()"
      >
        Refresh history
      </button>
    </div>
    <p v-if="history.error" class="error" role="alert" data-testid="history-error">
      {{ history.error }} Previously loaded messages remain available.
    </p>
    <p v-if="!captured" class="alert" data-testid="history-capture-disabled">
      Response text is unavailable while capture is disabled or the operator snapshot cannot be
      verified.
    </p>
    <div
      ref="viewport"
      data-testid="conversation-scroll"
      class="grid content-start gap-4 overflow-y-auto max-h-[58dvh] min-h-48 pr-1"
      @scroll="saveScroll"
    >
      <button
        v-if="history.cursor"
        data-testid="history-older"
        class="btn justify-self-center"
        :disabled="history.loading || operator.status !== 'ready'"
        @click="refresh(true)"
      >
        Load earlier messages
      </button>
      <p v-if="!history.entries.length" class="empty" data-testid="history-empty">
        {{ history.loading ? "Loading conversation…" : "No Buddy-managed messages yet." }}
      </p>
      <article
        v-for="entry in history.entries"
        :key="entry.job.id"
        :data-testid="'message-' + entry.job.id"
        class="rounded-xl border border-line p-4 grid gap-3 min-w-0"
      >
        <div class="flex flex-wrap justify-between gap-2">
          <span class="help"
            >{{ jobRoleLabel(entry.job) }} · {{ formatTime(entry.job.created) }}</span
          >
          <StatusPill :state="entry.job.state" />
        </div>
        <p
          class="whitespace-pre-wrap break-words [overflow-wrap:anywhere]"
          data-testid="message-instruction"
        >
          {{ entry.job.prompt }}
        </p>
        <div class="border-t border-line pt-3 min-w-0">
          <pre
            v-if="captured && entry.runtime?.text"
            class="whitespace-pre-wrap break-words [overflow-wrap:anywhere] font-sans text-sm"
            data-testid="message-response"
            >{{ entry.runtime.text }}</pre>
          <p v-else class="help" data-testid="message-response-unavailable">
            {{
              entry.job.state === "queued"
                ? "Queued in the durable ledger."
                : entry.job.state === "running"
                  ? "Turn is running. Refresh history for captured output."
                  : "No captured response is available for this turn."
            }}
          </p>
          <p v-if="captured && entry.runtime?.truncated" class="help mt-2">
            Captured output is truncated.
          </p>
        </div>
        <p
          v-if="
            entry.job.completion_policy === 'runtime_completed' && entry.job.state === 'accepted'
          "
          class="help"
        >
          Runtime completed. This does not establish independent business acceptance.
        </p>
        <p v-if="entry.job.state === 'verifying'" class="alert">
          Review this result before dependent work can continue.
        </p>
        <div class="flex flex-wrap gap-2">
          <button class="btn" data-testid="message-open-task" @click="emit('task', entry.job.id)">
            View task
          </button>
          <button
            v-if="['verifying', 'uncertain'].includes(entry.job.state)"
            class="btn"
            data-testid="message-review"
            :aria-expanded="review === entry.job.id"
            @click="review = review === entry.job.id ? '' : entry.job.id"
          >
            Review result
          </button>
        </div>
        <TaskDetail
          v-if="review === entry.job.id"
          :key="entry.job.id"
          :job="entry.job"
          initial-tab="Evidence"
          @updated="history.updateJob"
        />
      </article>
    </div>
    <button v-if="unseen" class="btn justify-self-center" data-testid="history-new" @click="bottom">
      Show new messages
    </button>
  </section>
</template>
