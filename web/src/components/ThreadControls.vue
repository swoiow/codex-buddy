<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useOperatorStore } from "../stores/operator";
import { threadLabel } from "../domain/jobs";
import StatusPill from "./StatusPill.vue";
import { useDraftStore } from "../stores/drafts";
const props = defineProps<{ threadId?: string }>();
const operator = useOperatorStore();
const drafts = useDraftStore();
const selected = ref("");
const threads = computed(() =>
  (operator.snapshot?.threads ?? []).filter(
    (thread) =>
      !operator.sessions.some((item) => item.thread_id === thread.thread_id && !item.available),
  ),
);
const target = computed(() =>
  threads.value.find((thread) => thread.thread_id === (props.threadId ?? selected.value)),
);
const blocked = computed(() => Object.entries(operator.snapshot?.blocked_threads ?? {}));
const text = computed({
  get: () =>
    target.value?.active_turn
      ? drafts.steering(target.value.thread_id, target.value.active_turn).text
      : "",
  set: (value: string) => {
    if (target.value?.active_turn)
      drafts.steering(target.value.thread_id, target.value.active_turn).text = value;
  },
});
watch(
  threads,
  (items) => {
    if (!props.threadId && !selected.value && items.length) {
      selected.value = items[0]?.thread_id ?? "";
    }
  },
  { immediate: true },
);
async function control(action: "steer" | "interrupt") {
  const thread = target.value;
  if (!thread?.active_turn || !thread.busy || !operator.canMutate) return;
  if (action === "interrupt" && !window.confirm("Interrupt the selected active turn?")) return;
  if (action === "steer" && !text.value.trim()) return;
  const sentEpoch = drafts.epoch;
  const sentText = text.value;
  const sentDraft = drafts.steering(thread.thread_id, thread.active_turn);
  const result = await operator.mutate(
    "turns/control",
    {
      thread_id: thread.thread_id,
      turn_id: thread.active_turn,
      action,
      ...(action === "steer" ? { text: text.value.trim() } : {}),
    },
    "Control acknowledged; runtime completion is separate.",
    "Thread control",
  );
  if (result && action === "steer" && drafts.epoch === sentEpoch && sentDraft.text === sentText)
    sentDraft.text = "";
}
</script>
<template>
  <section class="panel grid gap-3">
    <h2 class="title">Connected threads</h2>
    <div v-if="!threads.length" class="empty">
      No owned App Server thread is currently connected.
    </div>
    <template v-else
      ><label v-if="!threadId" class="field"
        >Owned thread<select v-model="selected">
          <option v-for="thread in threads" :key="thread.thread_id" :value="thread.thread_id">
            {{ threadLabel(thread.thread_id, operator.snapshot) }}
          </option>
        </select></label
      >
      <div v-if="target" class="flex items-center justify-between gap-2">
        <span class="help break-all">Active turn: {{ target.active_turn || "None" }}</span
        ><StatusPill
          :state="target.busy ? 'running' : 'ready'"
          :label="target.busy ? 'Busy' : 'Idle'"
        />
      </div>
      <template v-if="target?.active_turn && target.busy"
        ><label class="field"
          >Steering input<textarea
            data-testid="active-turn-steering"
            v-model="text"
            rows="3"
            maxlength="16000"
          ></textarea>
        </label>
        <div class="flex flex-wrap gap-2">
          <button
            class="btn"
            :disabled="!operator.canMutate || !text.trim()"
            @click="control('steer')"
          >
            Steer</button
          ><button
            class="btn btn-danger"
            :disabled="!operator.canMutate"
            @click="control('interrupt')"
          >
            Interrupt
          </button>
        </div></template
      >
    </template>
    <p class="help">Only observed active turns on owned connections can be controlled.</p>
    <div v-if="blocked.length" class="grid gap-2" data-testid="blocked-threads">
      <h3 class="section-title">Recovery blocked</h3>
      <article
        v-for="[threadId, reason] in blocked"
        :key="threadId"
        class="rounded-lg border border-line p-3 grid gap-2"
        :data-testid="'blocked-thread-' + threadId"
      >
        <div class="flex items-center justify-between gap-2">
          <span class="help break-all">{{
            threadLabel(threadId, operator.snapshot)
          }}</span><StatusPill state="blocked" label="Blocked" />
        </div>
        <p class="alert">{{ reason }}</p>
        <p class="help">
          Supervision is parked for this thread; the rest of the control plane keeps working. Buddy
          does not retry the binding or drop it automatically.
        </p>
      </article>
    </div>
  </section>
</template>
