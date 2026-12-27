import { computed, ref, watch, type Ref } from "vue";
import { defineStore } from "pinia";
import { ApiError, describeError, operatorRequest } from "../api/client";
import { t } from "../i18n";
import { useConnectionStore } from "./connection";
import type {
  ApprovalRecord,
  ApprovalRequest,
  Capabilities,
  ConversationHistory,
  FactEvidence,
  Job,
  ManagedSession,
  ModelCatalog,
  ModelSelection,
  Provider,
  Profile,
  PrunePreview,
  RevisionSnapshot,
  TeamWorkflow,
  StopInteraction,
  ThreadSnapshot,
  TurnEvidence,
  WorkflowReport,
} from "../types/operator";

export const useOperatorStore = defineStore("operator", () => {
  const connection = useConnectionStore();
  const status = ref<"locked" | "checking" | "ready" | "stale">("locked");
  const jobs = ref<Job[]>([]);
  const interactions = ref<StopInteraction[]>([]);
  const snapshot = ref<ThreadSnapshot | null>(null);
  const capabilities = ref<Capabilities | null>(null);
  const providers = ref<Provider[]>([]);
  const approvals = ref<ApprovalRequest[]>([]);
  const history = ref<ApprovalRecord[]>([]);
  const workflows = ref<TeamWorkflow[]>([]);
  const sessions = ref<ManagedSession[]>([]);
  const dynamicEnabled = ref(false);
  const busy = ref(false);
  const error = ref("");
  const notice = ref("");
  const uncertain = ref("");
  const reconciling = ref(false);
  const lastSync = ref<number | null>(null);
  const canMutate = computed(
    () => connection.writeEnabled && status.value === "ready" && !busy.value && !uncertain.value,
  );
  const hasSession = computed(() => status.value !== "locked");
  let credential = "";
  let generation = 0;

  // Polling replaces every slice with a fresh object graph each tick.
  // Assigning identical payloads churns identity app-wide: computed
  // arrays rebuild, watchers re-fire and views re-render/reflow under
  // the operator's cursor. Keep the previous reference when the polled
  // payload is unchanged so background refresh is invisible until data
  // actually changes.
  function assignPolled<T>(target: Ref<T>, next: T) {
    if (JSON.stringify(target.value) !== JSON.stringify(next)) target.value = next;
  }
  let read: AbortController | undefined;
  let refreshQueued = false;

  watch(
    () => connection.writeEnabled,
    (enabled) => {
      if (!enabled && credential) {
        read?.abort();
        read = undefined;
        status.value = "stale";
        approvals.value = [];
      }
    },
    { flush: "sync" },
  );

  function resetData() {
    jobs.value = [];
    interactions.value = [];
    snapshot.value = null;
    capabilities.value = null;
    providers.value = [];
    approvals.value = [];
    history.value = [];
    workflows.value = [];
    sessions.value = [];
    dynamicEnabled.value = false;
    lastSync.value = null;
  }
  function lock(reason = "") {
    generation++;
    read?.abort();
    read = undefined;
    credential = "";
    resetData();
    status.value = "locked";
    busy.value = false;
    reconciling.value = false;
    uncertain.value = "";
    notice.value = "";
    error.value = reason;
  }
  async function unlock(token: string) {
    if (!connection.writeEnabled || !token.trim()) return;
    lock();
    credential = token;
    status.value = "checking";
    await refresh();
  }
  async function refresh() {
    if (!connection.writeEnabled || !credential) return false;
    if (read || busy.value) {
      // Coalesce instead of dropping: a poll tick during a long mutation
      // schedules exactly one trailing refresh (see the finally below).
      refreshQueued = true;
      return false;
    }
    refreshQueued = false;
    const current = generation;
    const controller = new AbortController();
    read = controller;
    const valid = () => generation === current && read === controller;
    const get = <T>(path: string) =>
      operatorRequest<T>(credential, path, undefined, controller.signal);
    try {
      // Authenticate once before retrieving any additional protected snapshot.
      const catalog = await get<Capabilities>("capabilities");
      if (catalog.contract !== 1 || !catalog.features || !Array.isArray(catalog.workspaces))
        throw new Error(t("stores.operator.unsupportedCapabilityContract"));
      if (!valid() || !connection.writeEnabled) return false;
      const threads = await get<ThreadSnapshot>("threads");
      if (!valid() || !connection.writeEnabled) return false;
      const [queue, facts, inbox, teams, managed, live] = await Promise.all([
        get<{ jobs: Job[] }>("jobs"),
        get<{ providers: Provider[] }>("facts"),
        get<{ pending: ApprovalRequest[]; history: ApprovalRecord[] }>("approvals"),
        get<{ enabled: boolean; workflows: TeamWorkflow[] }>("teams/dynamic"),
        get<{ sessions: ManagedSession[] }>("sessions"),
        catalog.features.interactive_stop
          ? get<{ interactions: StopInteraction[] }>("stop/interactions")
          : Promise.resolve({ interactions: [] }),
      ]);
      if (!valid() || !connection.writeEnabled) return false;
      assignPolled(interactions, live.interactions);
      assignPolled(capabilities, catalog);
      assignPolled(snapshot, threads);
      assignPolled(jobs, queue.jobs);
      assignPolled(providers, facts.providers);
      assignPolled(approvals, inbox.pending);
      assignPolled(history, inbox.history);
      assignPolled(workflows, teams.workflows);
      assignPolled(sessions, managed.sessions);
      dynamicEnabled.value = catalog.features.dynamic_teams && teams.enabled;
      lastSync.value = Date.now();
      if (status.value !== "ready") error.value = "";
      status.value = "ready";
      return true;
    } catch (cause) {
      if (!valid()) return false;
      if (cause instanceof ApiError && [401, 403].includes(cause.status))
        lock(describeError(cause));
      else {
        status.value = "stale";
        approvals.value = [];
        error.value = describeError(cause);
      }
      return false;
    } finally {
      if (read === controller) read = undefined;
      if (refreshQueued) {
        refreshQueued = false;
        void refresh();
      }
    }
  }

  async function mutate<T>(
    path: string,
    body: object,
    message: string,
    reference = "",
  ): Promise<T | undefined> {
    if (!canMutate.value) return;
    const current = generation;
    read?.abort();
    read = undefined;
    busy.value = true;
    error.value = "";
    notice.value = "";
    let sent = false;
    try {
      const plan = body as {
        selection?: ModelSelection;
        agents?: { selection?: ModelSelection }[];
      };
      const selections = [
        plan.selection,
        ...(path === "plans" ? (plan.agents ?? []).map((agent) => agent.selection) : []),
      ];
      const catalogs = new Map<string | null, ModelCatalog>();
      for (const selection of selections) {
        // An empty selection object is an explicit native-default
        // choice, not a catalog lookup.
        if (!selection?.model) continue;
        let catalog = catalogs.get(selection.provider);
        if (!catalog) {
          catalog = await operatorRequest<ModelCatalog>(credential, "models/discover", {
            provider: selection.provider,
          });
          if (current !== generation || !connection.writeEnabled) return;
          catalogs.set(selection.provider, catalog);
        }
        const entry = catalog.models.find((model) => model.model === selection.model);
        if (
          catalog.provider !== selection.provider ||
          !entry ||
          (selection.effort && !(entry.efforts ?? []).includes(selection.effort))
        ) {
          error.value = t("stores.operator.modelNotInCatalog");
          return;
        }
      }
      if (current !== generation || !connection.writeEnabled || status.value !== "ready") return;
      sent = true;
      const result = await operatorRequest<T>(credential, path, body);
      if (current !== generation) return;
      notice.value = message;
      return result;
    } catch (cause) {
      if (current !== generation) return;
      if (cause instanceof ApiError && [401, 403].includes(cause.status))
        lock(describeError(cause));
      else if (!sent) error.value = describeError(cause);
      else if (
        cause instanceof ApiError &&
        cause.status >= 400 &&
        cause.status < 500 &&
        cause.status !== 408
      ) {
        error.value = t("stores.operator.errorRefreshInspect", { message: describeError(cause) });
      } else {
        uncertain.value = reference
          ? t("stores.operator.deliveryUnconfirmedWithReference", { reference })
          : t("stores.operator.deliveryUnconfirmed");
        error.value = describeError(cause);
      }
      return undefined;
    } finally {
      if (current === generation) {
        busy.value = false;
        await refresh();
      }
    }
  }
  async function readProtected<T>(
    path: string,
    body?: object,
    signal?: AbortSignal,
  ): Promise<T | null> {
    if (!credential || !connection.writeEnabled || status.value !== "ready") return null;
    const current = generation;
    try {
      const value = await operatorRequest<T>(credential, path, body, signal);
      return current === generation && connection.writeEnabled && status.value === "ready"
        ? value
        : null;
    } catch (cause) {
      if (current === generation && cause instanceof ApiError && [401, 403].includes(cause.status))
        lock(describeError(cause));
      throw cause;
    }
  }
  async function readPushKey() {
    if (!capabilities.value?.features.web_push) return null;
    return readProtected<{ public_key: string }>("notifications/key");
  }

  async function readRevision<T>(workflow: string, signal?: AbortSignal) {
    if (!capabilities.value?.features.plan_revisions) return null;
    return readProtected<T>(
      "plans/" + encodeURIComponent(workflow) + "/revision",
      undefined,
      signal,
    );
  }
  async function readPlanning<T>(id?: string, signal?: AbortSignal) {
    if (!capabilities.value?.features.ai_planning) return null;
    return readProtected<T>(
      "planning" + (id ? "/" + encodeURIComponent(id) : ""),
      undefined,
      signal,
    );
  }
  async function readProfiles<T>(id?: string, signal?: AbortSignal) {
    if (!capabilities.value?.features.profile_assets) return null;
    return readProtected<T>(
      "profiles" + (id ? "/" + encodeURIComponent(id) : ""),
      undefined,
      signal,
    );
  }
  async function readProfileRevision(id: string, revision: number, signal?: AbortSignal) {
    if (!capabilities.value?.features.profile_assets) return null;
    const value = await readProtected<Profile>(
      "profiles/" + encodeURIComponent(id) + "/revisions/" + revision,
      undefined,
      signal,
    );
    if (value && (value.id !== id || value.revision !== revision))
      throw new Error(t("stores.operator.invalidProfileRevision"));
    return value;
  }
  async function readPlanRevision(workflow: string, revision: number, signal?: AbortSignal) {
    if (!capabilities.value?.features.plan_revisions) return null;
    const value = await readProtected<RevisionSnapshot>(
      "plans/" + encodeURIComponent(workflow) + "/revisions/" + revision,
      undefined,
      signal,
    );
    if (value && (value.plan.id !== workflow || value.revision !== revision))
      throw new Error(t("stores.operator.invalidPlanRevision"));
    return value;
  }
  async function readReport(workflow: string, signal?: AbortSignal) {
    if (!capabilities.value?.features.workflow_reports) return null;
    const value = await readProtected<WorkflowReport>(
      "workflows/" + encodeURIComponent(workflow) + "/report",
      undefined,
      signal,
    );
    if (value && (value.workflow_id !== workflow || !Array.isArray(value.sources)))
      throw new Error(t("stores.operator.invalidReport"));
    return value;
  }
  async function readModels(provider: string | null, signal?: AbortSignal) {
    if (!capabilities.value?.features.model_selection) return null;
    const value = await readProtected<ModelCatalog>("models/discover", { provider }, signal);
    if (value && (value.provider !== provider || !Array.isArray(value.models)))
      throw new Error(t("stores.operator.invalidModelCatalog"));
    return value;
  }
  async function readConversationHistory(sessionId: string, cursor?: string, signal?: AbortSignal) {
    const session = sessions.value.find((item) => item.id === sessionId);
    if (!session) return null;
    const query = new URLSearchParams({ limit: "30" });
    if (cursor) query.set("cursor", cursor);
    const value = await readProtected<ConversationHistory>(
      "sessions/" + encodeURIComponent(sessionId) + "/history?" + query,
      undefined,
      signal,
    );
    if (
      value &&
      (value.session_id !== sessionId ||
        value.thread_id !== session.thread_id ||
        !Array.isArray(value.entries) ||
        value.entries.some(
          ({ job, runtime }) =>
            job.session !== value.thread_id ||
            (runtime && (runtime.thread_id !== job.session || runtime.turn_id !== job.turn)),
        ))
    )
      throw new Error(t("stores.operator.invalidConversationIdentity"));
    return value;
  }
  async function prunePreview(sessionId: string) {
    const value = await readProtected<PrunePreview>(
      "sessions/" + encodeURIComponent(sessionId) + "/prune/preview",
      {},
    );
    if (value && value.session_id !== sessionId)
      throw new Error(t("stores.operator.invalidConversationIdentity"));
    return value;
  }
  async function readEvidence(job: Job, signal?: AbortSignal) {
    if (!snapshot.value?.capture_text || !job.turn) return null;
    const value = await readProtected<TurnEvidence>(
      "turns/evidence",
      { thread_id: job.session, turn_id: job.turn },
      signal,
    );
    if (value && (value.thread_id !== job.session || value.turn_id !== job.turn))
      throw new Error(t("stores.operator.invalidEvidenceIdentity"));
    return snapshot.value?.capture_text ? value : null;
  }
  async function readFact(provider: string, args: object) {
    const spec = providers.value.find((item) => item.name === provider);
    if (!capabilities.value?.features.facts || !spec) return null;
    const value = await readProtected<FactEvidence>("facts/" + encodeURIComponent(provider), args);
    if (
      value &&
      (value.provider !== provider ||
        value.tool !== spec.tool ||
        !/^[a-f0-9]{64}$/.test(value.sha256) ||
        !Number.isFinite(Date.parse(value.retrieved_at)) ||
        !Object.hasOwn(value, "data"))
    )
      throw new Error(t("stores.operator.invalidFactEvidence"));
    return capabilities.value?.features.facts ? value : null;
  }
  async function reconcile() {
    if (reconciling.value || !uncertain.value || !connection.writeEnabled) return;
    const current = generation;
    reconciling.value = true;
    try {
      read?.abort();
      read = undefined;
      const fresh = await refresh();
      if (
        fresh &&
        current === generation &&
        status.value === "ready" &&
        window.confirm(t("stores.operator.reconcileConfirm"))
      )
        uncertain.value = "";
    } finally {
      if (current === generation) reconciling.value = false;
    }
  }
  return {
    status,
    jobs,
    interactions,
    snapshot,
    capabilities,
    providers,
    approvals,
    history,
    workflows,
    sessions,
    dynamicEnabled,
    busy,
    error,
    notice,
    uncertain,
    reconciling,
    lastSync,
    canMutate,
    hasSession,
    unlock,
    lock,
    refresh,
    mutate,
    readRevision,
    readPushKey,
    readPlanning,
    readProfiles,
    readProfileRevision,
    readPlanRevision,
    readReport,
    readModels,
    readEvidence,
    readConversationHistory,
    prunePreview,
    readFact,
    reconcile,
  };
});
