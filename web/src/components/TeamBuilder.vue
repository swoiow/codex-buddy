<script setup lang="ts">
import { computed, ref, toRefs, watch } from "vue";
import { useI18n } from "vue-i18n";
import ModelPicker from "./ModelPicker.vue";
import { useOperatorStore } from "../stores/operator";
import { useDraftStore } from "../stores/drafts";
import { operatorBlockReason, requiredTextError, textLength } from "../domain/validation";
import { roleLabel } from "../domain/jobs";
import { roles, type Job, type Role, type Step, type TeamWorkflow } from "../types/operator";
const { t } = useI18n();
const emit = defineEmits<{ queued: [workflow: string] }>();
const operator = useOperatorStore();
const drafts = useDraftStore();
const {
  selection,
  mode,
  modeInitialized,
  objective,
  workspace,
  steps,
  ordinal,
  workspaceInitialized,
} = toRefs(drafts.team);
const selectionReady = ref(true);
const workspaces = computed(() => operator.capabilities?.workspaces ?? []);
watch(
  workspaces,
  (list) => {
    if (!workspaceInitialized.value && list.length) {
      workspace.value = list[0]!.id;
      workspaceInitialized.value = true;
    }
  },
  { immediate: true },
);
const staticRoles = computed(() =>
  roles.filter((role) => Boolean(operator.snapshot?.role_threads[role])),
);
const availableRoles = computed(() => (mode.value === "dynamic" ? [...roles] : staticRoles.value));
const maxSteps = computed(() => (mode.value === "dynamic" ? 8 : 32));
const permitted = computed(() =>
  mode.value === "dynamic"
    ? selectionReady.value &&
      operator.dynamicEnabled &&
      workspaces.value.some((item) => item.id === workspace.value)
    : staticRoles.value.length > 0,
);
function stepError(step: Step, index: number): string {
  if (!availableRoles.value.includes(step.role)) return t("teams.builder.chooseAvailableRole");
  const instructionError = requiredTextError(
    step.prompt,
    t("teams.builder.stepInstruction"),
    16000,
  );
  if (instructionError) return instructionError;
  if (textLength(promptFor(step)) > 16000) return t("teams.builder.combinedTooLong");
  return step.depends_on.every((dep) => steps.value.slice(0, index).some((item) => item.id === dep))
    ? ""
    : t("teams.builder.chooseEarlierPredecessors");
}
const blockReason = computed(() => {
  const command = operatorBlockReason(operator);
  if (command) return command;
  if (!permitted.value)
    return mode.value === "static"
      ? t("teams.builder.configureRoleBinding")
      : !selectionReady.value
        ? t("teams.builder.finishSelectingModel")
        : t("teams.builder.chooseWorkspace");
  if (!steps.value.length) return t("teams.builder.addStepOrTemplate");
  if (steps.value.length > maxSteps.value)
    return t("teams.builder.maxSteps", { max: maxSteps.value });
  for (const [index, step] of steps.value.entries()) {
    const error = stepError(step, index);
    if (error) return t("teams.builder.stepError", { index: index + 1, error });
  }
  return "";
});
const valid = computed(() => !blockReason.value);
function promptFor(step: Step) {
  return (
    (objective.value.trim() ? "Workflow objective: " + objective.value.trim() + "\n\n" : "") +
    step.prompt.trim()
  );
}
function add(role: Role = availableRoles.value[0] ?? "analyst", prompt = "", deps: string[] = []) {
  if (steps.value.length >= maxSteps.value) return;
  steps.value.push({ id: "step-" + ++ordinal.value, role, prompt, depends_on: deps });
}
function remove(index: number) {
  const removed = steps.value[index];
  if (!removed) return;
  steps.value.splice(index, 1);
  for (const step of steps.value)
    step.depends_on = step.depends_on.filter((id) => id !== removed.id);
}
function label(step: Step) {
  return t("teams.builder.stepLabel", {
    role: roleLabel(step.role),
    index: steps.value.findIndex((item) => item.id === step.id) + 1,
  });
}
function template(kind: "engineering" | "review") {
  if (steps.value.length && !window.confirm(t("teams.builder.confirmReplaceDraft"))) return;
  steps.value = [];
  if (kind === "engineering") {
    add("architect", "Define the architecture contract and acceptance criteria.");
    add("analyst", "Evaluate evidence, trade-offs and alternatives.", [steps.value[0].id]);
    add("backend", "Implement the accepted backend contract; report reproducible tests.", [
      steps.value[1].id,
    ]);
    add("frontend", "Implement the accepted interface; verify user workflows.", [
      steps.value[1].id,
    ]);
    add("auditor", "Independently review both implementations and evidence.", [
      steps.value[2].id,
      steps.value[3].id,
    ]);
  } else {
    add("analyst", "Review the architecture and constraints without changing files.");
    add("analyst", "Review operational risks and uncertainty without changing files.");
    add("auditor", "Review accepted predecessor evidence and report findings.", [
      steps.value[0].id,
      steps.value[1].id,
    ]);
  }
}
// Auto-default to independent threads only until the operator chooses a
// mode explicitly. Background polling replaces the snapshot every tick,
// which re-fires this watcher; without the guard it kept overriding an
// explicit Configured-roles selection and reflowing the page.
watch(
  [staticRoles, () => operator.dynamicEnabled],
  () => {
    if (modeInitialized.value) return;
    if (!steps.value.length && !staticRoles.value.length && operator.dynamicEnabled) {
      mode.value = "dynamic";
      modeInitialized.value = true;
    }
  },
  { immediate: true },
);
function chooseMode(next: "static" | "dynamic") {
  mode.value = next;
  modeInitialized.value = true;
}
async function submit() {
  if (!valid.value) return;
  if (!window.confirm(t("teams.builder.confirmAuthorize", { count: steps.value.length }))) return;
  const id = crypto.randomUUID();
  const epoch = drafts.epoch;
  const submittedDraft = JSON.stringify(drafts.team);
  const manifest = {
    id,
    ...(mode.value === "dynamic"
      ? {
          workspace_id: workspace.value,
          ...(selection.value ? { selection: selection.value } : {}),
        }
      : {}),
    steps: steps.value.map((step) => ({
      ...step,
      prompt: promptFor(step),
      depends_on: [...step.depends_on],
    })),
  };
  const result = await operator.mutate<{ jobs: Job[] } | TeamWorkflow>(
    mode.value === "dynamic" ? "teams/dynamic" : "teams",
    manifest,
    mode.value === "dynamic"
      ? t("teams.builder.workflowPreparationQueued")
      : t("teams.builder.teamQueued"),
    t("teams.builder.workflowRef", { id }),
  );
  if (result && drafts.epoch === epoch) {
    if (JSON.stringify(drafts.team) === submittedDraft) {
      steps.value = [];
      objective.value = "";
    }
    emit("queued", id);
  }
}
</script>
<template>
  <div class="grid gap-5 xl:grid-cols-[minmax(0,1.4fr)_minmax(280px,1fr)]">
    <section data-testid="team-builder" class="panel grid gap-4">
      <div>
        <h2 class="title">{{ $t("teams.builder.title") }}</h2>
        <p class="help mt-1">{{ $t("teams.builder.help") }}</p>
      </div>
      <form class="grid gap-4" @submit.prevent="submit">
        <fieldset :disabled="!operator.canMutate" class="grid gap-4 min-w-0">
          <div
            class="grid gap-2 sm:grid-cols-2"
            role="group"
            :aria-label="$t('teams.builder.teamMode')"
          >
            <button
              type="button"
              class="btn"
              :class="mode === 'static' ? 'border-accent text-accent' : ''"
              :aria-pressed="mode === 'static'"
              data-testid="team-mode-static"
              @click="chooseMode('static')"
            >
              {{ $t("teams.builder.configuredRoles") }}
            </button>
            <button
              type="button"
              class="btn"
              :class="mode === 'dynamic' ? 'border-accent text-accent' : ''"
              :aria-pressed="mode === 'dynamic'"
              :disabled="!operator.dynamicEnabled"
              data-testid="team-mode-dynamic"
              @click="chooseMode('dynamic')"
            >
              {{ $t("teams.builder.independentThreads") }}
            </button>
          </div>
          <p v-if="!permitted" class="alert">{{ $t("teams.builder.noRoleBindings") }}</p>
          <template v-if="mode === 'dynamic'"
            ><label class="field"
              >{{ $t("teams.builder.workspace")
              }}<select
                data-testid="team-workspace-select"
                :aria-label="$t('teams.builder.workspace')"
                v-model="workspace"
                required
              >
                <option value="">{{ $t("teams.builder.selectWorkspace") }}</option>
                <option
                  v-if="workspace && !workspaces.some((item) => item.id === workspace)"
                  :value="workspace"
                  disabled
                >
                  {{ $t("teams.builder.previousWorkspaceUnavailable") }}
                </option>
                <option v-for="item in workspaces" :key="item.id" :value="item.id">
                  {{ item.label }}
                </option>
              </select></label
            ><ModelPicker
              v-if="operator.capabilities?.features.model_selection || selection"
              v-model="selection"
              v-model:ready="selectionReady"
            />
            <p class="alert">{{ $t("teams.builder.dynamicAlert") }}</p></template
          >
          <label class="field"
            >{{ $t("teams.builder.sharedObjective")
            }}<textarea
              data-testid="team-objective"
              v-model="objective"
              rows="3"
              maxlength="8000"
              :placeholder="$t('teams.builder.objectivePlaceholder')"
            ></textarea>
          </label>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="section-title">
              {{ $t("teams.builder.stepsCount", { count: steps.length, max: maxSteps }) }}
            </h3>
            <div class="flex flex-wrap gap-2">
              <button
                type="button"
                class="btn text-xs"
                :disabled="
                  !['architect', 'analyst', 'backend', 'frontend', 'auditor'].every((r) =>
                    availableRoles.includes(r as Role),
                  )
                "
                data-testid="team-template-engineering"
                @click="template('engineering')"
              >
                {{ $t("teams.builder.fiveRoleTemplate") }}
              </button>
              <button
                type="button"
                class="btn text-xs"
                :disabled="
                  !availableRoles.includes('analyst') || !availableRoles.includes('auditor')
                "
                data-testid="team-template-review"
                @click="template('review')"
              >
                {{ $t("teams.builder.parallelReviewTemplate") }}
              </button>
            </div>
          </div>
          <div v-if="!steps.length" class="empty">{{ $t("teams.builder.emptySteps") }}</div>
          <article
            data-testid="team-step"
            v-for="(step, index) in steps"
            :key="step.id"
            class="rounded-lg border border-line p-3 grid gap-3"
          >
            <div class="flex items-center justify-between gap-3">
              <span class="font-semibold">{{
                $t("teams.builder.step", { index: index + 1 })
              }}</span><button
                type="button"
                class="btn btn-danger text-xs"
                :aria-label="$t('teams.builder.removeStep', { index: index + 1 })"
                data-testid="remove-step"
                @click="remove(index)"
              >
                {{ $t("common.remove") }}
              </button>
            </div>
            <label class="field"
              >{{ $t("teams.builder.role")
              }}<select v-model="step.role">
                <option v-if="!availableRoles.includes(step.role)" :value="step.role" disabled>
                  {{ $t("teams.builder.roleNotConfigured", { role: roleLabel(step.role) }) }}
                </option>
                <option v-for="r in availableRoles" :key="r" :value="r">
                  {{ roleLabel(r) }}
                </option>
              </select></label
            >
            <label class="field"
              >{{ $t("teams.builder.stepInstruction")
              }}<textarea
                v-model="step.prompt"
                rows="3"
                maxlength="16000"
                required
                :aria-invalid="Boolean(stepError(step, index))"
                :aria-describedby="'team-step-error-' + step.id"
              ></textarea>
            </label>
            <p
              v-if="stepError(step, index)"
              :id="'team-step-error-' + step.id"
              class="help text-red-700"
              data-testid="team-step-error"
            >
              {{ stepError(step, index) }}
            </p>
            <p class="help" data-testid="team-step-budget">
              {{ $t("teams.builder.combinedCharacters", { count: textLength(promptFor(step)) }) }}
            </p>
            <div>
              <p class="section-title mb-2">{{ $t("teams.builder.waitForAcceptedSteps") }}</p>
              <p v-if="index === 0" class="help">{{ $t("teams.builder.noPredecessors") }}</p>
              <label
                v-for="prior in steps.slice(0, index)"
                :key="prior.id"
                class="flex gap-2 items-center mb-2 text-sm"
                ><input v-model="step.depends_on" type="checkbox" :value="prior.id" />{{
                  label(prior)
                }}</label
              >
            </div>
          </article>
          <button
            type="button"
            class="btn w-full"
            :disabled="!availableRoles.length || steps.length >= maxSteps"
            data-testid="add-step"
            @click="add()"
          >
            {{ $t("teams.builder.addStep") }}
          </button>
          <button
            data-testid="queue-team"
            type="submit"
            class="btn btn-primary w-full"
            :disabled="!valid"
          >
            {{
              operator.busy
                ? $t("teams.builder.submitting")
                : $t("teams.builder.authorizeAndQueueTeam")
            }}
          </button>
        </fieldset>
        <p v-if="blockReason" class="help" role="status" data-testid="team-validation">
          {{ blockReason }}
        </p>
      </form>
    </section>
    <aside class="panel self-start">
      <h2 class="title">{{ $t("teams.builder.executionPlan") }}</h2>
      <p class="help mt-1 mb-4">{{ $t("teams.builder.executionPlanHelp") }}</p>
      <div v-if="!steps.length" class="empty">{{ $t("teams.builder.planEmpty") }}</div>
      <div v-for="(step, index) in steps" :key="step.id" class="mb-3 rounded-lg bg-canvas p-3">
        <p class="font-semibold">
          {{ $t("teams.builder.planStep", { index: index + 1, role: roleLabel(step.role) }) }}
        </p>
        <p class="help mt-1 break-words">
          {{ step.prompt || $t("teams.builder.instructionRequired") }}
        </p>
        <p class="mt-2 text-xs font-medium text-accent">
          {{
            step.depends_on.length
              ? $t("teams.builder.waitFor", {
                  steps: step.depends_on
                    .map((id) => label(steps.find((s) => s.id === id)!))
                    .join(", "),
                })
              : $t("teams.builder.independentRoot")
          }}
        </p>
      </div>
      <p class="help mt-4">{{ $t("teams.builder.noSummaryHelp") }}</p>
    </aside>
  </div>
</template>
