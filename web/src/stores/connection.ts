import { computed, ref } from "vue";
import { defineStore } from "pinia";
import { healthRequest } from "../api/client";
import type { Health } from "../types/operator";

export const useConnectionStore = defineStore("connection", () => {
  const health = ref<Health | null>(null);
  const status = ref<"checking" | "online" | "offline">("checking");
  const writeEnabled = computed(
    () => status.value === "online" && health.value?.mode === "write-enabled",
  );
  let current: AbortController | undefined;

  async function refresh() {
    if (current) return;
    const controller = new AbortController();
    current = controller;
    const timer = setTimeout(() => controller.abort(), 3500);
    try {
      const result = await healthRequest(controller.signal);
      if (current !== controller) return;
      if (result.status !== "ok" || !["read-only", "write-enabled"].includes(result.mode))
        throw new Error("Invalid health");
      // Same identity stabilization as the operator poll: an unchanged
      // health payload must not re-render the shell every tick.
      if (JSON.stringify(health.value) !== JSON.stringify(result)) health.value = result;
      status.value = "online";
    } catch {
      if (current === controller) status.value = "offline";
    } finally {
      clearTimeout(timer);
      if (current === controller) current = undefined;
    }
  }

  function stop() {
    current?.abort();
    current = undefined;
  }
  return { health, status, writeEnabled, refresh, stop };
});
