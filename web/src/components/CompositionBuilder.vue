<script setup lang="ts">
import { computed, onUnmounted, ref, toRefs, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useOperatorStore } from "../stores/operator";
import { useDraftStore } from "../stores/drafts";
import {
  acceptanceError,
  acceptanceLines,
  assignmentContextLength,
  operatorBlockReason,
  requiredTextError,
} from "../domain/validation";
import type { ExecutionPlan, StageAssignment, TeamWorkflow } from "../types/operator";
import ModelPicker from "./ModelPicker.vue";
import PlanningPanel from "./PlanningPanel.vue";
import { instantiateTeam } from "../domain/profiles";
import { describeError } from "../api/client";
import type { Profile, ProfileMeta, ProfileSave, TeamContent } from "../types/operator";

const { t } = useI18n();
const emit = defineEmits<{ queued: [id: string]; inspect: [id: string] }>();
const importedNotice = ref("");
const operator = useOperatorStore();
const drafts = useDraftStore();
const {
  workspace,
  workspaceInitialized,
  objective,
  failurePolicy,
  roles,
  agents,
  assignments,
  criteria,
  selection,
  profileKind,
  profileId,
  profileVersion,
  draftRole,
  profileName,
  roleOrigins,
  teamOrigin,
  newAssetId,
} = toRefs(drafts.composition);
const selectionReady = ref(true);
const runtimeKey = ref(0);
const agentReady = ref<Record<string, boolean>>({});
const maxAssignments = 32;
const submitting = ref(false);
const preview = ref<ExecutionPlan | null>(null);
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
const profileBusy = ref(false);
const editable = computed(
  () => operator.canMutate && !submitting.value && !preview.value && !profileBusy.value,
);
function addRole() {
  if (roles.value.length >= 8) return;
  roles.value.push({ id: crypto.randomUUID(), name: "", base_prompt: "" });
}
function addAgent(roleId: string) {
  if (
    agents.value.length >= 8 ||
    assignments.value.length >= maxAssignments ||
    !roles.value.some((role) => role.id === roleId)
  )
    return;
  const id = crypto.randomUUID();
  agents.value.push({ id, role_id: roleId });
  agentReady.value[id] = true;
  addAssignment(id);
}
function addAssignment(agentId: string) {
  if (
    assignments.value.length >= maxAssignments ||
    !agents.value.some((item) => item.id === agentId)
  )
    return;
  const id = crypto.randomUUID();
  assignments.value.push({
    id,
    agent_id: agentId,
    stage: "",
    task: "",
    acceptance: [],
    depends_on: [],
    completion_policy: "runtime_completed",
  });
  criteria.value[id] = "";
}
function removeAssignment(id: string) {
  assignments.value = assignments.value.filter((item) => item.id !== id);
  delete criteria.value[id];
  for (const item of assignments.value)
    item.depends_on = item.depends_on.filter((dep) => dep !== id);
}
function removeAgent(id: string) {
  for (const item of assignments.value.filter((item) => item.agent_id === id))
    removeAssignment(item.id);
  agents.value = agents.value.filter((item) => item.id !== id);
  delete agentReady.value[id];
}
function previousStage(item: StageAssignment) {
  const index = assignments.value.findIndex((prior) => prior.id === item.id);
  return assignments.value
    .slice(0, index)
    .reverse()
    .find((prior) => prior.agent_id === item.agent_id)?.id;
}
function dependencies(item: StageAssignment) {
  const previous = previousStage(item);
  return previous ? [...new Set([...item.depends_on, previous])] : [...item.depends_on];
}
function agentLabel(id: string) {
  const index = agents.value.findIndex((agent) => agent.id === id);
  return t("teams.composition.agentLabel", {
    role: roleOf(id)?.name || t("teams.composition.roleFallback"),
    index: index + 1,
  });
}
function removeRole(id: string) {
  for (const agent of agents.value.filter((item) => item.role_id === id)) removeAgent(agent.id);
  roles.value = roles.value.filter((item) => item.id !== id);
  delete roleOrigins.value[id];
}
function roleOf(agentId: string) {
  const agent = agents.value.find((item) => item.id === agentId);
  return roles.value.find((item) => item.id === agent?.role_id);
}
function lines(id: string) {
  return acceptanceLines(criteria.value[id] ?? "");
}
function sizeValid(value: string, max: number) {
  return !requiredTextError(value, t("teams.composition.value"), max);
}
function stageError(item: StageAssignment, index: number): string {
  return (
    requiredTextError(item.stage, t("teams.composition.stageName"), 100) ||
    requiredTextError(item.task, t("teams.composition.stageTask"), 8000) ||
    acceptanceError(criteria.value[item.id] ?? "") ||
    (item.depends_on.every((dep) =>
      assignments.value.slice(0, index).some((prior) => prior.id === dep),
    )
      ? ""
      : t("teams.composition.chooseEarlierPredecessors"))
  );
}
function contextLength(item: StageAssignment): number {
  const role = roleOf(item.agent_id);
  return role ? assignmentContextLength(role, objective.value, item, lines(item.id)) : 0;
}
const structureError = computed(() => {
  if (!roles.value.length) return t("teams.composition.addRoleDefinition");
  if (!agents.value.length) return t("teams.composition.addAgentForRole");
  if (assignments.value.length > maxAssignments) return t("teams.composition.maxAssignments");
  for (const [index, role] of roles.value.entries()) {
    const error =
      requiredTextError(role.name, t("teams.composition.roleName"), 100) ||
      requiredTextError(role.base_prompt, t("teams.composition.baseResponsibilities"), 8000) ||
      (agents.value.some((agent) => agent.role_id === role.id)
        ? ""
        : t("teams.composition.addAgentForThisRole"));
    if (error) return t("teams.composition.roleError", { index: index + 1, error });
  }
  for (const agent of agents.value)
    if (!assignments.value.some((item) => item.agent_id === agent.id))
      return t("teams.composition.agentAddStage", { agent: agentLabel(agent.id) });
  for (const [index, item] of assignments.value.entries()) {
    const error = stageError(item, index);
    if (error) return t("teams.composition.stageError", { index: index + 1, error });
  }
  return "";
});
const validStructure = computed(() => !structureError.value);
const planBlock = computed(() => {
  const command = operatorBlockReason(operator);
  if (command) return command;
  if (profileBusy.value) return t("teams.composition.profileBusy");
  if (!workspaces.value.some((item) => item.id === workspace.value))
    return t("teams.composition.chooseWorkspace");
  const objectiveError = requiredTextError(
    objective.value,
    t("teams.composition.taskObjective"),
    8000,
  );
  if (objectiveError) return objectiveError;
  if (!failurePolicy.value) return t("teams.composition.chooseFailureHandling");
  if (!selectionReady.value || agents.value.some((agent) => agentReady.value[agent.id] === false))
    return t("teams.composition.finishSelectingModels");
  if (structureError.value) return structureError.value;
  const overBudget = assignments.value.findIndex((item) => contextLength(item) > 16000);
  return overBudget < 0 ? "" : t("teams.composition.stageOverBudget", { index: overBudget + 1 });
});
const valid = computed(() => editable.value && !planBlock.value);
/** Concrete blockers for the Review action, in the order an operator fixes them. */
const missing = computed(() => {
  const items: string[] = [];
  if (!workspaces.value.some((item) => item.id === workspace.value))
    items.push(t("teams.composition.missingWorkspace"));
  if (!sizeValid(objective.value, 8000)) items.push(t("teams.composition.missingObjective"));
  if (!roles.value.length) items.push(t("teams.composition.missingRole"));
  else if (roles.value.some((role) => !sizeValid(role.name, 100)))
    items.push(t("teams.composition.missingRoleNames"));
  else if (roles.value.some((role) => !sizeValid(role.base_prompt, 8000)))
    items.push(t("teams.composition.missingRoleResponsibilities"));
  if (roles.value.some((role) => !agents.value.some((agent) => agent.role_id === role.id)))
    items.push(t("teams.composition.missingAgentPerRole"));
  else if (
    agents.value.some((agent) => !assignments.value.some((item) => item.agent_id === agent.id))
  )
    items.push(t("teams.composition.missingStagePerAgent"));
  if (
    assignments.value.some(
      (item) =>
        !sizeValid(item.stage, 100) || !sizeValid(item.task, 8000) || !lines(item.id).length,
    )
  )
    items.push(t("teams.composition.missingStageDetails"));
  if (!selectionReady.value) items.push(t("teams.composition.missingSharedModel"));
  else if (agents.value.some((agent) => agentReady.value[agent.id] === false))
    items.push(t("teams.composition.missingAgentModels"));
  if (!failurePolicy.value) items.push(t("teams.composition.missingFailurePolicy"));
  return items;
});
function teamContent(): TeamContent {
  return {
    roles: roles.value.map((item) => ({
      id: item.id,
      name: item.name.trim(),
      base_prompt: item.base_prompt.trim(),
    })),
    agents: agents.value.map((item) => ({
      id: item.id,
      role_id: item.role_id,
    })),
    assignments: assignments.value.map((item) => ({
      ...item,
      stage: item.stage.trim(),
      task: item.task.trim(),
      acceptance: lines(item.id),
      depends_on: dependencies(item),
    })),
  };
}

const library = ref<ProfileMeta[]>([]);
const historical = ref<Profile | null>(null);
const latestProfile = ref<Profile | null>(null);
const selectedProfile = computed(() =>
  library.value.find((item) => item.id === profileId.value && item.kind === profileKind.value),
);
watch(profileId, () => {
  profileVersion.value = null;
  historical.value = null;
  latestProfile.value = null;
});
watch(profileVersion, () => {
  historical.value = null;
  latestProfile.value = null;
});
const profileError = ref("");
const origin = computed(() =>
  profileKind.value === "role" ? roleOrigins.value[draftRole.value] : teamOrigin.value,
);
const sourceRole = computed(() => roles.value.find((item) => item.id === draftRole.value));
const canSaveAsset = computed(
  () =>
    editable.value &&
    sizeValid(profileName.value, 100) &&
    (profileKind.value === "team"
      ? validStructure.value
      : Boolean(
          sourceRole.value &&
          sizeValid(sourceRole.value.name, 100) &&
          sizeValid(sourceRole.value.base_prompt, 8000),
        )),
);
const assetBlock = computed(() => {
  if (canSaveAsset.value) return "";
  return (
    operatorBlockReason(operator) ||
    requiredTextError(profileName.value, t("teams.composition.assetName"), 100) ||
    (profileKind.value === "team"
      ? structureError.value
      : !sourceRole.value
        ? t("teams.composition.selectDraftRoleToSave")
        : requiredTextError(sourceRole.value.name, t("teams.composition.roleName"), 100) ||
          requiredTextError(
            sourceRole.value.base_prompt,
            t("teams.composition.baseResponsibilities"),
            8000,
          )) ||
    t("teams.composition.finishProfileOperation")
  );
});
let profileRead: AbortController | undefined;
watch([profileKind, draftRole], () => {
  profileId.value = origin.value?.id ?? "";
  profileName.value =
    origin.value?.name ?? (profileKind.value === "role" ? (sourceRole.value?.name ?? "") : "");
});
watch(
  roles,
  (items) => {
    if (!items.some((item) => item.id === draftRole.value)) draftRole.value = items[0]?.id ?? "";
  },
  { deep: true },
);
function stopProfileRead() {
  profileRead?.abort();
  profileRead = undefined;
}
async function refreshProfiles() {
  stopProfileRead();
  const controller = new AbortController();
  profileRead = controller;
  profileError.value = "";
  try {
    const result = await operator.readProfiles<{ profiles: ProfileMeta[] }>(
      undefined,
      controller.signal,
    );
    if (profileRead === controller) library.value = result?.profiles ?? [];
  } catch (cause) {
    if (profileRead === controller) {
      library.value = [];
      profileError.value = describeError(cause);
    }
  } finally {
    if (profileRead === controller) profileRead = undefined;
  }
}
watch(
  () => operator.status,
  (value) => {
    if (value === "ready" && operator.capabilities?.features.profile_assets) void refreshProfiles();
    else {
      stopProfileRead();
      library.value = [];
    }
  },
  { immediate: true },
);
onUnmounted(stopProfileRead);
async function inspectProfile() {
  const id = profileId.value,
    version = profileVersion.value;
  if (!editable.value || !id || version === null) return;
  stopProfileRead();
  const controller = new AbortController();
  profileRead = controller;
  profileBusy.value = true;
  profileError.value = "";
  try {
    const [old, current] = await Promise.all([
      operator.readProfileRevision(id, version, controller.signal),
      operator.readProfiles<Profile>(id, controller.signal),
    ]);
    if (profileRead !== controller || profileId.value !== id || profileVersion.value !== version)
      return;
    if (old && current && old.kind === current.kind && old.kind === profileKind.value) {
      historical.value = old;
      latestProfile.value = current;
    }
  } catch (cause) {
    if (profileRead === controller) profileError.value = describeError(cause);
  } finally {
    if (profileRead === controller) profileRead = undefined;
    profileBusy.value = false;
  }
}
async function loadProfile() {
  if (!editable.value || !profileId.value) return;
  if (profileKind.value === "role" && roles.value.length >= 8) return;
  if (
    profileKind.value === "team" &&
    roles.value.length &&
    !window.confirm(t("teams.composition.confirmReplaceRoleDraft"))
  )
    return;
  const id = profileId.value;
  const kind = profileKind.value;
  const version = profileVersion.value;
  stopProfileRead();
  const controller = new AbortController();
  profileRead = controller;
  profileBusy.value = true;
  profileError.value = "";
  try {
    const result =
      version === null
        ? await operator.readProfiles<Profile>(id, controller.signal)
        : await operator.readProfileRevision(id, version, controller.signal);
    if (
      profileRead !== controller ||
      !result ||
      result.id !== id ||
      result.kind !== kind ||
      profileId.value !== id ||
      profileVersion.value !== version
    )
      return;
    if (result.kind === "role") {
      const key = crypto.randomUUID();
      roles.value.push({ id: key, ...result.content });
      if (version === null) roleOrigins.value[key] = result;
      draftRole.value = key;
    } else {
      const copy = instantiateTeam(result.content);
      roles.value = copy.roles;
      agents.value = copy.agents;
      assignments.value = copy.assignments.map((item) => ({
        ...item,
        completion_policy: item.completion_policy ?? "runtime_completed",
      }));
      criteria.value = Object.fromEntries(
        copy.assignments.map((item) => [item.id, item.acceptance.join("\n")]),
      );
      roleOrigins.value = {};
      teamOrigin.value = version === null ? result : undefined;
      agentReady.value = Object.fromEntries(copy.agents.map((item) => [item.id, true]));
      selection.value = undefined;
      selectionReady.value = true;
      runtimeKey.value++;
    }
    profileName.value = result.name;
    if (version !== null) {
      profileId.value = "";
      profileVersion.value = null;
      historical.value = null;
      latestProfile.value = null;
    }
  } catch (cause) {
    if (profileRead === controller) profileError.value = describeError(cause);
  } finally {
    if (profileRead === controller) profileRead = undefined;
    profileBusy.value = false;
  }
}
async function saveProfile(update: boolean) {
  if (!canSaveAsset.value || (update && !origin.value)) return;
  const old = update ? origin.value : undefined;
  if (update && !window.confirm(t("teams.composition.confirmAppendRevision"))) return;
  const id = old?.id ?? (newAssetId.value || crypto.randomUUID());
  if (!old) newAssetId.value = id;
  const base = {
    id,
    expected_revision: old?.revision ?? 0,
    name: profileName.value.trim(),
  };
  const roleId = draftRole.value;
  const epoch = drafts.epoch;
  const body: ProfileSave =
    profileKind.value === "role"
      ? {
          ...base,
          kind: "role",
          content: {
            name: sourceRole.value!.name.trim(),
            base_prompt: sourceRole.value!.base_prompt.trim(),
          },
        }
      : { ...base, kind: "team", content: teamContent() };
  profileBusy.value = true;
  try {
    const result = await operator.mutate<Profile>(
      "profiles",
      body,
      t("teams.composition.profileSaved"),
      t("teams.composition.profileRef", { id }),
    );
    if (!result || drafts.epoch !== epoch) return;
    newAssetId.value = "";
    if (result.kind === "role") roleOrigins.value[roleId] = result;
    else teamOrigin.value = result;
    profileId.value = result.id;
    profileName.value = result.name;
    await refreshProfiles();
  } finally {
    profileBusy.value = false;
  }
}
function importProposal(content: TeamContent) {
  if (!editable.value) return;
  if (roles.value.length && !window.confirm(t("teams.composition.confirmReplaceProposal"))) return;
  const copy = instantiateTeam(content);
  roles.value = copy.roles;
  agents.value = copy.agents;
  assignments.value = copy.assignments.map((item) => ({
    ...item,
    completion_policy: item.completion_policy ?? "runtime_completed",
  }));
  criteria.value = Object.fromEntries(
    copy.assignments.map((item) => [item.id, item.acceptance.join("\n")]),
  );
  roleOrigins.value = {};
  teamOrigin.value = undefined;
  profileId.value = "";
  profileName.value = "";
  agentReady.value = Object.fromEntries(copy.agents.map((item) => [item.id, true]));
  selection.value = undefined;
  selectionReady.value = true;
  runtimeKey.value++;
  importedNotice.value = t("teams.composition.proposalImported");
}
function review() {
  if (!valid.value) return;
  importedNotice.value = "";
  preview.value = {
    id: crypto.randomUUID(),
    version: 2,
    workspace_id: workspace.value,
    objective: objective.value.trim(),
    ...(failurePolicy.value ? { failure_policy: failurePolicy.value } : {}),
    roles: roles.value.map((item) => ({
      ...item,
      name: item.name.trim(),
      base_prompt: item.base_prompt.trim(),
    })),
    agents: agents.value.map((item) => ({
      id: item.id,
      role_id: item.role_id,
      ...(item.selection ? { selection: { ...item.selection } } : {}),
    })),
    assignments: assignments.value.map((item) => ({
      ...item,
      stage: item.stage.trim(),
      task: item.task.trim(),
      acceptance: lines(item.id),
      depends_on: dependencies(item),
    })),
    ...(selection.value ? { selection: { ...selection.value } } : {}),
  };
}
function previewSelection(agentId: string) {
  return (
    preview.value?.agents.find((agent) => agent.id === agentId)?.selection ??
    preview.value?.selection
  );
}
function previewRole(agentId: string) {
  const plan = preview.value;
  return plan?.roles.find(
    (role) => role.id === plan.agents.find((agent) => agent.id === agentId)?.role_id,
  );
}
async function submit() {
  if (!preview.value || !operator.canMutate || submitting.value) return;
  submitting.value = true;
  const plan = preview.value;
  const epoch = drafts.epoch;
  const submittedDraft = JSON.stringify(drafts.composition);
  try {
    const result = await operator.mutate<TeamWorkflow>(
      "plans",
      plan,
      t("teams.composition.planAuthorized"),
      t("teams.composition.planRef", { id: plan.id }),
    );
    if (result && drafts.epoch === epoch) {
      if (JSON.stringify(drafts.composition) === submittedDraft) failurePolicy.value = "";
      emit("queued", result.id);
    }
  } finally {
    submitting.value = false;
  }
}
</script>
<template>
  <div
    class="grid gap-4 xl:grid-cols-[minmax(0,1.3fr)_minmax(280px,1fr)]"
    data-testid="composition-builder"
  >
    <section class="panel grid gap-4 min-w-0">
      <div>
        <h3 class="title">{{ $t("teams.composition.title") }}</h3>
        <p class="help">{{ $t("teams.composition.help") }}</p>
      </div>
      <fieldset :disabled="!editable" class="grid gap-4 min-w-0">
        <label class="field"
          >{{ $t("teams.composition.workspace")
          }}<select data-testid="plan-workspace" v-model="workspace">
            <option
              v-if="workspace && !workspaces.some((item) => item.id === workspace)"
              :value="workspace"
              disabled
            >
              {{ $t("teams.composition.previousWorkspaceUnavailable") }}
            </option>
            <option v-for="item in workspaces" :key="item.id" :value="item.id">
              {{ item.label }}
            </option>
          </select></label
        >
        <div v-if="operator.capabilities?.features.model_selection || selection" class="grid gap-1">
          <p class="help">{{ $t("teams.composition.sharedRuntimeDefaults") }}</p>
          <ModelPicker :key="runtimeKey" v-model="selection" v-model:ready="selectionReady" />
        </div>
        <label class="field"
          >{{ $t("teams.composition.taskObjective")
          }}<textarea
            data-testid="plan-objective"
            v-model="objective"
            rows="3"
            maxlength="8000"
            :aria-invalid="
              Boolean(requiredTextError(objective, $t('teams.composition.taskObjective'), 8000))
            "
            aria-describedby="plan-objective-help"
          />
        </label>
        <p id="plan-objective-help" class="help" data-testid="plan-objective-error">
          {{
            requiredTextError(objective, $t("teams.composition.taskObjective"), 8000) ||
            $t("teams.composition.objectiveHelp")
          }}
        </p>
        <label class="field"
          >{{ $t("teams.composition.ifStageFails")
          }}<select data-testid="plan-failure-policy" v-model="failurePolicy">
            <option value="">{{ $t("teams.composition.chooseForTask") }}</option>
            <option value="continue_independent">
              {{ $t("teams.composition.continueIndependent") }}
            </option>
            <option value="stop_pending">{{ $t("teams.composition.stopPending") }}</option>
          </select></label
        >
        <PlanningPanel
          v-if="operator.capabilities?.features.ai_planning"
          :workspace="workspace"
          :objective="objective"
          :library="library"
          :disabled="!editable"
          @import="importProposal"
          @inspect="emit('inspect', $event)"
        />
        <p
          v-if="importedNotice"
          class="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-emerald-900"
          role="status"
          data-testid="plan-imported"
        >
          {{ importedNotice }}
        </p>
        <section
          v-if="operator.capabilities?.features.profile_assets"
          class="rounded-lg border border-line p-3 grid gap-2"
          data-testid="profile-library"
        >
          <div class="flex justify-between items-center">
            <h4 class="section-title">{{ $t("teams.composition.profileLibrary") }}</h4>
            <button
              type="button"
              class="btn"
              data-testid="profile-refresh"
              @click="refreshProfiles"
            >
              {{ $t("common.refresh") }}
            </button>
          </div>
          <label class="field"
            >{{ $t("teams.composition.assetType")
            }}<select data-testid="profile-kind" v-model="profileKind">
              <option value="role">{{ $t("teams.composition.roleBase") }}</option>
              <option value="team">{{ $t("teams.composition.teamStructure") }}</option>
            </select></label
          >
          <label class="field"
            >{{ $t("teams.composition.savedAssets")
            }}<select v-model="profileId" data-testid="profile-select">
              <option value="">{{ $t("teams.composition.selectSavedProfile") }}</option>
              <option
                v-for="item in library.filter((p) => p.kind === profileKind)"
                :key="item.id"
                :value="item.id"
              >
                {{ item.name }} · r{{ item.revision }}
              </option>
            </select></label
          >
          <label v-if="selectedProfile && selectedProfile.revision > 1" class="field"
            >{{ $t("teams.composition.version")
            }}<select
              data-testid="profile-version"
              v-model="profileVersion"
              :disabled="profileBusy"
            >
              <option :value="null">
                {{ $t("teams.composition.latestVersion", { revision: selectedProfile.revision }) }}
              </option>
              <option
                v-for="version in selectedProfile.revision - 1"
                :key="version"
                :value="version"
              >
                r{{ version }}
              </option>
            </select></label
          >
          <button
            v-if="profileVersion !== null"
            type="button"
            class="btn"
            data-testid="profile-inspect-version"
            :disabled="!editable"
            @click="inspectProfile"
          >
            {{ $t("teams.composition.compareWithLatest") }}
          </button>
          <div
            v-if="historical && latestProfile"
            data-testid="profile-history"
            class="grid sm:grid-cols-2 gap-2"
          >
            <article
              v-for="item in [historical, latestProfile]"
              :key="item.revision"
              class="rounded-md border border-line p-3 min-w-0"
              :data-testid="'profile-version-' + item.revision"
            >
              <p class="section-title">r{{ item.revision }} · {{ item.name }}</p>
              <template v-if="item.kind === 'role'"
                ><p class="help">{{ item.content.name }}</p>
                <pre class="mt-2">{{ item.content.base_prompt }}</pre>
              </template>
              <template v-else
                ><p class="help">
                  {{
                    $t("teams.composition.profileCounts", {
                      roles: item.content.roles.length,
                      agents: item.content.agents.length,
                      stages: item.content.assignments.length,
                    })
                  }}
                </p>
                <div v-for="stage in item.content.assignments" :key="stage.id" class="mt-2">
                  <b>{{ stage.stage }}</b>
                  <p class="help break-words">{{ stage.task }}</p>
                </div></template
              >
            </article>
          </div>
          <p v-if="profileVersion !== null" class="help">
            {{ $t("teams.composition.historicalNote") }}
          </p>
          <button
            type="button"
            class="btn"
            data-testid="profile-load"
            :disabled="!editable || !profileId || (profileKind === 'role' && roles.length >= 8)"
            @click="loadProfile"
          >
            {{ $t("teams.composition.loadEditableCopy") }}
          </button>
          <p class="help">{{ $t("teams.composition.loadingHelp") }}</p>
          <label v-if="profileKind === 'role'" class="field"
            >{{ $t("teams.composition.draftRoleToSave")
            }}<select data-testid="profile-draft-role" v-model="draftRole">
              <option value="">{{ $t("teams.composition.selectDraftRole") }}</option>
              <option v-for="role in roles" :key="role.id" :value="role.id">
                {{ role.name || $t("teams.composition.untitledRole") }}
              </option>
            </select></label
          >
          <label class="field"
            >{{ $t("teams.composition.assetName")
            }}<input data-testid="profile-name" v-model="profileName" maxlength="100"
          /></label>
          <p v-if="origin" class="help">
            {{
              $t("teams.composition.editingCopy", { name: origin.name, revision: origin.revision })
            }}
          </p>
          <div class="flex flex-wrap gap-2">
            <button
              type="button"
              class="btn"
              data-testid="profile-save-new"
              :disabled="!canSaveAsset"
              @click="saveProfile(false)"
            >
              {{ $t("teams.composition.saveNewAsset") }}</button><button
              type="button"
              class="btn"
              data-testid="profile-save-revision"
              :disabled="!canSaveAsset || !origin"
              @click="saveProfile(true)"
            >
              {{ $t("teams.composition.saveRevision") }}
            </button>
          </div>
          <p v-if="assetBlock" class="help" data-testid="profile-validation">{{ assetBlock }}</p>
          <p v-if="profileError" data-testid="profile-error" class="error">
            {{ profileError }}
          </p>
        </section>
        <div class="flex justify-between items-center">
          <h4 class="section-title">{{ $t("teams.composition.roleDefinitions") }}</h4>
          <button
            type="button"
            class="btn"
            data-testid="plan-add-role"
            :disabled="roles.length >= 8"
            @click="addRole"
          >
            {{ $t("teams.composition.addRole") }}
          </button>
        </div>
        <article
          v-for="role in roles"
          :key="role.id"
          data-testid="plan-role"
          class="rounded-lg border border-line p-3 grid gap-3"
        >
          <label class="field"
            >{{ $t("teams.composition.roleName")
            }}<input
              data-testid="plan-role-name"
              v-model="role.name"
              maxlength="100"
              :aria-invalid="
                Boolean(requiredTextError(role.name, $t('teams.composition.roleName'), 100))
              "
              :aria-describedby="'plan-role-name-error-' + role.id"
          /></label>
          <p
            v-if="requiredTextError(role.name, $t('teams.composition.roleName'), 100)"
            :id="'plan-role-name-error-' + role.id"
            class="help"
            data-testid="plan-role-name-error"
          >
            {{ requiredTextError(role.name, $t("teams.composition.roleName"), 100) }}
          </p>
          <label class="field"
            >{{ $t("teams.composition.baseResponsibilities")
            }}<textarea
              data-testid="plan-role-base"
              v-model="role.base_prompt"
              rows="3"
              maxlength="8000"
              :aria-invalid="
                Boolean(
                  requiredTextError(
                    role.base_prompt,
                    $t('teams.composition.baseResponsibilities'),
                    8000,
                  ),
                )
              "
              :aria-describedby="'plan-role-base-error-' + role.id"
            />
          </label>
          <p
            v-if="
              requiredTextError(
                role.base_prompt,
                $t('teams.composition.baseResponsibilities'),
                8000,
              )
            "
            :id="'plan-role-base-error-' + role.id"
            class="help"
            data-testid="plan-role-base-error"
          >
            {{
              requiredTextError(
                role.base_prompt,
                $t("teams.composition.baseResponsibilities"),
                8000,
              )
            }}
          </p>
          <div class="flex flex-wrap gap-2">
            <button
              type="button"
              class="btn"
              data-testid="plan-add-agent"
              :disabled="agents.length >= 8 || assignments.length >= maxAssignments"
              @click="addAgent(role.id)"
            >
              {{ $t("teams.composition.addAgentInstance") }}</button><button
              type="button"
              class="btn btn-danger"
              data-testid="plan-remove-role"
              @click="removeRole(role.id)"
            >
              {{ $t("teams.composition.removeRoleAndAgents") }}
            </button>
          </div>
        </article>
        <h4 class="section-title">
          {{ $t("teams.composition.agentInstances", { count: agents.length }) }}
        </h4>
        <article
          v-for="agent in agents"
          :key="agent.id"
          data-testid="plan-agent"
          class="rounded-lg border border-line p-3 grid gap-2"
        >
          <b>{{ agentLabel(agent.id) }}</b>
          <p class="help">{{ $t("teams.composition.agentHelp") }}</p>
          <ModelPicker
            v-if="operator.capabilities?.features.model_selection || agent.selection"
            v-model="agent.selection"
            v-model:ready="agentReady[agent.id]"
          />
          <div class="flex flex-wrap gap-2">
            <button
              type="button"
              class="btn"
              data-testid="plan-add-stage"
              :disabled="assignments.length >= maxAssignments"
              @click="addAssignment(agent.id)"
            >
              {{ $t("teams.composition.addStage") }}</button><button
              type="button"
              class="btn btn-danger"
              data-testid="plan-remove-agent"
              @click="removeAgent(agent.id)"
            >
              {{ $t("teams.composition.removeAgent") }}
            </button>
          </div>
        </article>
        <h4 class="section-title">
          {{
            $t("teams.composition.stageAssignments", {
              count: assignments.length,
              max: maxAssignments,
            })
          }}
        </h4>
        <article
          v-for="(item, index) in assignments"
          :key="item.id"
          data-testid="plan-assignment"
          class="rounded-lg border border-line p-3 grid gap-3"
        >
          <div class="flex items-center justify-between gap-2">
            <b>{{
              $t("teams.composition.agentStageIndex", {
                agent: agentLabel(item.agent_id),
                index: index + 1,
              })
            }}</b><button
              type="button"
              class="btn btn-danger"
              data-testid="plan-remove-stage"
              :disabled="assignments.filter((a) => a.agent_id === item.agent_id).length === 1"
              @click="removeAssignment(item.id)"
            >
              {{ $t("teams.composition.removeStage") }}
            </button>
          </div>
          <label class="field"
            >{{ $t("teams.composition.stage")
            }}<input
              data-testid="plan-stage"
              v-model="item.stage"
              maxlength="100"
              :aria-invalid="
                Boolean(requiredTextError(item.stage, $t('teams.composition.stageName'), 100))
              "
              :aria-describedby="'plan-stage-error-' + item.id"
          /></label>
          <p
            v-if="requiredTextError(item.stage, $t('teams.composition.stageName'), 100)"
            :id="'plan-stage-error-' + item.id"
            class="help"
            data-testid="plan-stage-error"
          >
            {{ requiredTextError(item.stage, $t("teams.composition.stageName"), 100) }}
          </p>
          <label class="field"
            >{{ $t("teams.composition.completionGate")
            }}<select data-testid="plan-completion-policy" v-model="item.completion_policy">
              <option value="runtime_completed">
                {{ $t("teams.composition.continueOnRuntimeCompletion") }}
              </option>
              <option value="manual">{{ $t("teams.composition.pauseForReview") }}</option>
            </select></label
          >
          <label class="field"
            >{{ $t("teams.composition.stageTask")
            }}<textarea
              data-testid="plan-task"
              v-model="item.task"
              rows="3"
              maxlength="8000"
              :aria-invalid="
                Boolean(requiredTextError(item.task, $t('teams.composition.stageTask'), 8000))
              "
              :aria-describedby="'plan-task-error-' + item.id"
            />
          </label>
          <p
            v-if="requiredTextError(item.task, $t('teams.composition.stageTask'), 8000)"
            :id="'plan-task-error-' + item.id"
            class="help"
            data-testid="plan-task-error"
          >
            {{ requiredTextError(item.task, $t("teams.composition.stageTask"), 8000) }}
          </p>
          <label class="field"
            >{{ $t("teams.composition.acceptanceCriteria")
            }}<textarea
              data-testid="plan-acceptance"
              v-model="criteria[item.id]"
              rows="3"
              maxlength="12000"
              :aria-invalid="Boolean(acceptanceError(criteria[item.id] ?? ''))"
              :aria-describedby="'plan-acceptance-error-' + item.id"
            />
          </label>
          <p
            :id="'plan-acceptance-error-' + item.id"
            class="help"
            data-testid="plan-acceptance-error"
          >
            {{
              acceptanceError(criteria[item.id] ?? "") ||
              $t("teams.composition.criteriaCount", { count: lines(item.id).length })
            }}
          </p>
          <p
            class="help"
            :class="contextLength(item) > 16000 ? 'text-red-700' : ''"
            data-testid="plan-context-budget"
          >
            {{ $t("teams.composition.contextBudget", { count: contextLength(item) }) }}
            {{ contextLength(item) > 16000 ? $t("teams.composition.shortenContext") : "" }}
          </p>
          <div v-if="index">
            <p class="section-title mb-2">
              {{ $t("teams.composition.waitForAcceptedPredecessors") }}
            </p>
            <label
              v-for="prior in assignments.slice(0, index)"
              :key="prior.id"
              class="flex gap-2 items-center text-sm"
              ><input
                v-if="prior.id === previousStage(item)"
                data-testid="plan-required-dependency"
                type="checkbox"
                checked
                disabled
              /><input
                v-else
                data-testid="plan-dependency"
                type="checkbox"
                v-model="item.depends_on"
                :value="prior.id"
              />{{
                $t("teams.composition.agentStage", {
                  agent: agentLabel(prior.agent_id),
                  stage: prior.stage,
                })
              }}</label
            >
          </div>
        </article>
        <button
          type="button"
          class="btn btn-primary"
          data-testid="plan-review"
          :disabled="!valid"
          @click="review"
        >
          {{ $t("teams.composition.reviewExecutionPlan") }}
        </button>
        <p v-if="editable && missing.length" class="help" data-testid="plan-missing">
          {{ $t("teams.composition.toReview", { items: missing.join("; ") }) }}
        </p>
      </fieldset>
      <p v-if="planBlock" class="help" role="status" data-testid="plan-validation">
        {{ planBlock }}
      </p>
    </section>
    <aside class="panel self-start grid gap-3 min-w-0">
      <h3 class="title">{{ $t("teams.composition.authorizationPreview") }}</h3>
      <p v-if="!preview" class="help">{{ $t("teams.composition.previewHelp") }}</p>
      <template v-else>
        <p class="whitespace-pre-wrap break-words">{{ preview.objective }}</p>
        <article
          v-for="item in preview.assignments"
          :key="item.id"
          data-testid="plan-preview-assignment"
          class="rounded-lg border border-line p-3 grid gap-2"
        >
          <b>{{
            $t("teams.composition.agentStage", {
              agent: agentLabel(item.agent_id),
              stage: item.stage,
            })
          }}</b>
          <p class="help">
            {{
              previewSelection(item.agent_id)?.provider || $t("teams.composition.runtimeDefault")
            }}
            ·
            {{ previewSelection(item.agent_id)?.model || $t("teams.composition.inheritedDefault") }}
          </p>
          <p class="help whitespace-pre-wrap break-words">
            {{ previewRole(item.agent_id)?.base_prompt }}
          </p>
          <p class="whitespace-pre-wrap break-words">{{ item.task }}</p>
          <ul class="list-disc pl-5">
            <li v-for="(criterion, i) in item.acceptance" :key="i">
              {{ criterion }}
            </li>
          </ul>
          <p class="help">
            {{
              $t("teams.composition.predecessorGates", {
                count: item.depends_on.length,
                policy:
                  item.completion_policy === "runtime_completed"
                    ? $t("teams.composition.runtimeCompletionNotVerified")
                    : $t("teams.composition.independentOperatorReview"),
              })
            }}
          </p>
        </article>
        <p class="alert" data-testid="plan-native-policy">
          {{ $t("teams.composition.nativePolicy") }}
          {{
            operator.capabilities?.features.manual_approvals
              ? $t("teams.composition.approvalsWait")
              : $t("teams.composition.approvalsDeclined")
          }}
        </p>
        <p class="help">
          {{
            $t("teams.composition.workspaceLine", {
              workspace: preview.workspace_id,
              model: preview.selection?.model || $t("teams.composition.runtimeDefault"),
            })
          }}
        </p>
        <p class="help">
          {{
            $t("teams.composition.onFailure", {
              policy:
                preview.failure_policy === "stop_pending"
                  ? $t("teams.composition.stopPending")
                  : $t("teams.composition.continueIndependent"),
            })
          }}
        </p>
        <div class="flex flex-wrap gap-2">
          <button
            type="button"
            class="btn"
            data-testid="plan-edit"
            :disabled="submitting"
            @click="preview = null"
          >
            {{ $t("teams.composition.editPlan") }}</button><button
            type="button"
            class="btn btn-primary"
            data-testid="plan-authorize"
            :disabled="submitting || !operator.canMutate"
            @click="submit"
          >
            {{ $t("teams.composition.authorizeAndQueue") }}
          </button>
        </div>
      </template>
    </aside>
  </div>
</template>
