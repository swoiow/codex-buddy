<script setup lang="ts">
import { computed, ref } from "vue";
import { useObserverStore } from "../stores/observer";
import { useOperatorStore } from "../stores/operator";
import { formatTime, shortId } from "../domain/jobs";
import StatusPill from "./StatusPill.vue";
const observer = useObserverStore();
const operator = useOperatorStore();
// @AI/HUMAN Events carry no capture flag of their own. The backend only
// populates prompt/last_assistant_message/delta when server-side text
// capture is on, but an observer-only session cannot see that state, so —
// mirroring TaskDetail's captureAllowed — render streamed text only when
// the operator snapshot positively confirms capture; hide it when the
// capture state is unknown (defense in depth, not the primary gate).
const captureAllowed = computed(
  () => operator.status === "ready" && operator.snapshot?.capture_text === true,
);
const session = ref("");
const query = ref("");
const rows = computed(() =>
  observer.events
    .filter(
      (row) =>
        (!session.value || row.session_id === session.value) &&
        (!query.value || row.kind.toLowerCase().includes(query.value.toLowerCase())),
    )
    .slice(-200)
    .reverse(),
);
</script>
<template>
  <section class="panel grid gap-4">
    <div class="flex flex-wrap justify-between items-start gap-3">
      <div>
        <h2 class="title">{{ $t("observer.title") }}</h2>
        <p class="help">{{ $t("observer.help") }}</p>
      </div>
      <StatusPill :state="observer.status" />
    </div>
    <div class="grid grid-cols-3 gap-3">
      <div class="rounded-lg bg-canvas p-3">
        <p class="help">{{ $t("observer.sessions") }}</p>
        <p class="text-xl font-semibold">{{ observer.sessions.length }}</p>
      </div>
      <div class="rounded-lg bg-canvas p-3">
        <p class="help">{{ $t("observer.buffer") }}</p>
        <p class="text-xl font-semibold">{{ observer.events.length }}</p>
      </div>
      <div class="rounded-lg bg-canvas p-3">
        <p class="help">{{ $t("observer.cursor") }}</p>
        <p class="text-xl font-semibold break-all">{{ observer.cursor }}</p>
      </div>
    </div>
    <div class="grid gap-3 sm:grid-cols-2">
      <label class="field"
        >{{ $t("observer.session")
        }}<select data-testid="observer-session" v-model="session">
          <option value="">{{ $t("observer.allSessions") }}</option>
          <option v-for="id in observer.sessions" :key="id" :value="id">
            {{ shortId(id) }}
          </option>
        </select></label
      ><label class="field"
        >{{ $t("observer.eventKind")
        }}<input
          data-testid="observer-kind"
          v-model="query"
          :placeholder="$t('observer.searchEventType')"
      /></label>
    </div>
    <p class="help">{{ $t("observer.showing") }}</p>
    <div v-if="!rows.length" class="empty">{{ $t("observer.noMatching") }}</div>
    <article
      v-for="row in rows"
      :key="row.seq"
      :data-testid="'event-' + row.seq"
      class="rounded-lg border border-line p-3 grid gap-1"
    >
      <div class="flex flex-wrap justify-between gap-2">
        <b class="break-all">{{ row.kind }}</b><span class="help"
          >#{{ row.seq }} · {{ formatTime(row.at) }}</span
        >
      </div>
      <p class="mono text-muted">
        {{ row.session_id }} · {{ row.turn_id || $t("observer.sessionFallback") }} ·
        {{ row.status || row.tool_name || row.agent_type || "" }}
      </p>
      <pre
        v-if="captureAllowed && (row.prompt || row.last_assistant_message || row.delta)"
        class="bg-canvas rounded-lg p-2"
        >{{ row.prompt || row.last_assistant_message || row.delta }}</pre>
    </article>
  </section>
</template>
