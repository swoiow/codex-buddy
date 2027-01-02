<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useOperatorStore } from "../stores/operator";
import { threadLabel } from "../domain/jobs";
import StatusPill from "./StatusPill.vue";
import PermissionProvenance from "./PermissionProvenance.vue";
import { useDraftStore } from "../stores/drafts";
const props = defineProps<{ threadId?: string }>();
const { t } = useI18n();
const operator = useOperatorStore();
const drafts = useDraftStore();
const selected = ref("");
// Every owned live connection is listed, matching the header count.
// Filtering out threads whose managed session is unavailable (paused,
// recovery error, broken binding) made this panel claim nothing was
// connected while a busy thread was, and hid steering/interrupt exactly
// when the session state was already degraded.
const threads = computed(() => operator.snapshot?.threads ?? []);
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
    // Keep the selection pointing at a listed thread: a stale id left
    // after disconnect rendered a blank select with no target panel.
    if (!props.threadId && !items.some((item) => item.thread_id === selected.value)) {
      selected.value = items[0]?.thread_id ?? "";
    }
  },
  { immediate: true },
);
async function control(action: "steer" | "interrupt") {
  const thread = target.value;
  if (!thread?.active_turn || !thread.busy || !operator.canMutate) return;
  if (action === "interrupt" && !window.confirm(t("conversations.controls.interruptConfirm")))
    return;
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
    t("conversations.controls.controlAcknowledged"),
    t("conversations.controls.threadControlReference"),
  );
  if (result && action === "steer" && drafts.epoch === sentEpoch && sentDraft.text === sentText)
    sentDraft.text = "";
}
</script>
<template>
  <!-- self-start: in the Settings two-column grid this panel must hug its
       content like the sibling panel, not stretch to the row height and
       leave a large empty padded area below the controls. -->
  <section class="panel grid gap-3 self-start" data-testid="connected-threads">
    <h2 class="title">{{ $t("conversations.controls.connectedThreads") }}</h2>
    <div v-if="threadId ? !target : !threads.length" class="empty">
      {{ $t("conversations.controls.noConnected") }}
    </div>
    <template v-else
      ><label v-if="!threadId" class="field"
        >{{ $t("jobs.ownedThread")
        }}<select v-model="selected">
          <option v-for="thread in threads" :key="thread.thread_id" :value="thread.thread_id">
            {{ threadLabel(thread.thread_id, operator.snapshot) }}
          </option>
        </select></label
      >
      <div v-if="target" class="flex items-center justify-between gap-2">
        <span class="help break-all">{{
          $t("conversations.controls.activeTurn", {
            turn: target.active_turn || $t("common.none"),
          })
        }}</span><StatusPill
          :state="target.busy ? 'running' : 'ready'"
          :label="
            target.busy ? $t('conversations.controls.busy') : $t('conversations.controls.idle')
          "
        />
      </div>
      <PermissionProvenance v-if="operator.status === 'ready'" :thread="target" />
      <template v-if="target?.active_turn && target.busy"
        ><label class="field"
          >{{ $t("conversations.controls.steeringInput")
          }}<textarea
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
            {{ $t("conversations.controls.steer") }}</button><button
            class="btn btn-danger"
            :disabled="!operator.canMutate"
            @click="control('interrupt')"
          >
            {{ $t("conversations.controls.interrupt") }}
          </button>
        </div></template
      >
    </template>
    <p class="help">{{ $t("conversations.controls.onlyObserved") }}</p>
    <div v-if="blocked.length" class="grid gap-2" data-testid="blocked-threads">
      <h3 class="section-title">{{ $t("conversations.controls.recoveryBlocked") }}</h3>
      <article
        v-for="[threadId, reason] in blocked"
        :key="threadId"
        class="rounded-lg border border-line p-3 grid gap-2"
        :data-testid="'blocked-thread-' + threadId"
      >
        <div class="flex items-center justify-between gap-2">
          <span class="help break-all">{{
            threadLabel(threadId, operator.snapshot)
          }}</span><StatusPill state="blocked" :label="$t('conversations.controls.blocked')" />
        </div>
        <p class="alert">{{ reason }}</p>
        <p class="help">{{ $t("conversations.controls.supervisionParked") }}</p>
      </article>
    </div>
  </section>
</template>
