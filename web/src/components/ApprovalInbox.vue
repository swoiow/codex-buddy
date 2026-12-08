<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from "vue";
import { useOperatorStore } from "../stores/operator";
import { shortId } from "../domain/jobs";
import type { ApprovalRequest } from "../types/operator";
import StatusPill from "./StatusPill.vue";
const operator = useOperatorStore();
// expires_in is a snapshot value from the last refresh. Stamp each request
// when its value arrives and tick it down locally every second, so a
// request that expires while being read disables itself instead of staying
// clickable until the next 2.5s poll (the backend still re-checks expiry).
const now = ref(Date.now());
let ticker: ReturnType<typeof setInterval> | undefined;
onMounted(() => {
  ticker = setInterval(() => (now.value = Date.now()), 1000);
});
onUnmounted(() => clearInterval(ticker));
const received = ref(new Map<string, { expiresIn: number; at: number }>());
watch(
  () => operator.approvals,
  (list) => {
    const next = new Map<string, { expiresIn: number; at: number }>();
    for (const item of list) {
      const prior = received.value.get(item.id);
      // A changed server value re-stamps; an unchanged one keeps counting
      // down from its original receipt.
      next.set(
        item.id,
        prior && prior.expiresIn === item.expires_in
          ? prior
          : { expiresIn: item.expires_in, at: Date.now() },
      );
    }
    received.value = next;
  },
  { immediate: true },
);
function remaining(request: ApprovalRequest) {
  const stamp = received.value.get(request.id);
  if (!stamp) return Math.max(0, request.expires_in);
  return Math.max(0, stamp.expiresIn - Math.floor((now.value - stamp.at) / 1000));
}
function canDecide(request: ApprovalRequest, decision: "accept" | "decline") {
  return (
    operator.canMutate &&
    operator.capabilities?.features.manual_approvals === true &&
    Boolean(operator.snapshot?.approvals_enabled) &&
    remaining(request) > 0 &&
    request.allowed_decisions?.includes(decision) === true
  );
}
async function decide(request: ApprovalRequest, decision: "accept" | "decline") {
  if (!canDecide(request, decision)) return;
  if (
    decision === "accept" &&
    !window.confirm("Approve this exact displayed request once? Review all parameters.")
  )
    return;
  await operator.mutate(
    "approvals/decide",
    { id: request.id, digest: request.digest, decision },
    "Decision recorded; delivery is tracked separately.",
    "Approval " + request.id,
  );
}
</script>
<template>
  <section class="panel grid gap-4">
    <div class="flex justify-between gap-3 items-center">
      <div>
        <h2 class="title">Approval inbox</h2>
        <p class="help">Explicit, connection-bound decisions; no session-wide grants.</p>
      </div>
      <StatusPill
        :state="operator.approvals.length ? 'verifying' : 'ready'"
        :label="operator.approvals.length + ' pending'"
      />
    </div>
    <p v-if="!operator.snapshot?.approvals_enabled" class="alert">
      Manual approvals are disabled on this backend. Requests decline by default.
    </p>
    <div v-else-if="!operator.approvals.length" class="empty">No pending approval requests.</div>
    <article
      v-for="item in operator.approvals"
      :key="item.id"
      :data-testid="'approval-' + item.id"
      class="rounded-lg border border-line p-4 grid gap-3"
    >
      <div class="flex flex-wrap justify-between gap-2">
        <h3 class="font-semibold break-all">{{ item.method }}</h3>
        <span class="text-xs text-muted">{{ remaining(item) }}s remaining</span>
      </div>
      <p class="mono">Thread {{ shortId(item.thread_id) }} · Turn {{ shortId(item.turn_id) }}</p>
      <pre class="rounded-lg bg-canvas p-3 max-h-80 overflow-auto">{{
        JSON.stringify(item.params, null, 2)
      }}</pre>
      <p class="mono text-muted">SHA-256 {{ item.digest }}</p>
      <p v-if="item.accept_error" data-testid="approval-restriction" class="alert">
        {{ item.accept_error }}
      </p>
      <div class="flex flex-wrap gap-2">
        <button
          class="btn btn-danger"
          data-testid="decline-approval"
          :disabled="!canDecide(item, 'decline')"
          @click="decide(item, 'decline')"
        >
          Decline</button
        ><button
          class="btn btn-primary"
          :disabled="!canDecide(item, 'accept')"
          data-testid="approve-once"
          @click="decide(item, 'accept')"
        >
          Approve once
        </button>
      </div>
    </article>
    <details v-if="operator.history.length">
      <summary class="cursor-pointer font-medium">Recent decision history · metadata only</summary>
      <div
        v-for="item in operator.history.slice(0, 30)"
        :key="item.id"
        class="flex flex-wrap gap-2 justify-between border-b border-line py-3 text-xs"
      >
        <span class="break-all">{{ item.method }} · {{ item.decision || "undecided" }}</span
        ><StatusPill :state="item.state" />
      </div>
    </details>
  </section>
</template>
