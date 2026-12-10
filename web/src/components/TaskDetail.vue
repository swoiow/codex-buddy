<script setup lang="ts">
import { computed, onUnmounted, ref, useId, watch } from "vue";
import { useOperatorStore } from "../stores/operator";
import { useObserverStore } from "../stores/observer";
import { useDraftStore } from "../stores/drafts";
import { operatorBlockReason, requiredTextError } from "../domain/validation";
import { ApiError, describeError } from "../api/client";
import {
  dependenciesOf,
  displayJobState,
  formatTime,
  jobRoleLabel,
  shortId,
  titleOf,
} from "../domain/jobs";
import type { Job, TurnEvidence } from "../types/operator";
import StatusPill from "./StatusPill.vue";
import FactPanel from "./FactPanel.vue";

type DetailTab = "Result" | "Activity" | "Evidence" | "Details";
const props = defineProps<{ job: Job; initialTab?: DetailTab }>();
const emit = defineEmits<{ updated: [job: Job] }>();
const operator = useOperatorStore();
const observer = useObserverStore();
const drafts = useDraftStore();
const fieldId = useId();
const tab = ref<DetailTab>(props.initialTab ?? "Result");
const evidence = ref<TurnEvidence | null>(null);
const outputStatus = ref("");
const review = computed({
  get: () => drafts.review(props.job.id).text,
  set: (value: string) => {
    drafts.review(props.job.id).text = value;
  },
});
const steering = computed({
  get: () => (props.job.turn ? drafts.steering(props.job.session, props.job.turn).text : ""),
  set: (value: string) => {
    if (props.job.turn) drafts.steering(props.job.session, props.job.turn).text = value;
  },
});
let reading: AbortController | undefined;
let timer: ReturnType<typeof setTimeout> | undefined;
const deps = computed(() =>
  dependenciesOf(props.job).map((id) => ({
    id,
    job: operator.jobs.find((j) => j.id === id),
  })),
);
const activity = computed(() =>
  props.job.turn
    ? observer.events
        .filter(
          (event) => event.session_id === props.job.session && event.turn_id === props.job.turn,
        )
        .slice(-100)
        .reverse()
    : [],
);
const target = computed(() =>
  operator.snapshot?.threads.find(
    (thread) =>
      thread.thread_id === props.job.session &&
      thread.active_turn === props.job.turn &&
      thread.busy &&
      !operator.sessions.some((item) => item.thread_id === thread.thread_id && !item.available),
  ),
);
const terminal = computed(() =>
  ["verifying", "accepted", "failed", "uncertain"].includes(props.job.state),
);
const canReview = computed(
  () => ["verifying", "uncertain", "queued"].includes(props.job.state) && operator.canMutate,
);
const reviewError = computed(() =>
  requiredTextError(review.value, "Independent review evidence", 4000),
);
const reviewBlock = computed(() => operatorBlockReason(operator) || reviewError.value);
const steeringError = computed(() => requiredTextError(steering.value, "Steering input", 16000));
const tabs: DetailTab[] = ["Result", "Activity", "Evidence", "Details"];
const captureAllowed = computed(
  () => operator.status === "ready" && operator.snapshot?.capture_text === true,
);
const liveText = computed(() =>
  captureAllowed.value
    ? activity.value
        .slice()
        .reverse()
        .filter((row) => row.delta)
        .map((row) => row.delta)
        .join("")
        .slice(-16000)
    : "",
);
function cancelRead() {
  reading?.abort();
  reading = undefined;
  clearTimeout(timer);
}
async function loadEvidence(attempt = 0) {
  cancelRead();
  evidence.value = null;
  if (!terminal.value || !props.job.turn || props.job.transport !== "app-server") {
    outputStatus.value = "Runtime output is not available for this task yet.";
    return;
  }
  if (!operator.snapshot?.capture_text) {
    outputStatus.value =
      "Text capture is disabled by the backend. Review artifacts or external evidence instead.";
    return;
  }
  if (operator.status !== "ready") {
    outputStatus.value = "Operator connection is not ready.";
    return;
  }
  const controller = new AbortController();
  reading = controller;
  const job = props.job;
  outputStatus.value = "Loading runtime evidence…";
  try {
    const result = await operator.readEvidence(job, controller.signal);
    if (reading !== controller || props.job.id !== job.id) return;
    evidence.value = result;
    outputStatus.value = result?.text
      ? ""
      : result?.state === "queued"
        ? "Projection pending."
        : "No captured assistant output.";
    if (result?.state === "queued" && attempt < 5)
      timer = setTimeout(() => void loadEvidence(attempt + 1), 1800);
  } catch (cause) {
    if (reading !== controller) return;
    outputStatus.value =
      cause instanceof ApiError && cause.status === 404
        ? "No persisted evidence for this turn yet."
        : describeError(cause);
  } finally {
    if (reading === controller) reading = undefined;
  }
}
watch(
  () => props.job.id,
  () => {
    tab.value = props.initialTab ?? "Result";
  },
);
watch(
  [
    () => props.job.id,
    () => props.job.turn,
    () => props.job.state,
    () => operator.status,
    () => operator.snapshot?.capture_text,
  ],
  () => void loadEvidence(),
  { immediate: true },
);
onUnmounted(cancelRead);
function addFactReference(value: string) {
  if (!canReview.value) return;
  const next = [review.value.trim(), value].filter(Boolean).join("\n");
  if (next.length <= 4000) review.value = next;
}
async function decide(decision: "accepted" | "failed" | "cancelled") {
  if (!canReview.value || reviewError.value) return;
  const id = props.job.id;
  const submitted = review.value;
  const epoch = drafts.epoch;
  if (!window.confirm("Record " + decision + " for this exact task with the supplied evidence?"))
    return;
  const result = await operator.mutate<Job>(
    "jobs/" + encodeURIComponent(id) + "/review",
    { decision, evidence: submitted.trim() },
    "Review decision recorded.",
    "Review " + id,
  );
  if (result && drafts.epoch === epoch) {
    if (drafts.review(id).text === submitted) drafts.review(id).text = "";
    emit("updated", result);
  }
}
async function control(action: "steer" | "interrupt") {
  if (!target.value || !operator.canMutate) return;
  const thread = target.value;
  const turn = thread.active_turn!;
  const submitted = steering.value;
  const epoch = drafts.epoch;
  if (action === "interrupt" && !window.confirm("Interrupt this exact active turn?")) return;
  if (action === "steer" && steeringError.value) return;
  const result = await operator.mutate<{ status: string }>(
    "turns/control",
    {
      thread_id: thread.thread_id,
      turn_id: turn,
      action,
      ...(action === "steer" ? { text: submitted.trim() } : {}),
    },
    "Control acknowledged; runtime completion remains separate.",
    "Turn control",
  );
  if (
    result &&
    action === "steer" &&
    drafts.epoch === epoch &&
    drafts.steering(thread.thread_id, turn).text === submitted
  )
    drafts.steering(thread.thread_id, turn).text = "";
}
</script>
<template>
  <div class="min-w-0">
    <div class="flex items-start justify-between gap-3 mb-3">
      <div class="min-w-0">
        <p class="help">{{ jobRoleLabel(job) }} · {{ job.transport }}</p>
        <h3 class="font-semibold text-base break-words">{{ titleOf(job) }}</h3>
      </div>
      <StatusPill :state="displayJobState(job)" />
    </div>
    <p v-if="job.state === 'uncertain'" class="alert mb-3">
      Delivery or completion is uncertain. Inspect the runtime before recording an independent
      decision. Do not resubmit blindly.
    </p>
    <p
      v-if="job.state === 'queued' && deps.some((d) => d.job?.state !== 'accepted')"
      class="alert mb-3"
    >
      Waiting for accepted predecessor evidence. Missing predecessors may be outside the bounded
      queue snapshot.
    </p>
    <p
      v-if="job.state === 'accepted' && job.completion_policy === 'runtime_completed'"
      class="alert mb-3"
    >
      Runtime-only completion; no independent artifact validation.
    </p>
    <nav class="tabs mb-4" aria-label="Task detail" role="tablist">
      <button
        v-for="item in tabs"
        :key="item"
        :data-testid="'detail-tab-' + item.toLowerCase()"
        class="tab"
        role="tab"
        :aria-selected="tab === item"
        @click="tab = item"
      >
        {{ item }}
      </button>
    </nav>
    <div v-if="tab === 'Result'" class="grid gap-3" role="tabpanel">
      <div class="flex justify-between items-center gap-2">
        <h4 class="section-title">Assistant output</h4>
        <button v-if="terminal && job.turn" class="btn text-xs" @click="loadEvidence()">
          Refresh output
        </button>
      </div>
      <div
        data-testid="runtime-output"
        v-if="evidence?.text"
        class="rounded-lg border border-line p-4"
      >
        <div class="flex gap-2 items-center mb-2">
          <StatusPill :state="evidence.state" /><span class="help">{{
            evidence.selection || "No assistant item"
          }}</span>
        </div>
        <pre class="text-sm">{{ evidence.text }}</pre>
        <p data-testid="output-truncated" v-if="evidence.truncated" class="alert mt-3">
          Output truncated; digest covers the full selected text.
        </p>
      </div>
      <div data-testid="live-output" v-else-if="liveText" class="rounded-lg bg-canvas p-4">
        <p class="help mb-2">Recent streamed text · bounded, not final evidence</p>
        <pre class="text-sm">{{ liveText }}</pre>
      </div>
      <div v-else class="empty">
        {{ outputStatus || "Waiting for runtime output." }}
      </div>
      <div v-if="job.evidence" class="rounded-lg bg-canvas p-3">
        <h4 class="section-title mb-2">
          {{
            job.state === "accepted" && job.completion_policy === "runtime_completed"
              ? "Runtime completion evidence"
              : "Recorded evidence"
          }}
        </h4>
        <pre>{{ job.evidence }}</pre>
      </div>
      <p class="help">Runtime output and acceptance are separate.</p>
    </div>
    <div v-else-if="tab === 'Activity'" role="tabpanel" class="grid gap-2">
      <p class="help">
        Recent observer events for this exact turn.
        {{
          observer.status === "connected"
            ? "Stream connected."
            : "Connect the observer in Settings for live activity."
        }}
      </p>
      <div v-if="!activity.length" class="empty">No matching events in the local buffer.</div>
      <article v-for="event in activity" :key="event.seq" class="rounded-lg bg-canvas p-3">
        <p class="font-medium break-all">{{ event.kind }}</p>
        <p class="help">
          {{ formatTime(event.at) }} · #{{ event.seq }} ·
          {{ event.status || event.tool_name || "" }}
        </p>
        <pre v-if="captureAllowed && (event.delta || event.last_assistant_message)">{{
          event.delta || event.last_assistant_message
        }}</pre>
      </article>
    </div>
    <div v-else-if="tab === 'Evidence'" role="tabpanel" class="grid gap-3">
      <p class="help">
        Independently validate artifacts, tests and facts before accepting a step. Evidence is an
        operator attestation.
      </p>
      <div v-if="evidence" class="rounded-lg bg-canvas p-3">
        <p class="font-medium">Runtime projection · {{ evidence.state }}</p>
        <p class="help mt-1">Turn status: {{ evidence.turn_status }}</p>
        <p v-if="evidence.digest" class="mono mt-2">SHA-256 {{ evidence.digest }}</p>
      </div>
      <div data-testid="recorded-review" v-if="job.evidence" class="rounded-lg bg-canvas p-3">
        <p class="section-title mb-2">
          {{
            job.state === "accepted" && job.completion_policy === "runtime_completed"
              ? "Runtime completion evidence"
              : "Recorded evidence"
          }}
        </p>
        <pre>{{ job.evidence }}</pre>
      </div>
      <form
        v-if="['verifying', 'uncertain', 'queued'].includes(job.state)"
        class="grid gap-3"
        @submit.prevent
      >
        <label class="field"
          >Independent review evidence<textarea
            data-testid="review-evidence"
            v-model="review"
            rows="4"
            maxlength="4000"
            placeholder="Test results, artifact references, independent findings…"
            :disabled="!canReview"
            :aria-invalid="Boolean(review.trim() && reviewError)"
            :aria-describedby="fieldId + '-review'"
          ></textarea>
        </label>
        <p :id="fieldId + '-review'" class="help" role="status" data-testid="review-validation">
          {{ reviewBlock || "Record the independent evidence supporting this decision." }}
        </p>
        <div class="flex flex-wrap gap-2">
          <template v-if="job.state !== 'queued'"
            ><button
              type="button"
              class="btn btn-primary"
              :disabled="!canReview || Boolean(reviewError)"
              data-testid="review-accept"
              @click="decide('accepted')"
            >
              Accept with evidence</button
            ><button
              data-testid="review-fail"
              type="button"
              class="btn btn-danger"
              :disabled="!canReview || Boolean(reviewError)"
              @click="decide('failed')"
            >
              Mark failed
            </button></template
          >
          <button
            v-else
            data-testid="review-cancel"
            type="button"
            class="btn btn-danger"
            :disabled="!canReview || Boolean(reviewError)"
            @click="decide('cancelled')"
          >
            Cancel queued task
          </button>
        </div>
      </form>
      <FactPanel
        v-if="operator.capabilities?.features.facts"
        :key="job.id"
        :review-reference="canReview"
        :remaining="Math.max(0, 4000 - review.trim().length - (review.trim() ? 1 : 0))"
        @reference="addFactReference"
      />
    </div>
    <div v-else role="tabpanel" class="grid gap-3">
      <p class="section-title">Instruction</p>
      <pre class="rounded-lg bg-canvas p-3 text-sm">{{ job.prompt }}</pre>
      <dl class="grid gap-3 text-xs">
        <div>
          <dt class="text-muted">Task ID</dt>
          <dd class="mono">{{ job.id }}</dd>
        </div>
        <div>
          <dt class="text-muted">Session / thread</dt>
          <dd class="mono">{{ job.session }}</dd>
        </div>
        <div>
          <dt class="text-muted">Turn</dt>
          <dd class="mono">{{ job.turn || "Not bound" }}</dd>
        </div>
        <div>
          <dt class="text-muted">Eligible from</dt>
          <dd>{{ formatTime(job.due) }}</dd>
        </div>
        <div>
          <dt class="text-muted">Completion policy</dt>
          <dd>{{ job.completion_policy }}</dd>
        </div>
      </dl>
      <div v-if="deps.length">
        <h4 class="section-title mb-2">Predecessors</h4>
        <div
          v-for="dep in deps"
          :key="dep.id"
          class="flex flex-wrap items-center justify-between gap-2 mb-2 text-xs"
        >
          <span>{{
            dep.job ? titleOf(dep.job) : shortId(dep.id) + " · not in snapshot"
          }}</span><StatusPill :state="dep.job ? displayJobState(dep.job) : 'unknown'" />
        </div>
      </div>
    </div>
    <details v-if="target && job.turn" class="mt-5 border-t border-line pt-3">
      <summary data-testid="open-turn-control" class="cursor-pointer font-medium">
        Control active turn
      </summary>
      <label class="field mt-3"
        >Steering input<textarea
          data-testid="steering-input"
          v-model="steering"
          rows="3"
          maxlength="16000"
          :aria-invalid="Boolean(steering.trim() && steeringError)"
          :aria-describedby="fieldId + '-steering'"
        ></textarea>
      </label>
      <p :id="fieldId + '-steering'" class="help" role="status" data-testid="steering-validation">
        {{
          operatorBlockReason(operator) ||
          steeringError ||
          "This input supplements the exact active turn; it does not queue a new message."
        }}
      </p>
      <div class="mt-2 flex flex-wrap gap-2">
        <button
          data-testid="steer-turn"
          class="btn"
          :disabled="!operator.canMutate || Boolean(steeringError)"
          @click="control('steer')"
        >
          Steer</button
        ><button
          data-testid="interrupt-turn"
          class="btn btn-danger"
          :disabled="!operator.canMutate"
          @click="control('interrupt')"
        >
          Interrupt
        </button>
      </div>
    </details>
    <button
      v-if="tab !== 'Evidence' && ['verifying', 'uncertain', 'queued'].includes(job.state)"
      class="btn mt-4"
      data-testid="open-review"
      @click="tab = 'Evidence'"
    >
      {{ job.state === "queued" ? "Review / cancel" : "Open independent review" }}
    </button>
  </div>
</template>
