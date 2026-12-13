<script setup lang="ts">
import { computed } from "vue";
import { useI18n } from "vue-i18n";
const props = defineProps<{ state: string; label?: string }>();
const { t, te } = useI18n();
const text = computed(
  () => props.label ?? (te("status." + props.state) ? t("status." + props.state) : props.state),
);
const tone = computed(() => {
  if (
    ["accepted", "completed", "connected", "online", "ready", "submitted", "complete"].includes(
      props.state,
    )
  )
    return "bg-emerald-50 text-emerald-800";
  if (["running", "dispatching", "connecting", "checking", "authenticating"].includes(props.state))
    return "bg-sky-50 text-sky-800";
  if (
    ["verifying", "uncertain", "stale", "reconnecting", "partial", "mixed", "queued"].includes(
      props.state,
    )
  )
    return "bg-amber-50 text-amber-900";
  if (["failed", "rejected", "offline", "unavailable", "blocked"].includes(props.state))
    return "bg-red-50 text-red-800";
  return "bg-slate-100 text-slate-600";
});
</script>
<template>
  <span
    class="inline-flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium"
    :class="tone"
  >
    <span aria-hidden="true" class="size-1.5 rounded-full bg-current"></span>{{ text }}
  </span>
</template>
