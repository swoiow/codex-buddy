<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useOperatorStore } from "../stores/operator";
import { describeError } from "../api/client";
import { displayJobState, jobRoleLabel, shortId } from "../domain/jobs";
import type { Job, WorkflowReport } from "../types/operator";
import StatusPill from "./StatusPill.vue";
import TaskDetail from "./TaskDetail.vue";

const props = defineProps<{ workflow: string }>();
const { t, te } = useI18n();
const operator = useOperatorStore();
const expanded = ref(false);
const report = ref<WorkflowReport | null>(null);
const target = ref("");
const loading = ref(false);
const error = ref("");
const submitting = ref(false);
let request: AbortController | undefined;
// Re-read on relevant state changes, not on every bounded ledger poll.
const revision = computed(() =>
  JSON.stringify({
    jobs: operator.jobs
      .filter((job) => job.workflow === props.workflow)
      .map((job) => [job.id, job.state, job.turn, job.evidence]),
    preparation: operator.workflows.find((item) => item.id === props.workflow),
    sessions: operator.sessions.map((item) => [item.thread_id, item.available, item.workspace_id]),
    capture: operator.snapshot?.capture_text,
  }),
);
function stateLabel(state: string): string {
  return te("status." + state) ? t("status." + state) : state;
}
function clear() {
  request?.abort();
  request = undefined;
  report.value = null;
  loading.value = false;
  target.value = "";
}
async function refresh() {
  request?.abort();
  if (!expanded.value || operator.status !== "ready") {
    clear();
    return;
  }
  const controller = new AbortController();
  request = controller;
  loading.value = true;
  error.value = "";
  try {
    const value = await operator.readReport(props.workflow, controller.signal);
    if (request !== controller) return;
    report.value = value;
    if (!value?.summary_targets.some((item) => item.session === target.value)) target.value = "";
  } catch (cause) {
    if (request !== controller) return;
    report.value = null;
    target.value = "";
    error.value = describeError(cause);
  } finally {
    if (request === controller) {
      request = undefined;
      loading.value = false;
    }
  }
}
watch([expanded, revision, () => operator.status], () => void refresh());
onUnmounted(clear);
const completedRuntime = computed(
  () =>
    report.value?.sources.filter(
      ({ job }) => job.state === "accepted" && job.completion_policy === "runtime_completed",
    ).length ?? 0,
);
const reviewed = computed(
  () =>
    report.value?.sources.filter(
      ({ job }) => job.state === "accepted" && job.completion_policy === "manual",
    ).length ?? 0,
);
const canSubmit = computed(
  () =>
    operator.canMutate &&
    !loading.value &&
    !submitting.value &&
    operator.capabilities?.features.summary_jobs &&
    report.value?.can_summarize &&
    report.value.summary_targets.some((item) => item.session === target.value),
);
async function summarize() {
  if (!canSubmit.value) return;
  if (
    !window.confirm(
      report.value?.source_state === "partial"
        ? t("conversations.report.partialConfirm")
        : t("conversations.report.summaryConfirm"),
    )
  )
    return;
  submitting.value = true;
  try {
    await operator.mutate<Job>(
      "workflows/" + encodeURIComponent(props.workflow) + "/summary",
      { session: target.value },
      t("conversations.report.summaryQueued"),
      t("conversations.report.summaryReference", { workflow: props.workflow }),
    );
    await refresh();
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <section class="rounded-lg border border-line p-3 mb-4 grid gap-3" data-testid="workflow-report">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div>
        <h3 class="section-title">{{ $t("conversations.report.workflowReport") }}</h3>
        <p class="help">{{ $t("conversations.report.reportHelp") }}</p>
      </div>
      <button
        type="button"
        class="btn"
        data-testid="toggle-report"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        {{
          expanded ? $t("conversations.report.closeReport") : $t("conversations.report.openReport")
        }}
      </button>
    </div>
    <template v-if="expanded">
      <div class="flex justify-end">
        <button
          class="btn"
          data-testid="refresh-report"
          :disabled="loading || operator.status !== 'ready'"
          @click="refresh()"
        >
          {{ $t("conversations.report.refreshReport") }}
        </button>
      </div>
      <p v-if="error" data-testid="report-error" class="error" role="alert">
        {{ error }}
      </p>
      <p v-if="loading && !report" class="help">{{ $t("conversations.report.loadingReport") }}</p>
      <template v-if="report">
        <div class="flex flex-wrap gap-2 items-center justify-between">
          <div data-testid="report-source-progress">
            <b>{{ report.source_counts.accepted || 0 }} / {{ report.source_total }}</b
            ><span class="help">{{ $t("conversations.report.sourcesCompleted") }}</span>
          </div>
          <StatusPill :state="report.source_state" />
        </div>
        <p class="help" data-testid="report-completion-breakdown">
          {{
            $t("conversations.report.breakdown", {
              runtime: completedRuntime,
              reviewed,
              failed: report.source_counts.failed || 0,
              cancelled: report.source_counts.cancelled || 0,
            })
          }}
        </p>
        <p v-if="report.failure_policy" class="help" data-testid="report-failure-policy">
          {{
            report.failure_policy === "continue_independent"
              ? $t("conversations.report.failurePolicyContinue")
              : $t("conversations.report.failurePolicyStop")
          }}
        </p>
        <div class="grid gap-2 sm:grid-cols-2">
          <article
            v-for="entry in report.sources"
            :key="entry.job.id"
            :data-testid="'report-source-' + entry.job.id"
            class="rounded-lg border border-line p-3 min-w-0 grid gap-2"
          >
            <div class="flex flex-wrap justify-between items-center gap-2">
              <b>{{ jobRoleLabel(entry.job) }}</b><StatusPill
                :state="displayJobState(entry.job)"
                :label="
                  displayJobState(entry.job) === 'completed'
                    ? $t('conversations.report.runtimeCompleted')
                    : undefined
                "
              />
            </div>
            <p class="mono text-xs break-all">{{ entry.job.id }}</p>
            <p class="help">
              {{ $t("conversations.report.threadLabel", { id: shortId(entry.job.session) })
              }}<span v-if="entry.job.turn">{{
                $t("conversations.report.turnSuffix", { id: shortId(entry.job.turn) })
              }}</span>
            </p>
            <p
              v-if="entry.unaccepted_dependencies.length"
              data-testid="blocked-dependencies"
              class="alert"
            >
              {{
                $t("conversations.report.unacceptedPredecessors", {
                  count: entry.unaccepted_dependencies.length,
                })
              }}
            </p>
            <details v-if="entry.dependencies.length">
              <summary class="help cursor-pointer">
                {{ $t("conversations.report.dependencies") }}
              </summary>
              <p v-for="dep in entry.dependencies" :key="dep" class="mono text-xs break-all">
                {{ dep }}
              </p>
            </details>
            <details v-if="entry.job.evidence" data-testid="source-review">
              <summary class="cursor-pointer font-medium">
                {{
                  entry.job.completion_policy === "runtime_completed"
                    ? $t("conversations.report.completionEvidence")
                    : $t("conversations.report.recordedReview")
                }}
              </summary>
              <pre class="mt-2">{{ entry.job.evidence }}</pre>
            </details>
            <details v-if="entry.runtime" data-testid="source-runtime">
              <summary class="cursor-pointer font-medium">
                {{
                  $t("conversations.report.runtimeOutput", {
                    state: stateLabel(entry.runtime.state),
                  })
                }}
              </summary>
              <p v-if="entry.runtime.digest" class="mono text-xs break-all">
                {{ $t("conversations.report.digest", { digest: entry.runtime.digest }) }}
              </p>
              <pre v-if="entry.runtime.text" class="mt-2">{{ entry.runtime.text }}</pre>
              <p v-else class="help">{{ $t("conversations.report.noCapturedText") }}</p>
              <p v-if="entry.runtime.truncated" class="alert">
                {{ $t("conversations.report.outputTruncated") }}
              </p>
            </details>
          </article>
        </div>
        <div v-if="report.summary" class="border-t border-line pt-3" data-testid="report-summary">
          <h4 class="section-title mb-2">{{ $t("conversations.report.synthesisTitle") }}</h4>
          <TaskDetail :key="report.summary.job.id" :job="report.summary.job" />
        </div>
        <div v-else class="border-t border-line pt-3 grid gap-3">
          <h4 class="section-title">{{ $t("conversations.report.createSummary") }}</h4>
          <p class="help">{{ $t("conversations.report.summaryHelp") }}</p>
          <p v-if="report.preparation?.held" class="alert">
            {{ $t("conversations.report.dispatchHeld") }}
          </p>
          <p v-if="report.source_state === 'partial'" data-testid="report-partial" class="alert">
            {{ $t("conversations.report.partialDelivery") }}
          </p>
          <p
            v-else-if="
              !['accepted', 'completed'].includes(report.source_state) && !report.preparation?.held
            "
            class="alert"
          >
            {{ $t("conversations.report.sourcesMustSettle") }}
          </p>
          <p
            v-if="
              ['accepted', 'completed', 'partial'].includes(report.source_state) &&
              !report.summary_targets.length &&
              !report.preparation?.held
            "
            data-testid="report-no-summary-target"
            class="alert"
          >
            {{ $t("conversations.report.noSummaryTarget") }}
          </p>
          <label class="field"
            >{{ $t("conversations.report.summaryThread")
            }}<select
              v-model="target"
              data-testid="summary-target"
              :disabled="!operator.canMutate || loading || !report.can_summarize"
            >
              <option value="">{{ $t("conversations.report.selectEligibleThread") }}</option>
              <option
                v-for="item in report.summary_targets"
                :key="item.session"
                :value="item.session"
              >
                {{ item.label }}
              </option>
            </select></label
          >
          <button
            class="btn btn-primary"
            data-testid="queue-summary"
            :disabled="!canSubmit"
            @click="summarize()"
          >
            {{ $t("conversations.report.queueSummary") }}
          </button>
        </div>
      </template>
    </template>
  </section>
</template>
