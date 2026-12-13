<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useOperatorStore } from "../stores/operator";
import { describeError } from "../api/client";
import type {
  RevisionRequest,
  RevisionSnapshot,
  RevisionState,
  StageAssignment,
} from "../types/operator";
import StatusPill from "./StatusPill.vue";

const { t } = useI18n();
const props = defineProps<{ workflow: string }>();
const operator = useOperatorStore();
const open = ref(false);
const state = ref<RevisionState | null>(null);
const loading = ref(false);
const error = ref("");
const submitting = ref(false);
const draft = ref<StageAssignment[] | null>(null);
const criteria = ref<Record<string, string>>({});
const reason = ref("");
const base = ref<{ revision: number; boundary: string } | null>(null);
const preview = ref<RevisionRequest | null>(null);
let read: AbortController | undefined;
let historyRead: AbortController | undefined;
const historyVersion = ref<number | null>(null);
const historical = ref<RevisionSnapshot | null>(null);
const historyError = ref("");
const historyLoading = ref(false);
const path = "plans/" + encodeURIComponent(props.workflow) + "/revision";
const signature = computed(() =>
  JSON.stringify({
    prep: operator.workflows.find((item) => item.id === props.workflow),
    jobs: operator.jobs
      .filter((item) => item.workflow === props.workflow)
      .map((item) => [item.id, item.state, item.turn, item.evidence]),
  }),
);
function clearDraft() {
  draft.value = null;
  criteria.value = {};
  reason.value = "";
  base.value = null;
  preview.value = null;
}
async function refresh() {
  read?.abort();
  read = undefined;
  if (!open.value || operator.status !== "ready") {
    state.value = null;
    loading.value = false;
    clearDraft();
    return;
  }
  const controller = new AbortController();
  read = controller;
  loading.value = true;
  error.value = "";
  try {
    const value = await operator.readRevision<RevisionState>(props.workflow, controller.signal);
    if (read !== controller) return;
    state.value = value?.plan.id === props.workflow ? value : null;
  } catch (cause) {
    if (read === controller) {
      state.value = null;
      error.value = describeError(cause);
    }
  } finally {
    if (read === controller) {
      loading.value = false;
      read = undefined;
    }
  }
}
watch([open, signature, () => operator.status], () => void refresh());
watch([historyVersion, open, () => operator.status], () => {
  historyRead?.abort();
  historyRead = undefined;
  historical.value = null;
  historyLoading.value = false;
  historyError.value = "";
});
onUnmounted(() => {
  read?.abort();
  historyRead?.abort();
});
async function inspectHistory() {
  const version = historyVersion.value;
  if (!open.value || version === null || operator.status !== "ready") return;
  historyRead?.abort();
  const controller = new AbortController();
  historyRead = controller;
  historyLoading.value = true;
  historyError.value = "";
  historical.value = null;
  try {
    const result = await operator.readPlanRevision(props.workflow, version, controller.signal);
    if (historyRead === controller && historyVersion.value === version) historical.value = result;
  } catch (cause) {
    if (historyRead === controller) historyError.value = describeError(cause);
  } finally {
    if (historyRead === controller) {
      historyRead = undefined;
      historyLoading.value = false;
    }
  }
}
function sameStage(a: StageAssignment, b: StageAssignment) {
  return (
    a.agent_id === b.agent_id &&
    a.stage === b.stage &&
    a.task === b.task &&
    (a.completion_policy ?? "manual") === (b.completion_policy ?? "manual") &&
    JSON.stringify(a.acceptance) === JSON.stringify(b.acceptance) &&
    a.depends_on.length === b.depends_on.length &&
    a.depends_on.every((dep) => b.depends_on.includes(dep))
  );
}
const historyDiff = computed(() => {
  if (!historical.value || !state.value) return [];
  const old = historical.value.plan.assignments,
    current = state.value.plan.assignments;
  return [...new Set([...old.map((item) => item.id), ...current.map((item) => item.id)])].map(
    (id) => {
      const before = old.find((item) => item.id === id),
        after = current.find((item) => item.id === id);
      return {
        id,
        before,
        after,
        change: !before
          ? "added"
          : !after
            ? "removed"
            : sameStage(before, after)
              ? "unchanged"
              : "modified",
      };
    },
  );
});
const current = computed(() =>
  Boolean(
    state.value &&
    base.value &&
    state.value.revision === base.value.revision &&
    state.value.boundary === base.value.boundary &&
    state.value.can_revise,
  ),
);
const lockedIds = computed(
  () =>
    new Set(
      state.value?.stages.filter((item) => item.state === "accepted").map((item) => item.id) ?? [],
    ),
);
const editable = computed(
  () =>
    operator.canMutate && !loading.value && !submitting.value && current.value && !preview.value,
);
function agentLabel(id: string) {
  const plan = state.value?.plan;
  const agent = plan?.agents.find((item) => item.id === id);
  return t("teams.revision.agentLabel", {
    role:
      plan?.roles.find((item) => item.id === agent?.role_id)?.name ??
      t("teams.revision.agentFallback"),
    index: (plan?.agents.findIndex((item) => item.id === id) ?? -1) + 1,
  });
}
function start() {
  if (!state.value?.can_revise || !operator.canMutate || loading.value) return;
  const source = state.value.plan.assignments;
  const ordered = [
    ...source.filter((item) => lockedIds.value.has(item.id)),
    ...source.filter((item) => !lockedIds.value.has(item.id)),
  ];
  draft.value = ordered.map((item) => ({
    ...item,
    acceptance: [...item.acceptance],
    depends_on: [...item.depends_on],
  }));
  criteria.value = Object.fromEntries(ordered.map((item) => [item.id, item.acceptance.join("\n")]));
  base.value = {
    revision: state.value.revision,
    boundary: state.value.boundary,
  };
  preview.value = null;
  reason.value = "";
}
function remove(id: string) {
  if (!editable.value || !draft.value || lockedIds.value.has(id)) return;
  if (!window.confirm(t("teams.revision.confirmRemoveStage"))) return;
  draft.value = draft.value
    .filter((item) => item.id !== id)
    .map((item) => ({
      ...item,
      depends_on: item.depends_on.filter((dep) => dep !== id),
    }));
  delete criteria.value[id];
}
function add() {
  if (!editable.value || !draft.value || !state.value || draft.value.length >= 32) return;
  const id = crypto.randomUUID();
  draft.value.push({
    id,
    agent_id: state.value.plan.agents[0].id,
    stage: "",
    task: "",
    acceptance: [],
    depends_on: [],
    completion_policy: "runtime_completed",
  });
  criteria.value[id] = "";
}
function previous(item: StageAssignment) {
  const items = draft.value ?? [];
  const index = items.findIndex((prior) => prior.id === item.id);
  return items
    .slice(0, index)
    .reverse()
    .find((prior) => prior.agent_id === item.agent_id)?.id;
}
function lines(id: string) {
  return (criteria.value[id] ?? "")
    .split(/\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean);
}
const valid = computed(
  () =>
    editable.value &&
    !!draft.value &&
    !!state.value &&
    Boolean(reason.value.trim()) &&
    reason.value.trim().length <= 2000 &&
    state.value.plan.agents.every((agent) =>
      draft.value!.some((item) => item.agent_id === agent.id),
    ) &&
    draft.value.every(
      (item, i) =>
        Boolean(item.stage.trim() && item.task.trim()) &&
        item.stage.trim().length <= 100 &&
        item.task.trim().length <= 8000 &&
        lines(item.id).length > 0 &&
        lines(item.id).length <= 12 &&
        lines(item.id).every((line) => line.length <= 1000) &&
        item.depends_on.every((dep) => draft.value!.slice(0, i).some((prior) => prior.id === dep)),
    ),
);
function review() {
  if (!valid.value || !draft.value || !base.value) return;
  const assignments = draft.value.map((item) => {
    if (lockedIds.value.has(item.id))
      return {
        ...item,
        acceptance: [...item.acceptance],
        depends_on: [...item.depends_on],
      };
    const prev = previous(item);
    return {
      ...item,
      stage: item.stage.trim(),
      task: item.task.trim(),
      acceptance: lines(item.id),
      depends_on: [...new Set([...item.depends_on, ...(prev ? [prev] : [])])],
    };
  });
  preview.value = {
    id: crypto.randomUUID(),
    expected_revision: base.value.revision,
    boundary: base.value.boundary,
    reason: reason.value.trim(),
    assignments,
  };
}
async function control(action: "hold" | "resume") {
  if (!state.value || !operator.canMutate || loading.value || submitting.value) return;
  if (action === "resume" && !state.value.can_resume) return;
  if (
    !window.confirm(
      action === "hold" ? t("teams.revision.confirmHold") : t("teams.revision.confirmResume"),
    )
  )
    return;
  submitting.value = true;
  try {
    const value = await operator.mutate<RevisionState>(
      path + "/control",
      { action, expected_revision: state.value.revision },
      action === "hold"
        ? t("teams.revision.dispatchHeldNotice")
        : t("teams.revision.dispatchResumedNotice"),
      t("teams.revision.workflowRef", { id: props.workflow }),
    );
    if (value) {
      clearDraft();
      state.value = value;
    }
    await refresh();
  } finally {
    submitting.value = false;
  }
}
async function apply() {
  if (!current.value || !preview.value || !operator.canMutate || loading.value || submitting.value)
    return;
  if (!window.confirm(t("teams.revision.confirmAuthorize"))) return;
  submitting.value = true;
  try {
    const value = await operator.mutate<RevisionState>(
      path,
      preview.value,
      t("teams.revision.revisionAuthorized"),
      t("teams.revision.revisionRef", { id: preview.value.id }),
    );
    if (value) {
      clearDraft();
      state.value = value;
    }
    await refresh();
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <section
    class="rounded-lg border border-line p-3 mb-4 grid gap-3 min-w-0"
    data-testid="revision-panel"
  >
    <div class="flex flex-wrap gap-2 justify-between items-center">
      <div>
        <h3 class="section-title">{{ $t("teams.revision.title") }}</h3>
        <p class="help">{{ $t("teams.revision.help") }}</p>
      </div>
      <button
        class="btn"
        type="button"
        data-testid="revision-toggle"
        :aria-expanded="open"
        @click="open = !open"
      >
        {{ open ? $t("common.close") : $t("teams.revision.openRevision") }}
      </button>
    </div>
    <template v-if="open">
      <div class="flex flex-wrap gap-2 justify-end">
        <button
          class="btn"
          data-testid="revision-refresh"
          :disabled="loading || submitting"
          @click="refresh"
        >
          {{ $t("common.refresh") }}
        </button>
      </div>
      <p v-if="error" data-testid="revision-error" class="error" role="alert">
        {{ error }}
      </p>
      <template v-if="state">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <b>{{ $t("teams.revision.revisionHeading", { revision: state.revision }) }}</b>
          <p class="help" data-testid="revision-hold-state">
            {{
              state.held ? $t("teams.revision.dispatchHeld") : $t("teams.revision.dispatchEnabled")
            }}
          </p>
        </div>
        <button
          v-if="!state.held"
          type="button"
          class="btn"
          data-testid="revision-hold"
          :disabled="!operator.canMutate || loading || submitting"
          @click="control('hold')"
        >
          {{ $t("teams.revision.holdDispatches") }}
        </button>
        <button
          v-else
          type="button"
          class="btn btn-primary"
          data-testid="revision-resume"
          :disabled="!state.can_resume || !operator.canMutate || loading || submitting"
          @click="control('resume')"
        >
          {{ $t("teams.revision.resumeAuthorized") }}
        </button>
        <div class="grid gap-2">
          <article
            v-for="item in state.stages"
            :key="item.id"
            data-testid="revision-source"
            class="rounded-md border border-line p-2 min-w-0"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <b>{{
                state.plan.assignments.find((stage) => stage.id === item.id)?.stage
              }}</b><StatusPill
                :state="
                  item.state === 'accepted' &&
                  state.plan.assignments.find((stage) => stage.id === item.id)
                    ?.completion_policy === 'runtime_completed'
                    ? 'completed'
                    : item.state
                "
              />
            </div>
            <pre v-if="item.evidence" data-testid="revision-evidence" class="mt-2">{{
              item.evidence
            }}</pre>
          </article>
        </div>
        <details>
          <summary data-testid="revision-history-open" class="cursor-pointer font-medium">
            {{ $t("teams.revision.authorizationHistory") }}
          </summary>
          <div class="grid gap-2 mt-2">
            <label class="field"
              >{{ $t("teams.revision.immutableVersion")
              }}<select data-testid="revision-history-select" v-model="historyVersion">
                <option :value="null">{{ $t("teams.revision.selectRevision") }}</option>
                <option
                  v-for="entry in state.history"
                  :key="entry.revision"
                  :value="entry.revision"
                >
                  r{{ entry.revision }} · {{ entry.reason }}
                </option>
              </select></label
            >
            <button
              class="btn"
              data-testid="revision-history-inspect"
              :disabled="historyVersion === null || historyLoading || operator.status !== 'ready'"
              @click="inspectHistory"
            >
              {{ $t("teams.revision.compareWithEffective") }}
            </button>
            <p v-if="historyError" class="error" role="alert">
              {{ historyError }}
            </p>
            <div v-if="historical" data-testid="revision-history-result" class="grid gap-2">
              <p class="help">
                {{
                  $t("teams.revision.historyRange", {
                    from: historical.revision,
                    to: state.revision,
                    reason:
                      historical.request?.reason ?? $t("teams.revision.originalAuthorization"),
                  })
                }}
              </p>
              <article
                v-for="item in historyDiff"
                :key="item.id"
                :data-testid="'revision-diff-' + item.id"
                class="rounded-md border border-line p-2"
              >
                <div class="flex justify-between gap-2">
                  <b>{{ item.after?.stage ?? item.before?.stage }}</b><span
                    class="help"
                    :data-testid="'revision-change-' + item.change"
                    >{{ $t("teams.revision.change." + item.change, item.change) }}</span
                  >
                </div>
                <div class="grid sm:grid-cols-2 gap-2 mt-1">
                  <p v-if="item.before" class="help break-words">
                    {{ item.before.task }}
                  </p>
                  <p v-if="item.after" class="help break-words">
                    {{ item.after.task }}
                  </p>
                </div>
                <p v-if="item.before && item.after && item.change === 'modified'" class="help">
                  {{
                    $t("teams.revision.dependenciesCount", {
                      before: item.before.depends_on.length,
                      after: item.after.depends_on.length,
                    })
                  }}
                </p>
              </article>
              <p class="help">{{ $t("teams.revision.inspectionOnly") }}</p>
            </div>
          </div>
        </details>
        <p v-if="state.held && !state.can_revise" class="alert">
          {{ $t("teams.revision.revisionRequires") }}
        </p>
        <button
          v-if="!draft"
          class="btn"
          data-testid="revision-edit"
          :disabled="!state.can_revise || !operator.canMutate || loading || submitting"
          @click="start"
        >
          {{ $t("teams.revision.editFutureStages") }}
        </button>
        <template v-if="draft">
          <p v-if="!current" data-testid="revision-stale" class="alert">
            {{ $t("teams.revision.staleDraft") }}
          </p>
          <div class="flex gap-2 flex-wrap">
            <button
              class="btn"
              type="button"
              data-testid="revision-discard"
              :disabled="submitting"
              @click="clearDraft"
            >
              {{ $t("teams.revision.discardDraft") }}</button><button
              class="btn"
              type="button"
              data-testid="revision-add"
              :disabled="!editable || draft.length >= 32"
              @click="add"
            >
              {{ $t("teams.revision.addStage") }}
            </button>
          </div>
          <fieldset :disabled="!editable" class="grid gap-3 min-w-0">
            <article
              v-for="(item, index) in draft"
              :key="item.id"
              :data-testid="
                lockedIds.has(item.id) ? 'revision-locked-stage' : 'revision-future-stage'
              "
              class="rounded-md border border-line p-3 grid gap-2 min-w-0"
            >
              <template v-if="lockedIds.has(item.id)"
                ><b>{{
                  $t("teams.revision.agentStage", {
                    agent: agentLabel(item.agent_id),
                    stage: item.stage,
                  })
                }}</b>
                <p class="help">{{ $t("teams.revision.acceptedImmutable") }}</p>
                <p class="break-words">{{ item.task }}</p></template
              >
              <template v-else>
                <label class="field"
                  >{{ $t("teams.revision.completionGate")
                  }}<select
                    :value="item.completion_policy ?? 'manual'"
                    @change="
                      item.completion_policy = ($event.target as HTMLSelectElement)
                        .value as StageAssignment['completion_policy']
                    "
                    data-testid="revision-completion-policy"
                  >
                    <option value="runtime_completed">
                      {{ $t("teams.revision.runtimeCompletion") }}
                    </option>
                    <option value="manual">
                      {{ $t("teams.revision.independentOperatorReview") }}
                    </option>
                  </select></label
                >
                <label class="field"
                  >{{ $t("teams.revision.agent")
                  }}<select v-model="item.agent_id" data-testid="revision-agent">
                    <option v-for="agent in state.plan.agents" :key="agent.id" :value="agent.id">
                      {{ agentLabel(agent.id) }}
                    </option>
                  </select></label
                >
                <label class="field"
                  >{{ $t("teams.revision.stage")
                  }}<input v-model="item.stage" maxlength="100" data-testid="revision-stage"
                /></label>
                <label class="field"
                  >{{ $t("teams.revision.task")
                  }}<textarea
                    v-model="item.task"
                    maxlength="8000"
                    rows="3"
                    data-testid="revision-task"
                  />
                </label>
                <label class="field"
                  >{{ $t("teams.revision.acceptanceCriteria")
                  }}<textarea
                    v-model="criteria[item.id]"
                    maxlength="12000"
                    rows="3"
                    data-testid="revision-acceptance"
                  />
                </label>
                <label
                  v-for="prior in draft.slice(0, index)"
                  :key="prior.id"
                  class="flex gap-2 items-center text-sm"
                >
                  <input
                    v-if="previous(item) === prior.id"
                    type="checkbox"
                    checked
                    disabled
                    data-testid="revision-required-dependency"
                  /><input
                    v-else
                    v-model="item.depends_on"
                    type="checkbox"
                    :value="prior.id"
                    data-testid="revision-dependency"
                  />{{ prior.stage }}
                </label>
                <button
                  class="btn btn-danger"
                  type="button"
                  data-testid="revision-remove"
                  @click="remove(item.id)"
                >
                  {{ $t("teams.revision.removeFutureStage") }}
                </button>
              </template>
            </article>
            <label class="field"
              >{{ $t("teams.revision.reason")
              }}<textarea
                v-model="reason"
                rows="3"
                maxlength="2000"
                data-testid="revision-reason"
              />
            </label>
            <p class="help">{{ $t("teams.revision.keepStageHelp") }}</p>
            <button
              type="button"
              class="btn"
              data-testid="revision-preview"
              :disabled="!valid"
              @click="review"
            >
              {{ $t("teams.revision.reviewChanges") }}
            </button>
          </fieldset>
          <div
            v-if="preview"
            class="rounded-md border border-line p-3 grid gap-2"
            data-testid="revision-preview-panel"
          >
            <b>{{
              $t("teams.revision.proposedRevision", { revision: preview.expected_revision + 1 })
            }}</b>
            <p class="whitespace-pre-wrap break-words">{{ preview.reason }}</p>
            <p class="help">
              {{
                $t("teams.revision.totalStages", {
                  total: preview.assignments.length,
                  immutable: lockedIds.size,
                })
              }}
            </p>
            <article
              v-for="item in preview.assignments.filter((item) => !lockedIds.has(item.id))"
              :key="item.id"
              class="border border-line rounded p-2 min-w-0"
            >
              <b>{{
                $t("teams.revision.agentStage", {
                  agent: agentLabel(item.agent_id),
                  stage: item.stage,
                })
              }}</b>
              <p class="whitespace-pre-wrap break-words">{{ item.task }}</p>
              <ul class="list-disc pl-5">
                <li v-for="(criterion, i) in item.acceptance" :key="i">
                  {{ criterion }}
                </li>
              </ul>
              <p class="help">
                {{
                  $t("teams.revision.predecessorGates", {
                    count: item.depends_on.length,
                    policy:
                      item.completion_policy === "runtime_completed"
                        ? $t("teams.revision.runtimeCompletion")
                        : $t("teams.revision.independentOperatorReview"),
                  })
                }}
              </p>
            </article>
            <p class="help">
              {{
                $t("teams.revision.stagesRemoved", {
                  count: state.plan.assignments.filter(
                    (item) => !preview?.assignments.some((next) => next.id === item.id),
                  ).length,
                })
              }}
            </p>
            <div class="flex gap-2 flex-wrap">
              <button
                class="btn"
                data-testid="revision-back"
                :disabled="submitting"
                @click="preview = null"
              >
                {{ $t("common.edit") }}</button><button
                class="btn btn-primary"
                data-testid="revision-apply"
                :disabled="!current || !operator.canMutate || loading || submitting"
                @click="apply"
              >
                {{ $t("teams.revision.authorizeRevision") }}
              </button>
            </div>
          </div>
        </template>
      </template>
    </template>
  </section>
</template>
