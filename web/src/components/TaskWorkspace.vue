<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useOperatorStore } from "../stores/operator";
import {
  displayJobState,
  formatTime,
  jobRoleLabel,
  shortId,
  stateOf,
  titleOf,
} from "../domain/jobs";
import type { Job, TeamWorkflow } from "../types/operator";
import StatusPill from "./StatusPill.vue";
import PermissionProvenance from "./PermissionProvenance.vue";
import TaskDetail from "./TaskDetail.vue";
import WorkflowReport from "./WorkflowReport.vue";
import RevisionPanel from "./RevisionPanel.vue";
const props = defineProps<{ selected: string }>();
const emit = defineEmits<{ select: [id: string]; approvals: [] }>();
const { t, te } = useI18n();
const operator = useOperatorStore();
const filter = ref("All");
const search = ref("");
const selectedJob = ref("");
interface Group {
  id: string;
  jobs: Job[];
  preparation?: TeamWorkflow;
  title: string;
  state: string;
}
const groups = computed<Group[]>(() => {
  const map = new Map<string, Group>();
  for (const job of operator.jobs) {
    const id = job.workflow || job.id;
    if (!map.has(id))
      map.set(id, {
        id,
        jobs: [],
        title: job.workflow ? t("tasks.workspace.teamTitle", { id: shortId(id) }) : titleOf(job),
        state: job.state,
      });
    map.get(id)!.jobs.push(job);
  }
  for (const prep of operator.workflows) {
    if (!map.has(prep.id))
      map.set(prep.id, {
        id: prep.id,
        jobs: [],
        title: t("tasks.workspace.teamTitle", { id: shortId(prep.id) }),
        state: prep.state,
      });
    map.get(prep.id)!.preparation = prep;
  }
  return [...map.values()].map((group) => ({
    ...group,
    state: group.jobs.length ? stateOf(group.jobs) : group.state,
  }));
});
const filtered = computed(() =>
  groups.value.filter((group) => {
    const match =
      filter.value === "All" ||
      (filter.value === "Review"
        ? ["verifying", "uncertain"].includes(group.state)
        : filter.value === "Active"
          ? ["queued", "dispatching", "running"].includes(group.state)
          : !["queued", "dispatching", "running", "verifying", "uncertain"].includes(group.state));
    return (
      match &&
      (!search.value.trim() ||
        (group.title + " " + group.jobs.map((j) => j.prompt).join(" "))
          .toLowerCase()
          .includes(search.value.toLowerCase()))
    );
  }),
);
const group = computed(() =>
  groups.value.find(
    (group) => group.id === props.selected || group.jobs.some((job) => job.id === props.selected),
  ),
);
const job = computed(
  () => group.value?.jobs.find((j) => j.id === selectedJob.value) ?? group.value?.jobs[0],
);
watch(group, (value) => {
  if (!value?.jobs.some((j) => j.id === selectedJob.value))
    selectedJob.value = value?.jobs[0]?.id ?? "";
});
watch(
  () => props.selected,
  (id) => {
    if (group.value?.jobs.some((job) => job.id === id)) selectedJob.value = id;
  },
  { immediate: true },
);
watch(
  filtered,
  (value) => {
    if (!props.selected && value.length) emit("select", value[0].id);
  },
  { immediate: true },
);
const pendingApprovals = computed(() =>
  operator.approvals.filter((item) =>
    group.value?.jobs.some((job) => job.session === item.thread_id && job.turn === item.turn_id),
  ),
);
function statusLabel(state: string) {
  return te("status." + state) ? t("status." + state) : state;
}
function groupMeta(item: Group) {
  const base =
    item.jobs.length > 1 || item.preparation
      ? t("tasks.workspace.queuedSteps", { count: item.jobs.length })
      : item.jobs[0]
        ? t("tasks.workspace.roleTime", {
            role: jobRoleLabel(item.jobs[0]),
            time: formatTime(item.jobs[0].created),
          })
        : t("tasks.workspace.preparing");
  return (
    base +
    (item.preparation
      ? t("tasks.workspace.provisioning", { state: statusLabel(item.preparation.state) })
      : "")
  );
}
const counts = computed(() => ({
  active: operator.jobs.filter((j) => ["queued", "dispatching", "running"].includes(j.state))
    .length,
  review: operator.jobs.filter((j) => ["verifying", "uncertain"].includes(j.state)).length,
  completed: operator.jobs.filter((j) => j.state === "accepted").length,
}));
</script>
<template>
  <section class="grid gap-4 min-w-0">
    <div class="grid grid-cols-3 gap-2 sm:gap-3">
      <div
        v-for="item in [
          { label: 'tasks.workspace.active', value: counts.active },
          { label: 'tasks.workspace.needsReview', value: counts.review },
          { label: 'tasks.workspace.completionGatesMet', value: counts.completed },
        ]"
        :key="item.label"
        class="panel p-3!"
      >
        <p class="help">{{ $t(item.label) }}</p>
        <p class="mt-1 text-2xl font-semibold tabular-nums">{{ item.value }}</p>
      </div>
    </div>
    <div class="panel">
      <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
        <div>
          <h2 class="title">{{ $t("tasks.workspace.ledgerTitle") }}</h2>
          <p class="help">{{ $t("tasks.workspace.ledgerHelp") }}</p>
        </div>
        <button
          class="btn"
          :disabled="operator.busy"
          data-testid="task-refresh"
          @click="operator.refresh()"
        >
          {{ $t("common.refresh") }}
        </button>
      </div>
      <label class="sr-only" for="task-search">{{ $t("tasks.workspace.searchTasks") }}</label><input
        data-testid="task-search"
        id="task-search"
        v-model="search"
        :placeholder="$t('tasks.workspace.searchPlaceholder')"
      />
      <div class="tabs mt-2 mb-3" role="tablist" :aria-label="$t('tasks.workspace.filterLabel')">
        <button
          v-for="item in ['All', 'Active', 'Review', 'Finished']"
          :key="item"
          role="tab"
          :data-testid="'task-filter-' + item.toLowerCase()"
          class="tab"
          :aria-selected="filter === item"
          @click="filter = item"
        >
          {{
            item === "All"
              ? $t("common.all")
              : item === "Active"
                ? $t("tasks.workspace.active")
                : item === "Review"
                  ? $t("tasks.workspace.filterReview")
                  : $t("tasks.workspace.filterFinished")
          }}
        </button>
      </div>
      <div v-if="!filtered.length" class="empty">
        {{ $t("tasks.workspace.empty") }}
      </div>
      <div class="grid gap-2 max-h-76 overflow-y-auto pr-1">
        <button
          v-for="item in filtered"
          :key="item.id"
          :data-testid="'task-row-' + item.id"
          class="rounded-lg border p-3 text-left min-w-0"
          :class="
            selected === item.id ? 'border-accent bg-emerald-50/40' : 'border-line hover:bg-canvas'
          "
          :aria-pressed="selected === item.id"
          @click="emit('select', item.id)"
        >
          <div class="flex gap-2 items-start justify-between">
            <span class="font-medium line-clamp-2 break-words min-w-0">{{
              item.title
            }}</span><StatusPill :state="item.state" />
          </div>
          <p class="help mt-1">{{ groupMeta(item) }}</p>
        </button>
      </div>
    </div>
    <section v-if="group" class="panel">
      <div
        v-if="pendingApprovals.length"
        class="alert mb-3 flex flex-wrap items-center justify-between gap-2"
        data-testid="workflow-pending-approvals"
      >
        <span>{{
          $t("tasks.workspace.pendingApprovals", { count: pendingApprovals.length })
        }}</span><button
          class="btn"
          data-testid="workflow-open-approvals"
          @click="emit('approvals')"
        >
          {{ $t("tasks.workspace.openApprovalInbox") }}
        </button>
      </div>
      <template v-if="group.preparation">
        <div class="flex items-center justify-between gap-2 mb-2">
          <div>
            <h3 data-testid="thread-preparation" class="section-title">
              {{ $t("tasks.workspace.threadPreparation") }}
            </h3>
            <p v-if="group.preparation.selection?.model" class="help">
              {{ group.preparation.selection.provider || $t("tasks.workspace.runtimeDefault") }} ·
              {{ group.preparation.selection.model
              }}<template v-if="group.preparation.selection.effort">
                · {{ group.preparation.selection.effort }}</template
              >
            </p>
            <p v-if="group.preparation.workspace_id" class="help">
              {{
                operator.capabilities?.workspaces.find(
                  (w) => w.id === group?.preparation?.workspace_id,
                )?.label || group.preparation.workspace_id
              }}
            </p>
          </div>
          <StatusPill :state="group.preparation.state" />
        </div>
        <p
          v-if="group.preparation.execution_mode"
          data-testid="workflow-execution-mode"
          class="help mb-2"
        >
          {{
            $t("tasks.workspace.executionPolicy", {
              policy:
                group.preparation.execution_mode === "native"
                  ? $t("tasks.workspace.policyInherited")
                  : $t("tasks.workspace.policyRestricted"),
            })
          }}
        </p>
        <div
          v-for="thread in group.preparation.threads"
          :key="thread.step"
          class="flex flex-wrap justify-between items-center gap-2 text-xs mb-2"
        >
          <span class="break-words min-w-0"
            >{{ thread.role_name || thread.step }} ·
            {{ thread.thread_id ? shortId(thread.thread_id) : $t("tasks.workspace.notAllocated")
            }}<span v-if="thread.assignments" class="help block">{{
              $t("tasks.workspace.assignments", {
                count: thread.assignments.length,
                model: thread.selection?.model || $t("tasks.workspace.runtimeDefault"),
              })
            }}</span></span
          ><StatusPill :state="thread.recovery_error ? 'blocked' : thread.state" />
          <PermissionProvenance
            v-if="operator.status === 'ready'"
            class="basis-full"
            :thread="operator.snapshot?.threads.find((item) => item.thread_id === thread.thread_id)"
          />
          <span
            v-if="thread.recovery_error"
            :data-testid="'runtime-recovery-' + thread.step"
            class="help basis-full"
            >{{
              thread.recovery_error === "runtime_unverified"
                ? $t("tasks.workspace.recoveryUnverified")
                : thread.recovery_error === "runtime_changed"
                  ? $t("tasks.workspace.recoveryChanged")
                  : thread.recovery_error === "history_unavailable"
                    ? $t("tasks.workspace.recoveryHistoryUnavailable")
                    : $t("tasks.workspace.recoveryBindingUnavailable")
            }}</span
          >
        </div>
        <p
          v-if="group.preparation.threads.some((thread) => thread.recovery_error)"
          data-testid="runtime-recovery-blocked"
          class="alert mb-3"
        >
          {{ $t("tasks.workspace.recoveryBlocked") }}
        </p>
        <p v-if="group.preparation.state === 'uncertain'" class="alert mb-3">
          {{ $t("tasks.workspace.allocationUncertain") }}
        </p>
        <div class="border-t border-line my-3"></div>
      </template>
      <RevisionPanel
        v-if="
          operator.capabilities?.features.plan_revisions &&
          group.preparation?.plan_revision &&
          group.preparation.state === 'submitted'
        "
        :key="group.id"
        :workflow="group.id"
      />
      <WorkflowReport
        v-if="
          operator.capabilities?.features.workflow_reports &&
          (group.preparation || group.jobs.some((j) => j.workflow))
        "
        :key="group.id"
        :workflow="group.id"
      />
      <div v-if="group.jobs.length > 1" class="grid gap-2 mb-4">
        <h3 class="section-title">{{ $t("tasks.workspace.teamSteps") }}</h3>
        <button
          v-for="step in group.jobs"
          :key="step.id"
          class="flex items-center justify-between gap-2 text-left rounded-lg border p-2"
          :class="job?.id === step.id ? 'border-accent' : 'border-line'"
          :aria-pressed="job?.id === step.id"
          @click="selectedJob = step.id"
        >
          <span class="min-w-0 break-words"
            ><b>{{ jobRoleLabel(step) }}</b
            ><span class="help block line-clamp-1">{{ titleOf(step) }}</span></span
          ><StatusPill :state="displayJobState(step)" />
        </button>
      </div>
      <TaskDetail v-if="job" :key="job.id" :job="job" />
      <p v-else class="empty">{{ $t("tasks.workspace.waitingPreparation") }}</p>
    </section>
  </section>
</template>
