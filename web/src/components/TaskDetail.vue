<script setup lang="ts">
import { computed, onUnmounted, ref, useId, watch } from "vue";
import { useI18n } from "vue-i18n";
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
const { t, te } = useI18n();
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
  requiredTextError(review.value, t("tasks.detail.reviewEvidence"), 4000),
);
const reviewBlock = computed(() => operatorBlockReason(operator) || reviewError.value);
const steeringError = computed(() =>
  requiredTextError(steering.value, t("tasks.detail.steeringInput"), 16000),
);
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
function statusLabel(state: string) {
  return te("status." + state) ? t("status." + state) : state;
}
function cancelRead() {
  reading?.abort();
  reading = undefined;
  clearTimeout(timer);
}
async function loadEvidence(attempt = 0) {
  cancelRead();
  evidence.value = null;
  if (!terminal.value || !props.job.turn || props.job.transport !== "app-server") {
    outputStatus.value = t("tasks.detail.outputNotAvailable");
    return;
  }
  if (!operator.snapshot?.capture_text) {
    outputStatus.value = t("tasks.detail.captureDisabled");
    return;
  }
  if (operator.status !== "ready") {
    outputStatus.value = t("tasks.detail.operatorNotReady");
    return;
  }
  const controller = new AbortController();
  reading = controller;
  const job = props.job;
  outputStatus.value = t("tasks.detail.loadingEvidence");
  try {
    const result = await operator.readEvidence(job, controller.signal);
    if (reading !== controller || props.job.id !== job.id) return;
    evidence.value = result;
    outputStatus.value = result?.text
      ? ""
      : result?.state === "queued"
        ? t("tasks.detail.projectionPending")
        : t("tasks.detail.noCapturedOutput");
    if (result?.state === "queued" && attempt < 5)
      timer = setTimeout(() => void loadEvidence(attempt + 1), 1800);
  } catch (cause) {
    if (reading !== controller) return;
    outputStatus.value =
      cause instanceof ApiError && cause.status === 404
        ? t("tasks.detail.noPersistedEvidence")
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
  if (!window.confirm(t("tasks.detail.confirmRecord", { decision: t("status." + decision) })))
    return;
  const result = await operator.mutate<Job>(
    "jobs/" + encodeURIComponent(id) + "/review",
    { decision, evidence: submitted.trim() },
    t("tasks.detail.reviewRecorded"),
    t("tasks.detail.reviewLabel", { id }),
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
  if (action === "interrupt" && !window.confirm(t("tasks.detail.confirmInterrupt"))) return;
  if (action === "steer" && steeringError.value) return;
  const result = await operator.mutate<{ status: string }>(
    "turns/control",
    {
      thread_id: thread.thread_id,
      turn_id: turn,
      action,
      ...(action === "steer" ? { text: submitted.trim() } : {}),
    },
    t("tasks.detail.controlAcknowledged"),
    t("tasks.detail.turnControlLabel"),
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
    <div v-if="job.error_message" class="alert mb-3" data-testid="task-failure-reason">
      <p class="font-medium">{{ $t("tasks.detail.failureReason") }}</p>
      <p v-if="job.error_info" class="help">{{ job.error_info }}</p>
      <p class="whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
        {{ job.error_message.slice(0, 500) }}
      </p>
      <details v-if="job.error_message.length > 500">
        <summary>{{ $t("tasks.detail.showFullFailureReason") }}</summary>
        <pre>{{ job.error_message }}</pre>
      </details>
    </div>
    <p v-if="job.state === 'uncertain'" class="alert mb-3">
      {{ $t("tasks.detail.uncertainAlert") }}
    </p>
    <p
      v-if="job.state === 'queued' && deps.some((d) => d.job?.state !== 'accepted')"
      class="alert mb-3"
    >
      {{ $t("tasks.detail.waitingPredecessorAlert") }}
    </p>
    <p
      v-if="job.state === 'accepted' && job.completion_policy === 'runtime_completed'"
      class="alert mb-3"
    >
      {{ $t("tasks.detail.runtimeOnlyAlert") }}
    </p>
    <nav class="tabs mb-4" :aria-label="$t('tasks.detail.detailLabel')" role="tablist">
      <button
        v-for="item in tabs"
        :key="item"
        :data-testid="'detail-tab-' + item.toLowerCase()"
        class="tab"
        role="tab"
        :aria-selected="tab === item"
        @click="tab = item"
      >
        {{ $t("tasks.detail.tab" + item) }}
      </button>
    </nav>
    <div v-if="tab === 'Result'" class="grid gap-3" role="tabpanel">
      <div class="flex justify-between items-center gap-2">
        <h4 class="section-title">{{ $t("tasks.detail.assistantOutput") }}</h4>
        <button v-if="terminal && job.turn" class="btn text-xs" @click="loadEvidence()">
          {{ $t("tasks.detail.refreshOutput") }}
        </button>
      </div>
      <div
        data-testid="runtime-output"
        v-if="evidence?.text"
        class="rounded-lg border border-line p-4"
      >
        <div class="flex gap-2 items-center mb-2">
          <StatusPill :state="evidence.state" /><span class="help">{{
            evidence.selection || $t("tasks.detail.noAssistantItem")
          }}</span>
        </div>
        <pre class="text-sm">{{ evidence.text }}</pre>
        <p data-testid="output-truncated" v-if="evidence.truncated" class="alert mt-3">
          {{ $t("tasks.detail.outputTruncated") }}
        </p>
      </div>
      <div data-testid="live-output" v-else-if="liveText" class="rounded-lg bg-canvas p-4">
        <p class="help mb-2">{{ $t("tasks.detail.liveOutputHelp") }}</p>
        <pre class="text-sm">{{ liveText }}</pre>
      </div>
      <div v-else class="empty">
        {{ outputStatus || $t("tasks.detail.waitingOutput") }}
      </div>
      <div v-if="job.evidence" class="rounded-lg bg-canvas p-3">
        <h4 class="section-title mb-2">
          {{
            job.state === "accepted" && job.completion_policy === "runtime_completed"
              ? $t("tasks.detail.runtimeCompletionEvidence")
              : $t("tasks.detail.recordedEvidence")
          }}
        </h4>
        <pre>{{ job.evidence }}</pre>
      </div>
      <p class="help">{{ $t("tasks.detail.outputAcceptanceSeparate") }}</p>
    </div>
    <div v-else-if="tab === 'Activity'" role="tabpanel" class="grid gap-2">
      <p class="help">
        {{ $t("tasks.detail.activityHelp") }}
        {{
          observer.status === "connected"
            ? $t("tasks.detail.streamConnected")
            : $t("tasks.detail.connectObserver")
        }}
      </p>
      <div v-if="!activity.length" class="empty">{{ $t("tasks.detail.noMatchingEvents") }}</div>
      <article v-for="event in activity" :key="event.seq" class="rounded-lg bg-canvas p-3">
        <p class="font-medium break-all">{{ event.kind }}</p>
        <p class="help">
          {{ formatTime(event.at) }} · #{{ event.seq }} ·
          {{ event.status || event.tool_name || "" }}
        </p>
        <pre v-if="event.error_message"
          >{{ event.error_info ? event.error_info + ": " : "" }}{{ event.error_message }}</pre>
        <pre v-if="captureAllowed && (event.delta || event.last_assistant_message)">{{
          event.delta || event.last_assistant_message
        }}</pre>
      </article>
    </div>
    <div v-else-if="tab === 'Evidence'" role="tabpanel" class="grid gap-3">
      <p class="help">
        {{ $t("tasks.detail.evidenceHelp") }}
      </p>
      <div v-if="evidence" class="rounded-lg bg-canvas p-3">
        <p class="font-medium">
          {{ $t("tasks.detail.runtimeProjection", { state: statusLabel(evidence.state) }) }}
        </p>
        <p class="help mt-1">
          {{ $t("tasks.detail.turnStatus", { status: statusLabel(evidence.turn_status) }) }}
        </p>
        <p v-if="evidence.digest" class="mono mt-2">SHA-256 {{ evidence.digest }}</p>
      </div>
      <div data-testid="recorded-review" v-if="job.evidence" class="rounded-lg bg-canvas p-3">
        <p class="section-title mb-2">
          {{
            job.state === "accepted" && job.completion_policy === "runtime_completed"
              ? $t("tasks.detail.runtimeCompletionEvidence")
              : $t("tasks.detail.recordedEvidence")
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
          >{{ $t("tasks.detail.reviewEvidence")
          }}<textarea
            data-testid="review-evidence"
            v-model="review"
            rows="4"
            maxlength="4000"
            :placeholder="$t('tasks.detail.reviewPlaceholder')"
            :disabled="!canReview"
            :aria-invalid="Boolean(review.trim() && reviewError)"
            :aria-describedby="fieldId + '-review'"
          ></textarea>
        </label>
        <p :id="fieldId + '-review'" class="help" role="status" data-testid="review-validation">
          {{ reviewBlock || $t("tasks.detail.reviewHelp") }}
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
              {{ $t("tasks.detail.acceptWithEvidence") }}</button
            ><button
              data-testid="review-fail"
              type="button"
              class="btn btn-danger"
              :disabled="!canReview || Boolean(reviewError)"
              @click="decide('failed')"
            >
              {{ $t("tasks.detail.markFailed") }}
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
            {{ $t("tasks.detail.cancelQueuedTask") }}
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
      <p class="section-title">{{ $t("tasks.detail.instruction") }}</p>
      <pre class="rounded-lg bg-canvas p-3 text-sm">{{ job.prompt }}</pre>
      <dl class="grid gap-3 text-xs">
        <div>
          <dt class="text-muted">{{ $t("tasks.detail.taskId") }}</dt>
          <dd class="mono">{{ job.id }}</dd>
        </div>
        <div>
          <dt class="text-muted">{{ $t("tasks.detail.sessionThread") }}</dt>
          <dd class="mono">{{ job.session }}</dd>
        </div>
        <div>
          <dt class="text-muted">{{ $t("tasks.detail.turn") }}</dt>
          <dd class="mono">{{ job.turn || $t("tasks.detail.notBound") }}</dd>
        </div>
        <div>
          <dt class="text-muted">{{ $t("tasks.detail.eligibleFrom") }}</dt>
          <dd>{{ formatTime(job.due) }}</dd>
        </div>
        <div>
          <dt class="text-muted">{{ $t("tasks.detail.completionPolicy") }}</dt>
          <dd>{{ job.completion_policy }}</dd>
        </div>
      </dl>
      <div v-if="deps.length">
        <h4 class="section-title mb-2">{{ $t("tasks.detail.predecessors") }}</h4>
        <div
          v-for="dep in deps"
          :key="dep.id"
          class="flex flex-wrap items-center justify-between gap-2 mb-2 text-xs"
        >
          <span>{{
            dep.job
              ? titleOf(dep.job)
              : $t("tasks.detail.predecessorNotInSnapshot", { id: shortId(dep.id) })
          }}</span><StatusPill :state="dep.job ? displayJobState(dep.job) : 'unknown'" />
        </div>
      </div>
    </div>
    <details v-if="target && job.turn" class="mt-5 border-t border-line pt-3">
      <summary data-testid="open-turn-control" class="cursor-pointer font-medium">
        {{ $t("tasks.detail.controlActiveTurn") }}
      </summary>
      <label class="field mt-3"
        >{{ $t("tasks.detail.steeringInput")
        }}<textarea
          data-testid="steering-input"
          v-model="steering"
          rows="3"
          maxlength="16000"
          :aria-invalid="Boolean(steering.trim() && steeringError)"
          :aria-describedby="fieldId + '-steering'"
        ></textarea>
      </label>
      <p :id="fieldId + '-steering'" class="help" role="status" data-testid="steering-validation">
        {{ operatorBlockReason(operator) || steeringError || $t("tasks.detail.steeringHelp") }}
      </p>
      <div class="mt-2 flex flex-wrap gap-2">
        <button
          data-testid="steer-turn"
          class="btn"
          :disabled="!operator.canMutate || Boolean(steeringError)"
          @click="control('steer')"
        >
          {{ $t("tasks.detail.steer") }}</button><button
          data-testid="interrupt-turn"
          class="btn btn-danger"
          :disabled="!operator.canMutate"
          @click="control('interrupt')"
        >
          {{ $t("tasks.detail.interrupt") }}
        </button>
      </div>
    </details>
    <button
      v-if="tab !== 'Evidence' && ['verifying', 'uncertain', 'queued'].includes(job.state)"
      class="btn mt-4"
      data-testid="open-review"
      @click="tab = 'Evidence'"
    >
      {{ job.state === "queued" ? $t("tasks.detail.reviewCancel") : $t("tasks.detail.openReview") }}
    </button>
  </div>
</template>
