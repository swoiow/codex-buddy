<script setup lang="ts">
import { onMounted, ref, shallowRef } from "vue";
import { useI18n } from "vue-i18n";
import { useOperatorStore } from "../stores/operator";

const { t } = useI18n();
const operator = useOperatorStore();
const registration = shallowRef<ServiceWorkerRegistration>();
const subscription = shallowRef<PushSubscription | null>(null);
const publicKey = ref("");
const busy = ref(false);
const message = ref("");
const supported = window.isSecureContext && "serviceWorker" in navigator && "PushManager" in window;

function decodePublicKey(value: string): Uint8Array<ArrayBuffer> {
  const padded =
    value.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (value.length % 4)) % 4);
  return Uint8Array.from(atob(padded), (char) => char.charCodeAt(0));
}

async function prepare() {
  if (!supported) return;
  try {
    await navigator.serviceWorker.register("/sw.js", { scope: "/" });
    registration.value = await navigator.serviceWorker.ready;
    subscription.value = await registration.value.pushManager.getSubscription();
    publicKey.value = (await operator.readPushKey())?.public_key ?? "";
  } catch {
    message.value = t("conversations.push.setupUnavailable");
  }
}
onMounted(prepare);

async function subscribe() {
  if (!operator.canMutate || busy.value || !registration.value || !publicKey.value) return;
  busy.value = true;
  message.value = "";
  try {
    // The browser permission prompt must originate from this user gesture.
    const sub =
      subscription.value ??
      (await registration.value.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: decodePublicKey(publicKey.value),
      }));
    subscription.value = sub;
    const data = sub.toJSON();
    if (!data.endpoint || !data.keys) throw new Error("Missing subscription fields");
    const result = await operator.mutate(
      "notifications/subscribe",
      { endpoint: data.endpoint, keys: data.keys },
      t("conversations.push.registeredNotice"),
    );
    if (result) message.value = t("conversations.push.registeredMessage");
  } catch {
    message.value = t("conversations.push.subscribeFailed");
  } finally {
    busy.value = false;
  }
}

async function unsubscribe() {
  if (!operator.canMutate || busy.value || !subscription.value) return;
  busy.value = true;
  message.value = "";
  try {
    const sub = subscription.value;
    const result = await operator.mutate(
      "notifications/unsubscribe",
      { endpoint: sub.endpoint },
      t("conversations.push.removedNotice"),
    );
    if (!result) return;
    await sub.unsubscribe();
    subscription.value = null;
    message.value = t("conversations.push.disabledMessage");
  } catch {
    message.value = t("conversations.push.removalRetry");
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="panel grid gap-3" data-testid="push-settings">
    <h2 class="title">{{ $t("conversations.push.deviceNotifications") }}</h2>
    <p class="help">{{ $t("conversations.push.iphoneHelp") }}</p>
    <p v-if="!supported" class="help" data-testid="push-unsupported">
      {{ $t("conversations.push.unsupported") }}
    </p>
    <button
      v-if="supported && !publicKey"
      class="btn"
      :disabled="!operator.canMutate"
      @click="prepare"
    >
      {{ $t("conversations.push.checkSetup") }}
    </button>
    <button
      class="btn btn-primary"
      data-testid="push-subscribe"
      :disabled="!operator.canMutate || busy || !registration || !publicKey"
      @click="subscribe"
    >
      {{ subscription ? $t("conversations.push.registerAgain") : $t("conversations.push.enable") }}
    </button>
    <button
      v-if="subscription"
      class="btn"
      data-testid="push-unsubscribe"
      :disabled="!operator.canMutate || busy"
      @click="unsubscribe"
    >
      {{ $t("conversations.push.disable") }}
    </button>
    <p v-if="message" role="status" class="help">{{ message }}</p>
  </section>
</template>
