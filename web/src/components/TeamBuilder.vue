<script setup lang="ts">
import { computed, ref, toRefs, watch } from "vue";
import ModelPicker from "./ModelPicker.vue";
import { useOperatorStore } from "../stores/operator";
import { useDraftStore } from "../stores/drafts";
import { operatorBlockReason, requiredTextError, textLength } from "../domain/validation";
import { roleLabel } from "../domain/jobs";
import { roles, type Job, type Role, type Step, type TeamWorkflow } from "../types/operator";
const emit = defineEmits<{ queued: [workflow: string] }>();
const operator = useOperatorStore();
const drafts = useDraftStore();
const { selection, mode, objective, workspace, steps, ordinal, workspaceInitialized } = toRefs(
  drafts.team,
);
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
  if (!availableRoles.value.includes(step.role)) return "Choose an available role for this step.";
  const instructionError = requiredTextError(step.prompt, "Step instruction", 16000);
  if (instructionError) return instructionError;
  if (textLength(promptFor(step)) > 16000)
    return "The shared objective and step instruction together exceed 16000 characters. Shorten either field.";
  return step.depends_on.every((dep) => steps.value.slice(0, index).some((item) => item.id === dep))
    ? ""
    : "Choose predecessors from earlier steps.";
}
const blockReason = computed(() => {
  const command = operatorBlockReason(operator);
  if (command) return command;
  if (!permitted.value)
    return mode.value === "static"
      ? "Configure a role binding or choose independent threads before submitting."
      : !selectionReady.value
        ? "Finish selecting an available model before submitting."
        : "Choose an available authorized workspace for independent threads.";
  if (!steps.value.length) return "Add a step or choose a template.";
  if (steps.value.length > maxSteps.value)
    return "This mode allows at most " + maxSteps.value + " steps.";
  for (const [index, step] of steps.value.entries()) {
    const error = stepError(step, index);
    if (error) return "Step " + (index + 1) + ": " + error;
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
  return roleLabel[step.role] + " · " + (steps.value.findIndex((item) => item.id === step.id) + 1);
}
function template(kind: "engineering" | "review") {
  if (steps.value.length && !window.confirm("Replace the current workflow draft?")) return;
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
watch(
  [staticRoles, () => operator.dynamicEnabled],
  () => {
    if (!steps.value.length && !staticRoles.value.length && operator.dynamicEnabled)
      mode.value = "dynamic";
  },
  { immediate: true },
);
async function submit() {
  if (!valid.value) return;
  if (
    !window.confirm(
      "Authorize these " +
        steps.value.length +
        " workflow steps? Every dependency requires accepted predecessor evidence.",
    )
  )
    return;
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
    mode.value === "dynamic" ? "Workflow preparation queued." : "Team queued.",
    "Workflow " + id,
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
        <h2 class="title">Build a team</h2>
        <p class="help mt-1">
          Compose role-specific steps and explicit dependencies. No JSON or thread IDs required.
        </p>
      </div>
      <form class="grid gap-4" @submit.prevent="submit">
        <fieldset :disabled="!operator.canMutate" class="grid gap-4 min-w-0">
          <div class="grid gap-2 sm:grid-cols-2" role="group" aria-label="Team mode">
            <button
              type="button"
              class="btn"
              :class="mode === 'static' ? 'border-accent text-accent' : ''"
              :aria-pressed="mode === 'static'"
              data-testid="team-mode-static"
              @click="mode = 'static'"
            >
              Configured roles
            </button>
            <button
              type="button"
              class="btn"
              :class="mode === 'dynamic' ? 'border-accent text-accent' : ''"
              :aria-pressed="mode === 'dynamic'"
              :disabled="!operator.dynamicEnabled"
              data-testid="team-mode-dynamic"
              @click="mode = 'dynamic'"
            >
              Independent read-only threads
            </button>
          </div>
          <p v-if="!permitted" class="alert">
            No role bindings configured. Configure role_threads, or enable a local dynamic workspace
            on the backend.
          </p>
          <template v-if="mode === 'dynamic'"
            ><label class="field"
              >Workspace<select
                data-testid="team-workspace-select"
                aria-label="Workspace"
                v-model="workspace"
                required
              >
                <option value="">Select workspace</option>
                <option
                  v-if="workspace && !workspaces.some((item) => item.id === workspace)"
                  :value="workspace"
                  disabled
                >
                  Previous workspace unavailable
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
            <p class="alert">
              Each step gets a dedicated read-only Codex thread. External tools are not covered by
              this sandbox. Workspace and policy are controlled by the server.
            </p></template
          >
          <label class="field"
            >Shared objective (optional)<textarea
              data-testid="team-objective"
              v-model="objective"
              rows="3"
              maxlength="8000"
              placeholder="What should the team achieve?"
            ></textarea>
          </label>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="section-title">Steps · {{ steps.length }} / {{ maxSteps }}</h3>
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
                Five-role template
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
                Parallel review template
              </button>
            </div>
          </div>
          <div v-if="!steps.length" class="empty">Add a step or select a template.</div>
          <article
            data-testid="team-step"
            v-for="(step, index) in steps"
            :key="step.id"
            class="rounded-lg border border-line p-3 grid gap-3"
          >
            <div class="flex items-center justify-between gap-3">
              <span class="font-semibold">Step {{ index + 1 }}</span
              ><button
                type="button"
                class="btn btn-danger text-xs"
                :aria-label="'Remove step ' + (index + 1)"
                data-testid="remove-step"
                @click="remove(index)"
              >
                Remove
              </button>
            </div>
            <label class="field"
              >Role<select v-model="step.role">
                <option v-if="!availableRoles.includes(step.role)" :value="step.role" disabled>
                  {{ roleLabel[step.role] }} (not configured)
                </option>
                <option v-for="r in availableRoles" :key="r" :value="r">
                  {{ roleLabel[r] }}
                </option>
              </select></label
            >
            <label class="field"
              >Step instruction<textarea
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
              {{ textLength(promptFor(step)) }} / 16000 combined characters
            </p>
            <div>
              <p class="section-title mb-2">Wait for accepted steps</p>
              <p v-if="index === 0" class="help">No predecessors; eligible independently.</p>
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
            + Add step
          </button>
          <button
            data-testid="queue-team"
            type="submit"
            class="btn btn-primary w-full"
            :disabled="!valid"
          >
            {{ operator.busy ? "Submitting…" : "Authorize and queue team" }}
          </button>
        </fieldset>
        <p v-if="blockReason" class="help" role="status" data-testid="team-validation">
          {{ blockReason }}
        </p>
      </form>
    </section>
    <aside class="panel self-start">
      <h2 class="title">Execution plan</h2>
      <p class="help mt-1 mb-4">
        Independent roots may run concurrently. A join waits for all selected predecessors to be
        accepted.
      </p>
      <div v-if="!steps.length" class="empty">Your plan will appear here.</div>
      <div v-for="(step, index) in steps" :key="step.id" class="mb-3 rounded-lg bg-canvas p-3">
        <p class="font-semibold">{{ index + 1 }}. {{ roleLabel[step.role] }}</p>
        <p class="help mt-1 break-words">
          {{ step.prompt || "Instruction required" }}
        </p>
        <p class="mt-2 text-xs font-medium text-accent">
          {{
            step.depends_on.length
              ? "Wait for " +
                step.depends_on.map((id) => label(steps.find((s) => s.id === id)!)).join(", ")
              : "Independent root"
          }}
        </p>
      </div>
      <p class="help mt-4">
        No automatic summary or model/provider override is implied. Add an explicit auditor step
        when independent review is required.
      </p>
    </aside>
  </div>
</template>
