<script setup lang="ts">
import { ref } from "vue";
import { useConnectionStore } from "../stores/connection";
import { useOperatorStore } from "../stores/operator";
import { useObserverStore } from "../stores/observer";
import FactPanel from "./FactPanel.vue";
import StatusPill from "./StatusPill.vue";
import ThreadControls from "./ThreadControls.vue";
import PushSettings from "./PushSettings.vue";
const connection = useConnectionStore();
const operator = useOperatorStore();
const observer = useObserverStore();
const observerToken = ref("");
function connect() {
  observer.connect(observerToken.value);
  observerToken.value = "";
}
</script>
<template>
  <div class="grid gap-4 lg:grid-cols-2">
    <section class="panel grid gap-3 self-start">
      <h2 class="title">{{ $t("settings.title") }}</h2>
      <div class="flex justify-between items-center">
        <span>{{ $t("settings.backend") }}</span><StatusPill :state="connection.status" />
      </div>
      <div class="flex justify-between items-center">
        <span>{{ $t("settings.serverMode") }}</span><StatusPill
          :state="connection.writeEnabled ? 'ready' : 'idle'"
          :label="
            connection.status === 'online'
              ? connection.health?.mode
                ? $t('status.' + connection.health.mode)
                : $t('app.unknown')
              : $t('app.unavailable')
          "
        />
      </div>
      <div
        v-if="connection.health?.blocked_threads"
        class="flex justify-between items-center"
        data-testid="health-blocked-threads"
      >
        <span>{{ $t("settings.blockedThreads") }}</span><StatusPill
          state="blocked"
          :label="$t('settings.blockedCount', { count: connection.health.blocked_threads })"
        />
      </div>
      <div class="flex justify-between items-center" data-testid="codex-version">
        <span>{{ $t("settings.codexVersion") }}</span><StatusPill
          :state="
            !connection.health?.codex
              ? 'idle'
              : connection.health.codex.verified
                ? 'ready'
                : 'blocked'
          "
          :label="
            !connection.health?.codex
              ? $t('settings.codexNotObserved')
              : connection.health.codex.verified
                ? $t('settings.codexVerified', {
                    version: connection.health.codex.version ?? $t('app.unknown'),
                  })
                : $t('settings.codexUnverified', {
                    version: connection.health.codex.version ?? $t('app.unknown'),
                  })
          "
        />
      </div>
      <p v-if="connection.health?.codex && !connection.health.codex.verified" class="help">
        {{ $t("settings.codexUnverifiedHelp") }}
      </p>
      <p class="help">
        {{ $t("settings.tokensHelp") }}
      </p>
      <button class="btn" data-testid="check-backend" @click="connection.refresh()">
        {{ $t("settings.checkBackend") }}
      </button>
      <div class="border-t border-line pt-3">
        <div class="flex justify-between items-center gap-2 mb-3">
          <h3 class="section-title">{{ $t("settings.observer") }}</h3>
          <StatusPill :state="observer.status" />
        </div>
        <form class="grid gap-2" @submit.prevent="connect">
          <label class="field"
            >{{ $t("settings.observerToken")
            }}<input
              data-testid="observer-token"
              v-model="observerToken"
              type="password"
              autocomplete="off"
              required
              placeholder="BUDDY_READ_TOKEN"
          /></label>
          <div class="flex flex-wrap gap-2">
            <button
              data-testid="connect-observer"
              class="btn btn-primary"
              :disabled="!observerToken.trim() || connection.status !== 'online'"
            >
              {{ $t("settings.connectObserver") }}</button><button
              data-testid="disconnect-observer"
              class="btn"
              type="button"
              @click="observer.disconnect()"
            >
              {{ $t("settings.disconnect") }}</button
            ><button
              data-testid="clear-observer"
              class="btn"
              type="button"
              @click="observer.clear()"
            >
              {{ $t("settings.clearBuffer") }}
            </button>
          </div>
        </form>
        <p v-if="observer.detail" class="help mt-2" role="status">
          {{ observer.detail }}
        </p>
        <p class="help mt-2">
          {{ $t("settings.operatorTokenSeparate") }}
        </p>
      </div>
      <div v-if="operator.hasSession" class="border-t border-line pt-3">
        <h3 class="section-title mb-2">{{ $t("settings.operator") }}</h3>
        <button data-testid="lock-operator" class="btn" @click="operator.lock()">
          {{ $t("settings.lockOperator") }}
        </button>
      </div>
    </section>
    <ThreadControls v-if="operator.hasSession" />
    <PushSettings v-if="operator.capabilities?.features.web_push" />
    <section v-if="operator.capabilities" class="panel grid gap-3 lg:col-span-2">
      <h2 class="title">{{ $t("settings.workspacesTitle") }}</h2>
      <p class="help">
        {{ $t("settings.workspacesHelp") }}
      </p>
      <div v-if="!operator.capabilities.workspaces.length" class="empty">
        {{ $t("settings.noWorkspaces") }}
      </div>
      <div
        v-for="item in operator.capabilities.workspaces"
        :key="item.id"
        class="flex justify-between items-center rounded-lg border border-line p-3"
      >
        <span>{{ item.label }}</span><StatusPill
          state="idle"
          :label="$te('status.' + item.policy) ? $t('status.' + item.policy) : item.policy"
        />
      </div>
      <p class="help">
        {{ $t("settings.workspacesNote") }}
      </p>
    </section>
    <FactPanel v-if="operator.hasSession" class="lg:col-span-2" />
  </div>
</template>
