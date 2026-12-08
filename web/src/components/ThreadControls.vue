<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useOperatorStore } from "../stores/operator";
import { threadLabel } from "../domain/jobs";
import StatusPill from "./StatusPill.vue";
const operator = useOperatorStore();
const selected = ref("");
const text = ref("");
const threads = computed(() =>
  (operator.snapshot?.threads ?? []).filter(
    (thread) =>
      !operator.sessions.some(
        (item) => item.thread_id === thread.thread_id && !item.available,
      ),
  ),
);
const target = computed(() =>
  threads.value.find((thread) => thread.thread_id === selected.value),
);
watch(
  threads,
  (items) => {
    if (!items.some((thread) => thread.thread_id === selected.value)) {
      selected.value = items[0]?.thread_id ?? "";
      text.value = "";
    }
  },
  { immediate: true },
);
watch([selected, () => target.value?.active_turn], () => (text.value = ""));
async function control(action: "steer" | "interrupt") {
  const thread = target.value;
  if (!thread?.active_turn || !thread.busy || !operator.canMutate) return;
  if (
    action === "interrupt" &&
    !window.confirm("Interrupt the selected active turn?")
  )
    return;
  if (action === "steer" && !text.value.trim()) return;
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
  if (result && action === "steer") text.value = "";
}
</script>
<template>
  <section class="panel grid gap-3">
    <h2 class="title">Connected threads</h2>
    <div v-if="!threads.length" class="empty">
      No owned App Server thread is currently connected.
    </div>
    <template v-else
      ><label class="field"
        >Owned thread<select v-model="selected">
          <option
            v-for="thread in threads"
            :key="thread.thread_id"
            :value="thread.thread_id"
          >
            {{ threadLabel(thread.thread_id, operator.snapshot) }}
          </option>
        </select></label
      >
      <div v-if="target" class="flex items-center justify-between gap-2">
        <span class="help break-all"
          >Active turn: {{ target.active_turn || "None" }}</span
        ><StatusPill
          :state="target.busy ? 'running' : 'ready'"
          :label="target.busy ? 'Busy' : 'Idle'"
        />
      </div>
      <template v-if="target?.active_turn && target.busy"
        ><label class="field"
          >Steering input<textarea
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
    <p class="help">
      Only observed active turns on owned connections can be controlled.
    </p>
  </section>
</template>
