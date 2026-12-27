<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useOperatorStore } from "../stores/operator";
import { useObserverStore } from "../stores/observer";
import type { StopInteraction } from "../types/operator";

const emit = defineEmits<{ review: [id: string] }>();
const { t } = useI18n();
const operator = useOperatorStore();
const observer = useObserverStore();
const now = ref(Date.now());
const selected = ref("");
const prompt = ref("");
let timer: ReturnType<typeof setInterval> | undefined;
const active = computed(() =>
  operator.interactions.filter((item) => Date.parse(item.expires_at) > now.value),
);
const unresolved = computed(() =>
  operator.jobs.filter((job) => job.transport === "hook" && job.state === "uncertain"),
);
const target = computed(() => active.value.find((item) => item.id === selected.value));
const remaining = computed(() =>
  target.value
    ? Math.max(0, Math.ceil((Date.parse(target.value.expires_at) - now.value) / 1000))
    : 0,
);
const allowed = computed(() => operator.canMutate && !!target.value && remaining.value > 0);
const observed = computed(() =>
  observer.events.find((event) => event.id === target.value?.observation_id),
);
const contextState = ref<"unavailable" | "checking" | "verified" | "mismatch">("unavailable");
const response = ref("");
const canContinue = computed(
  () => allowed.value && !["checking", "mismatch"].includes(contextState.value),
);
watch(
  [target, observed, () => operator.snapshot?.capture_text, () => operator.status],
  async ([window, event, capture, status], _previous, onCleanup) => {
    let current = true;
    onCleanup(() => (current = false));
    response.value = "";
    contextState.value = "unavailable";
    if (!window || window.source !== "hook" || !event || capture !== true || status !== "ready")
      return;
    if (
      event.source !== "hook" ||
      event.kind !== "Stop" ||
      event.session_id !== window.session_id ||
      event.turn_id !== window.turn_id
    ) {
      contextState.value = "mismatch";
      return;
    }
    const text = event.last_assistant_message ?? "";
    contextState.value = "checking";
    try {
      const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
      const digest = Array.from(new Uint8Array(bytes), (byte) =>
        byte.toString(16).padStart(2, "0"),
      ).join("");
      if (!current) return;
      contextState.value = digest === window.context_digest ? "verified" : "mismatch";
      if (contextState.value === "verified") response.value = text;
    } catch {
      if (current) contextState.value = "mismatch";
    }
  },
  { immediate: true, flush: "sync" },
);
watch(
  active,
  (items) => {
    if (!items.some((item) => item.id === selected.value)) {
      selected.value = items[0]?.id ?? "";
      prompt.value = "";
    }
  },
  { immediate: true },
);
watch(selected, () => {
  prompt.value = "";
});
onMounted(() => {
  timer = setInterval(() => (now.value = Date.now()), 250);
});
onUnmounted(() => clearInterval(timer));

async function decide(item: StopInteraction, action: "continue" | "stop") {
  if (!allowed.value || target.value?.id !== item.id) return;
  if (action === "continue" && (!canContinue.value || prompt.value.trim().length > 16000)) return;
  const result = await operator.mutate(
    "stop/decide",
    { id: item.id, action, ...(action === "continue" ? { prompt: prompt.value.trim() } : {}) },
    t("tasks.stop.decisionRecorded"),
    t("tasks.stop.interactionLabel", { id: item.id }),
  );
  if (result) prompt.value = "";
}
</script>

<template>
  <section
    v-if="operator.capabilities?.features.interactive_stop"
    class="panel grid gap-3"
    data-testid="stop-interactions"
  >
    <h2 class="title">{{ $t("tasks.stop.title") }}</h2>
    <p class="help">{{ $t("tasks.stop.help") }}</p>
    <div v-if="unresolved.length" class="grid gap-2" data-testid="stop-reconciliation">
      <p class="help">{{ $t("tasks.stop.reconciliationHelp") }}</p>
      <button
        v-for="job in unresolved"
        :key="job.id"
        class="btn min-w-0"
        :data-testid="'stop-review-' + job.id"
        @click="emit('review', job.id)"
      >
        {{
          $t("tasks.stop.reviewJob", { session: job.session.slice(0, 12), id: job.id.slice(0, 8) })
        }}
      </button>
    </div>
    <p v-if="!active.length" class="empty" data-testid="stop-empty">{{ $t("tasks.stop.empty") }}</p>
    <template v-if="target">
      <label class="field">
        {{ $t("tasks.stop.sessionTurn") }}
        <select v-model="selected" data-testid="stop-target" :disabled="!operator.canMutate">
          <option v-for="item in active" :key="item.id" :value="item.id">
            {{ item.source }} · {{ item.session_id.slice(0, 12) }} /
            {{ item.turn_id.slice(0, 12) }}
          </option>
        </select>
      </label>
      <p class="font-semibold" data-testid="stop-remaining">
        {{ $t("tasks.stop.remaining", { seconds: remaining }) }}
      </p>
      <pre
        v-if="response"
        data-testid="stop-context"
        class="bg-canvas rounded-lg p-2 whitespace-pre-wrap break-words"
        >{{ response }}</pre>
      <p v-if="contextState === 'mismatch'" class="alert" data-testid="stop-context-mismatch">
        {{ $t("tasks.stop.contextMismatch") }}
      </p>
      <label class="field">
        {{ $t("tasks.stop.nextInstruction") }}
        <textarea
          v-model="prompt"
          data-testid="stop-prompt"
          rows="4"
          maxlength="16000"
          :disabled="!allowed"
        />
      </label>
      <div class="grid gap-2 sm:grid-cols-2">
        <button
          class="btn btn-primary"
          data-testid="stop-continue"
          :disabled="!canContinue"
          @click="decide(target, 'continue')"
        >
          {{ $t("tasks.stop.continue") }}
        </button>
        <button
          class="btn"
          data-testid="stop-allow"
          :disabled="!allowed"
          @click="decide(target, 'stop')"
        >
          {{ $t("tasks.stop.allowStop") }}
        </button>
      </div>
      <p class="help">{{ $t("tasks.stop.controlHelp") }}</p>
    </template>
  </section>
</template>
