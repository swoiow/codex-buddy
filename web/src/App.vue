<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { setLocale, type Locale } from "./i18n";
import { useConnectionStore } from "./stores/connection";
import { useOperatorStore } from "./stores/operator";
import { useObserverStore } from "./stores/observer";
import { formatTime, titleOf } from "./domain/jobs";
import StatusPill from "./components/StatusPill.vue";
import TaskComposer from "./components/TaskComposer.vue";
import TaskWorkspace from "./components/TaskWorkspace.vue";
import TeamBuilder from "./components/TeamBuilder.vue";
import CompositionBuilder from "./components/CompositionBuilder.vue";
import ApprovalInbox from "./components/ApprovalInbox.vue";
import ObserverView from "./components/ObserverView.vue";
import SettingsView from "./components/SettingsView.vue";
import ThreadsView from "./components/ThreadsView.vue";
import { useDraftStore } from "./stores/drafts";
import { useConversationStore } from "./stores/conversations";
import StopInteractions from "./components/StopInteractions.vue";

const { t, locale } = useI18n();
const connection = useConnectionStore();
const operator = useOperatorStore();
const observer = useObserverStore();
const drafts = useDraftStore();
const conversations = useConversationStore();
const selectedConversation = ref("");
const pages = [
  "Tasks",
  "Conversations",
  "Teams",
  "Schedules",
  "Approvals",
  "Observer",
  "Settings",
] as const;
type Page = (typeof pages)[number];
const page = ref<Page>("Tasks");
const selected = ref("");
const preferredThread = ref("");
const teamMode = ref<"legacy" | "composition">("legacy");
const operatorToken = ref("");
let healthTimer: ReturnType<typeof setInterval> | undefined;
let dataTimer: ReturnType<typeof setInterval> | undefined;
const protectedPage = computed(() => !["Observer", "Settings"].includes(page.value));
const authenticated = computed(() => operator.status === "ready" || operator.status === "stale");
const scheduled = computed(() =>
  operator.jobs
    .filter((job) => job.state === "queued" && new Date(job.due).getTime() > Date.now())
    .sort((a, b) => a.due.localeCompare(b.due)),
);
const pageHelp = computed<Record<Page, string>>(() => ({
  Tasks: t("app.pageHelp.Tasks"),
  Conversations: t("app.pageHelp.Conversations"),
  Teams: t("app.pageHelp.Teams"),
  Schedules: t("app.pageHelp.Schedules"),
  Approvals: t("app.pageHelp.Approvals"),
  Observer: t("app.pageHelp.Observer"),
  Settings: t("app.pageHelp.Settings"),
}));
function navigate(next: Page) {
  page.value = next;
}
function select(id: string) {
  selected.value = id;
  page.value = "Tasks";
}
function useThread(id: string) {
  preferredThread.value = id;
  page.value = "Tasks";
}
async function unlock() {
  const token = operatorToken.value;
  operatorToken.value = "";
  await operator.unlock(token);
}
watch(
  () => [connection.status, connection.health?.mode],
  () => {
    if (
      connection.status === "online" &&
      connection.health?.mode === "read-only" &&
      operator.hasSession
    )
      operator.lock(t("app.backendReadOnlyNotice"));
    if (connection.writeEnabled && operator.hasSession) void operator.refresh();
  },
);
watch(
  () => operator.hasSession,
  (has) => {
    if (!has) {
      selected.value = "";
      preferredThread.value = "";
      selectedConversation.value = "";
      drafts.clear();
      conversations.clear();
    }
  },
  { flush: "sync" },
);
// The stream is a change hint, never authority to submit a command.
// Reconnect/replay and the periodic snapshot fallback share the same refresh.
watch(
  [() => observer.cursor, () => observer.status],
  ([cursor, status], [previous, previousStatus]) => {
    if (
      !operator.hasSession ||
      !connection.writeEnabled ||
      !operator.capabilities?.features.interactive_stop
    )
      return;
    if (
      status === "connected" &&
      (previousStatus !== status ||
        observer.events.some(
          (event) =>
            event.seq > previous &&
            event.seq <= cursor &&
            event.source === "buddy" &&
            (event.kind === "interaction.opened" || event.kind === "interaction.closed"),
        ))
    ) {
      void operator.refresh();
    }
  },
);
function openNotification(event: MessageEvent) {
  if (event.data?.type !== "buddy.notification") return;
  page.value = "Tasks";
  if (connection.writeEnabled && operator.hasSession) void operator.refresh();
}
onMounted(() => {
  navigator.serviceWorker?.addEventListener("message", openNotification);
  void connection.refresh();
  healthTimer = setInterval(() => void connection.refresh(), 4000);
  dataTimer = setInterval(() => {
    if (connection.writeEnabled && operator.hasSession) void operator.refresh();
  }, 2500);
});
onUnmounted(() => {
  navigator.serviceWorker?.removeEventListener("message", openNotification);
  clearInterval(healthTimer);
  clearInterval(dataTimer);
  connection.stop();
  operator.lock();
  observer.clear();
});
</script>
<template>
  <div class="min-h-screen">
    <header class="border-b border-line bg-white">
      <div
        class="mx-auto max-w-[1600px] px-4 py-3 sm:px-6 flex flex-wrap items-center justify-between gap-3"
      >
        <div class="flex gap-3 items-center">
          <div
            class="grid size-10 place-items-center rounded-xl bg-accent font-semibold text-white tracking-tight"
          >
            CB
          </div>
          <div>
            <p class="text-[10px] uppercase tracking-[.18em] font-semibold text-muted">
              {{ $t("app.tagline") }}
            </p>
            <h1 class="text-lg font-semibold tracking-tight leading-tight">Codex Buddy</h1>
          </div>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <StatusPill
            :state="connection.status"
            :label="$t('app.backend', { status: $t('status.' + connection.status) })"
          />
          <StatusPill
            :state="connection.writeEnabled ? 'ready' : 'idle'"
            :label="
              connection.status === 'online'
                ? connection.health?.mode
                  ? $t('status.' + connection.health.mode)
                  : $t('app.unknown')
                : $t('app.modeUnknown')
            "
          />
          <StatusPill
            :state="observer.status"
            :label="$t('app.stream', { status: $t('status.' + observer.status) })"
          />
          <div
            class="flex items-center rounded-lg border border-line p-0.5"
            role="group"
            :aria-label="$t('common.language')"
          >
            <button
              v-for="option in ['en', 'zh-CN'] as Locale[]"
              :key="option"
              class="rounded-md px-2 py-1 text-xs font-medium"
              :class="locale === option ? 'bg-emerald-50 text-accent' : 'text-muted'"
              :aria-pressed="locale === option"
              :data-testid="'locale-' + option"
              @click="setLocale(option)"
            >
              {{ option === "en" ? "EN" : "中文" }}
            </button>
          </div>
          <button class="btn text-xs" data-testid="connections" @click="navigate('Settings')">
            {{ $t("app.connections") }}
          </button>
        </div>
      </div>
    </header>
    <div
      class="mx-auto max-w-[1600px] grid lg:grid-cols-[184px_minmax(0,1fr)] min-h-[calc(100vh-65px)]"
    >
      <aside
        class="border-b lg:border-b-0 lg:border-r border-line bg-white px-3 py-3 lg:py-6 min-w-0"
      >
        <p
          class="hidden lg:block px-3 pb-3 text-[10px] uppercase tracking-widest font-semibold text-muted"
        >
          {{ $t("app.workspace") }}
        </p>
        <nav
          class="flex gap-1 overflow-x-auto lg:grid lg:overflow-visible"
          :aria-label="$t('app.workspaceNav')"
        >
          <button
            v-for="item in pages"
            :key="item"
            :data-testid="'nav-' + item.toLowerCase()"
            class="shrink-0 flex items-center justify-between gap-2 rounded-lg px-3 py-2.5 text-left font-medium text-sm"
            :class="page === item ? 'bg-emerald-50 text-accent' : 'text-muted hover:bg-canvas'"
            :aria-current="page === item ? 'page' : undefined"
            @click="navigate(item)"
          >
            {{ $t("app.nav." + item)
            }}<span
              v-if="item === 'Approvals' && operator.approvals.length"
              class="rounded-full bg-amber-100 px-1.5 text-xs text-amber-800"
              >{{ operator.approvals.length }}</span
            >
          </button>
        </nav>
        <div class="hidden lg:block mt-8 px-3">
          <p class="help">{{ $t("app.operator") }}</p>
          <StatusPill class="mt-2" :state="operator.status" />
          <p v-if="operator.lastSync" class="help mt-3">
            {{ $t("app.lastSync") }}<br />{{
              new Date(operator.lastSync).toLocaleTimeString(locale)
            }}
          </p>
          <button v-if="operator.hasSession" class="btn mt-3 w-full" @click="operator.lock()">
            {{ $t("app.lock") }}
          </button>
        </div>
      </aside>
      <main class="min-w-0 p-4 sm:p-6 lg:p-7">
        <div class="mb-5 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 class="text-2xl font-semibold tracking-tight">{{ $t("app.nav." + page) }}</h2>
            <p class="text-sm text-muted mt-1">{{ pageHelp[page] }}</p>
          </div>
          <span v-if="operator.snapshot" class="help">{{
            $t("app.threadsSummary", {
              connected: operator.snapshot.threads.length,
              configured: operator.snapshot.configured_threads.length,
            })
          }}</span>
        </div>
        <p
          data-testid="backend-offline"
          v-if="connection.status === 'offline'"
          class="alert mb-4"
          role="status"
        >
          {{ $t("app.backendOffline") }}
        </p>
        <p data-testid="operator-error" v-if="operator.error" class="error mb-4" role="alert">
          {{ operator.error }}
        </p>
        <p
          v-if="operator.notice"
          class="rounded-lg border border-emerald-200 bg-emerald-50 p-3 mb-4 text-emerald-900"
          role="status"
        >
          {{ operator.notice }}
        </p>
        <div
          data-testid="delivery-uncertain"
          v-if="operator.uncertain"
          class="alert mb-4 grid gap-2"
          role="alert"
        >
          {{ operator.uncertain
          }}<button
            class="btn justify-self-start"
            :disabled="!connection.writeEnabled || operator.busy || operator.reconciling"
            data-testid="reconcile-delivery"
            @click="operator.reconcile()"
          >
            {{ $t("app.reconcile") }}
          </button>
        </div>
        <div
          v-if="protectedPage && (!connection.writeEnabled || !authenticated)"
          class="panel max-w-xl grid gap-4"
        >
          <template v-if="connection.status === 'online' && !connection.writeEnabled"
            ><h3 data-testid="read-only-gate" class="title">{{ $t("app.readOnlyTitle") }}</h3>
            <p class="text-muted">
              {{ $t("app.readOnlyBody") }}
            </p>
            <div class="flex flex-wrap gap-2">
              <button class="btn btn-primary" @click="navigate('Settings')">
                {{ $t("app.connectObserver") }}</button><button
                class="btn"
                @click="navigate('Observer')"
              >
                {{ $t("app.openObserver") }}
              </button>
            </div></template
          >
          <template v-else-if="connection.status !== 'online'"
            ><h3 class="title">{{ $t("app.waitingTitle") }}</h3>
            <p class="text-muted">
              {{ $t("app.waitingBody") }}
            </p>
            <button class="btn justify-self-start" @click="connection.refresh()">
              {{ $t("app.checkConnection") }}
            </button></template
          >
          <template v-else
            ><h3 class="title">{{ $t("app.unlockTitle") }}</h3>
            <p class="text-muted">
              {{ $t("app.unlockBody") }}
            </p>
            <form class="grid gap-3" @submit.prevent="unlock">
              <label class="field"
                >{{ $t("app.operatorToken")
                }}<input
                  data-testid="operator-token"
                  v-model="operatorToken"
                  type="password"
                  required
                  autocomplete="off"
                  placeholder="BUDDY_OPERATOR_TOKEN"
                  :disabled="operator.status === 'checking'" /></label
              ><button
                data-testid="operator-unlock"
                class="btn btn-primary"
                :disabled="!operatorToken.trim() || operator.status === 'checking'"
              >
                {{ operator.status === "checking" ? $t("app.checking") : $t("app.unlockTitle") }}
              </button>
            </form></template
          >
        </div>
        <template v-else>
          <p
            data-testid="operator-stale"
            v-if="protectedPage && operator.status === 'stale'"
            class="alert mb-4"
          >
            {{ $t("app.staleSnapshot") }}
          </p>
          <div
            v-if="page === 'Tasks'"
            class="grid gap-4 xl:grid-cols-[minmax(280px,360px)_minmax(0,1fr)]"
          >
            <aside class="self-start grid gap-3 xl:sticky xl:top-4">
              <StopInteractions @review="select" />
              <TaskComposer :preferred-thread="preferredThread" @queued="select" /><button
                class="btn"
                :disabled="!operator.canMutate"
                @click="navigate('Teams')"
              >
                {{ $t("app.buildTeam") }}
              </button>
            </aside>
            <TaskWorkspace
              :selected="selected"
              @select="select"
              @approvals="navigate('Approvals')"
            />
          </div>
          <ThreadsView
            v-else-if="page === 'Conversations'"
            :selected="selectedConversation"
            @select="selectedConversation = $event"
            @use="useThread"
            @task="select"
          />
          <div v-else-if="page === 'Teams'" class="grid gap-4">
            <div
              v-if="operator.capabilities?.features.manual_composition"
              class="flex flex-wrap gap-2"
            >
              <button
                class="btn"
                data-testid="team-legacy"
                :aria-pressed="teamMode === 'legacy'"
                @click="teamMode = 'legacy'"
              >
                {{ $t("app.teamLegacy") }}
              </button>
              <button
                class="btn"
                data-testid="team-composition"
                :aria-pressed="teamMode === 'composition'"
                @click="teamMode = 'composition'"
              >
                {{ $t("app.teamComposition") }}
              </button>
            </div>
            <CompositionBuilder
              v-if="
                teamMode === 'composition' && operator.capabilities?.features.manual_composition
              "
              @queued="select"
              @inspect="select"
            />
            <TeamBuilder v-else @queued="select" />
          </div>
          <section v-else-if="page === 'Schedules'" class="panel grid gap-4">
            <div>
              <h3 class="title">{{ $t("app.scheduledTitle") }}</h3>
              <p class="help mt-1">
                {{ $t("app.scheduledBody") }}
              </p>
            </div>
            <div v-if="!scheduled.length" class="empty">{{ $t("app.noFutureJobs") }}</div>
            <article
              v-for="job in scheduled"
              :key="job.id"
              :data-testid="'scheduled-' + job.id"
              class="flex flex-wrap items-center justify-between gap-3 border border-line rounded-lg p-3"
            >
              <div class="min-w-0">
                <p class="font-semibold break-words">{{ titleOf(job) }}</p>
                <p class="help">{{ formatTime(job.due) }}</p>
              </div>
              <button
                data-testid="scheduled-open"
                class="btn"
                @click="select(job.workflow || job.id)"
              >
                {{ $t("app.viewTask") }}
              </button>
            </article>
            <button class="btn btn-primary justify-self-start" @click="navigate('Tasks')">
              {{ $t("app.createScheduled") }}
            </button>
          </section>
          <ApprovalInbox v-else-if="page === 'Approvals'" />
          <ObserverView v-else-if="page === 'Observer'" />
          <SettingsView v-else />
        </template>
      </main>
    </div>
  </div>
</template>
