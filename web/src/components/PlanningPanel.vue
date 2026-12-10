<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { useOperatorStore } from "../stores/operator";
import { describeError } from "../api/client";
import type { PlanningRequest, PlanningResult, ProfileMeta, TeamContent } from "../types/operator";

const props = defineProps<{
  workspace: string;
  objective: string;
  library: ProfileMeta[];
  disabled: boolean;
}>();
const emit = defineEmits<{ import: [content: TeamContent]; inspect: [id: string] }>();
const operator = useOperatorStore();
const session = ref("");
const maxAgents = ref(3),
  maxStages = ref(8);
const refs = ref<string[]>([]);
const requests = ref<PlanningRequest[]>([]);
const selected = ref("");
const result = ref<PlanningResult | null>(null);
const error = ref("");
const loading = ref(false);
const submitting = ref(false);
let read: AbortController | undefined;
let mounted = true;
let authorityEpoch = 0;
const canRead = computed(
  () =>
    operator.status === "ready" &&
    operator.capabilities?.features.ai_planning === true &&
    operator.snapshot?.capture_text === true,
);
const targets = computed(() =>
  operator.sessions.filter(
    (item) =>
      item.available && item.can_pause && item.thread_id && item.workspace_id === props.workspace,
  ),
);
const matches = computed(() =>
  requests.value.filter(
    (item) => item.workspace_id === props.workspace && item.objective === props.objective.trim(),
  ),
);
const canStart = computed(
  () =>
    !props.disabled &&
    !loading.value &&
    !submitting.value &&
    operator.canMutate &&
    operator.capabilities?.features.ai_planning === true &&
    operator.snapshot?.capture_text === true &&
    targets.value.some((item) => item.thread_id === session.value) &&
    Boolean(props.objective.trim()) &&
    props.objective.trim().length <= 8000 &&
    Number.isInteger(maxAgents.value) &&
    maxAgents.value >= 1 &&
    maxAgents.value <= 8 &&
    Number.isInteger(maxStages.value) &&
    maxStages.value >= 1 &&
    maxStages.value <= 32 &&
    refs.value.length <= 2,
);
const canImport = computed(
  () =>
    !props.disabled &&
    !loading.value &&
    operator.canMutate &&
    operator.capabilities?.features.ai_planning === true &&
    operator.snapshot?.capture_text === true &&
    result.value?.state === "proposed" &&
    result.value.request.workspace_id === props.workspace &&
    result.value.request.objective === props.objective.trim(),
);
/** A proposal exists but the draft context moved on after generation. */
const proposalStale = computed(
  () =>
    result.value?.state === "proposed" &&
    (result.value.request.workspace_id !== props.workspace ||
      result.value.request.objective !== props.objective.trim()),
);
const terminal = computed(() =>
  ["invalid", "unavailable", "uncertain", "failed", "cancelled"].includes(
    result.value?.state ?? "",
  ),
);
const inProgress = computed(() =>
  ["queued", "running", "dispatching", "projecting"].includes(result.value?.state ?? ""),
);
function stop() {
  read?.abort();
  read = undefined;
}
async function refresh() {
  if (!canRead.value) return;
  stop();
  const controller = new AbortController();
  read = controller;
  loading.value = true;
  error.value = "";
  const id = selected.value;
  try {
    const list = await operator.readPlanning<{ requests: PlanningRequest[] }>(
      undefined,
      controller.signal,
    );
    if (read !== controller) return;
    requests.value = list?.requests ?? [];
    if (id) {
      const value = await operator.readPlanning<PlanningResult>(id, controller.signal);
      if (read !== controller) return;
      result.value = value?.request.id === id ? value : null;
    } else if (result.value?.state !== "proposed") result.value = null;
  } catch (cause) {
    if (read === controller) {
      result.value = null;
      error.value = describeError(cause);
    }
  } finally {
    if (read === controller) {
      loading.value = false;
      read = undefined;
    }
  }
}
watch(selected, (value) => {
  // Deselecting (e.g. after an objective edit) keeps a generated proposal so
  // the stale warning can surface; picking another request replaces it.
  if (value || result.value?.state !== "proposed") result.value = null;
  void refresh();
});
watch(
  canRead,
  (allowed) => {
    if (allowed) void refresh();
    else {
      authorityEpoch++;
      stop();
      loading.value = false;
      selected.value = "";
      requests.value = [];
      result.value = null;
      error.value = "";
    }
  },
  { immediate: true, flush: "sync" },
);
watch(
  () => [props.workspace, props.objective],
  () => {
    selected.value = "";
    // Keep a generated proposal so the stale warning can explain the mismatch
    // instead of silently dropping it; canImport already rejects the import.
    if (result.value?.state !== "proposed") result.value = null;
  },
);
watch(
  () => props.workspace,
  () => {
    session.value = "";
  },
);
function referenceKey(item: ProfileMeta) {
  return item.id + ":" + item.revision;
}
watch(
  () => props.library,
  (items) => {
    refs.value = refs.value.filter((key) => items.some((item) => referenceKey(item) === key));
  },
);
const jobState = computed(() => operator.jobs.find((job) => job.id === selected.value)?.state);
watch(jobState, () => {
  if (selected.value && operator.status === "ready" && !submitting.value) void refresh();
});
onUnmounted(() => {
  mounted = false;
  stop();
});
async function generate() {
  if (!canStart.value) return;
  if (
    !window.confirm(
      "Run one planning turn on this existing read-only thread? The selected profile contents and task objective will be sent to its model. No team will be started.",
    )
  )
    return;
  const body: PlanningRequest = {
    id: crypto.randomUUID(),
    session: session.value,
    workspace_id: props.workspace,
    objective: props.objective.trim(),
    max_agents: maxAgents.value,
    max_stages: maxStages.value,
    profiles: refs.value.map((key) => {
      const p = props.library.find((item) => referenceKey(item) === key)!;
      return { id: p.id, revision: p.revision };
    }),
  };
  const epoch = authorityEpoch;
  submitting.value = true;
  try {
    const value = await operator.mutate<PlanningResult>(
      "planning",
      body,
      "Planning turn queued.",
      "Planning " + body.id,
    );
    if (!mounted || !canRead.value || epoch !== authorityEpoch) return;
    if (value) {
      selected.value = value.request.id;
      result.value = value;
      await refresh();
    } else await refresh();
  } finally {
    submitting.value = false;
  }
}
function importProposal() {
  if (!canImport.value || !result.value?.proposal) return;
  const { roles, agents, assignments } = result.value.proposal;
  emit("import", { roles, agents, assignments });
}
</script>

<template>
  <section
    class="rounded-lg border border-line p-3 grid gap-3 min-w-0"
    data-testid="planning-panel"
  >
    <div>
      <h4 class="section-title">AI planning · optional</h4>
      <p class="help">
        Generate an editable proposal, not an execution command. Use a ready reusable read-only
        thread in this workspace with text capture enabled.
      </p>
    </div>
    <label class="field"
      >Planner thread<select v-model="session" data-testid="planner-thread">
        <option value="">Select idle reusable thread</option>
        <option v-for="item in targets" :key="item.id" :value="item.thread_id">
          {{ item.name }}
        </option>
      </select></label
    >
    <p v-if="!targets.length" class="alert">
      Create or resume an idle reusable thread from Conversations in this workspace.
    </p>
    <div class="grid grid-cols-2 gap-2">
      <label class="field"
        >Max agents<input
          type="number"
          min="1"
          max="8"
          v-model.number="maxAgents"
          data-testid="planner-agent-budget" /></label
      ><label class="field"
        >Max stages<input
          type="number"
          min="1"
          max="32"
          v-model.number="maxStages"
          data-testid="planner-stage-budget"
      /></label>
    </div>
    <div v-if="library.length" class="grid gap-1">
      <p class="help">Optional reference assets (up to two exact revisions)</p>
      <label v-for="item in library" :key="item.id" class="flex gap-2 items-start text-sm"
        ><input
          type="checkbox"
          :value="referenceKey(item)"
          v-model="refs"
          :disabled="refs.length >= 2 && !refs.includes(referenceKey(item))"
          data-testid="planner-profile"
        />{{ item.name }} · r{{ item.revision }}</label
      >
    </div>
    <button
      class="btn"
      type="button"
      data-testid="planner-generate"
      :disabled="!canStart"
      @click="generate"
    >
      {{ submitting ? "Queuing planning turn…" : "Generate proposal" }}
    </button>
    <ol class="help grid gap-1" data-testid="planner-steps">
      <li>1 · Generate a proposal from the objective above.</li>
      <li>2 · Import it into the draft and adjust roles and stages.</li>
      <li>3 · Choose a failure policy, then Review execution plan.</li>
    </ol>
    <div class="flex gap-2 items-end">
      <label class="field flex-1 min-w-0"
        >Prior requests<select data-testid="planner-request" v-model="selected">
          <option value="">Select request for this objective</option>
          <option v-for="item in matches" :key="item.id" :value="item.id">
            {{ item.id.slice(0, 8) }} · {{ item.max_agents }} agents max
          </option>
        </select></label
      ><button
        class="btn"
        type="button"
        data-testid="planner-refresh"
        :disabled="loading || submitting"
        @click="refresh"
      >
        Refresh
      </button>
    </div>
    <p
      v-if="requests.length && !matches.length"
      class="help"
      data-testid="planner-requests-other-objective"
    >
      Prior planning requests exist for other objectives. They are listed here when the task
      objective matches exactly.
    </p>
    <p v-if="error" role="alert" class="error" data-testid="planner-error">
      {{ error }}
    </p>
    <div v-if="canRead && result" class="grid gap-2" data-testid="planner-result">
      <p class="help">Planning status: {{ result.state }}</p>
      <div v-if="terminal" class="alert grid gap-2">
        <p>
          No usable proposal. Inspect the planning task in Tasks; do not retry uncertain delivery
          blindly.
        </p>
        <button
          type="button"
          class="btn justify-self-start"
          data-testid="planner-inspect"
          @click="emit('inspect', result.request.id)"
        >
          Inspect planning task
        </button>
      </div>
      <p v-if="inProgress" class="help" data-testid="planner-progress">
        The planning turn is still working. This panel updates automatically when the planning task
        changes state; Refresh forces a check.
      </p>
      <p v-if="proposalStale" class="alert" data-testid="planner-proposal-stale">
        The task objective or workspace changed after this proposal was generated, so it no longer
        matches the draft. Restore the original objective to import it, or generate a new proposal.
      </p>
      <template v-if="result.proposal">
        <div data-testid="planner-proposal" class="grid gap-2">
          <p class="whitespace-pre-wrap break-words">
            {{ result.proposal.rationale }}
          </p>
          <p class="help">
            {{ result.proposal.agents.length }} agents ·
            {{ result.proposal.assignments.length }} stages
          </p>
          <article
            v-for="item in result.proposal.assignments"
            :key="item.id"
            class="border border-line rounded-md p-2 min-w-0"
          >
            <b
              >{{
                result.proposal.roles.find(
                  (role) =>
                    role.id ===
                    result?.proposal?.agents.find((agent) => agent.id === item.agent_id)?.role_id,
                )?.name
              }}
              · {{ item.stage }}</b
            >
            <p class="help break-words">{{ item.task }}</p>
          </article>
          <button
            type="button"
            class="btn btn-primary"
            data-testid="planner-import"
            :disabled="!canImport"
            @click="importProposal"
          >
            Import editable proposal
          </button>
        </div>
      </template>
    </div>
  </section>
</template>
