<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useOperatorStore } from "../stores/operator";
import { describeError } from "../api/client";
import type { ModelSelection, RuntimeModel } from "../types/operator";

const selected = defineModel<ModelSelection | undefined>({ required: true });
const ready = defineModel<boolean>("ready", { required: true });
const props = defineProps<{ help?: string }>();
const { t } = useI18n();
const operator = useOperatorStore();
const provider = computed({
  get: () => selected.value?.provider ?? "",
  set: (value: string) => {
    selected.value = value ? { provider: value, model: "" } : undefined;
  },
});
const model = computed({
  get: () => selected.value?.model ?? "",
  set: (value: string) => {
    // Effort levels are published per model; changing model resets the
    // level to inherit rather than carrying a possibly unsupported one.
    selected.value =
      value || provider.value
        ? { model: value, provider: provider.value || null, effort: null }
        : undefined;
  },
});
const effort = computed({
  get: () => selected.value?.effort ?? "",
  set: (value: string) => {
    if (!selected.value?.model) return;
    selected.value = { ...selected.value, effort: value || null };
  },
});
const selectedEntry = computed(() => models.value.find((item) => item.model === model.value));
const effortOptions = computed(() => selectedEntry.value?.efforts ?? []);
const models = ref<RuntimeModel[]>([]);
const loading = ref(false);
const error = ref("");
let request: AbortController | undefined;
const providers = computed(() => operator.capabilities?.model_providers ?? []);
const providerAvailable = computed(
  () => !provider.value || providers.value.includes(provider.value),
);
const selectionEnabled = computed(() => operator.capabilities?.features.model_selection === true);
const invalidated = computed(() =>
  Boolean(model.value && !models.value.some((item) => item.model === model.value)),
);

watch(
  [provider, model, effort, models, loading, providerAvailable, selectionEnabled],
  () => {
    ready.value =
      !loading.value &&
      ((!provider.value && !model.value) ||
        (selectionEnabled.value &&
          providerAvailable.value &&
          Boolean(
            model.value &&
            selectedEntry.value &&
            (!effort.value || effortOptions.value.includes(effort.value)),
          )));
  },
  { flush: "sync", immediate: true },
);

async function discover() {
  request?.abort();
  if (!selectionEnabled.value || !providerAvailable.value) {
    request = undefined;
    models.value = [];
    loading.value = false;
    error.value = t("conversations.model.providerUnavailableError");
    return;
  }
  const controller = new AbortController();
  request = controller;
  loading.value = true;
  error.value = "";
  try {
    const catalog = await operator.readModels(provider.value || null, controller.signal);
    if (controller !== request) return;
    models.value = catalog?.models ?? [];
    if (!catalog) error.value = t("conversations.model.catalogUnavailable");
    else if (model.value && !catalog.models.some((item) => item.model === model.value))
      error.value = t("conversations.model.modelUnavailableError");
  } catch (cause) {
    if (controller !== request) return;
    models.value = [];
    error.value = describeError(cause);
  } finally {
    if (controller === request) {
      loading.value = false;
      request = undefined;
    }
  }
}
watch(
  provider,
  () => {
    models.value = [];
    void discover();
  },
  { flush: "sync" },
);
function resetSelection() {
  selected.value = undefined;
  request?.abort();
  request = undefined;
  loading.value = false;
  models.value = [];
  error.value = "";
}
onMounted(() => {
  if (selected.value) void discover();
});
onUnmounted(() => {
  request?.abort();
  request = undefined;
});
</script>

<template>
  <div class="grid gap-2 rounded-lg border border-line p-3">
    <h4 class="section-title">{{ $t("conversations.model.runtimeSelection") }}</h4>
    <label class="field"
      >{{ $t("conversations.model.provider") }}
      <select
        v-model="provider"
        data-testid="model-provider"
        :disabled="!operator.canMutate || !selectionEnabled"
      >
        <option value="">{{ $t("conversations.model.configuredDefault") }}</option>
        <option v-if="!providerAvailable" :value="provider" disabled>
          {{ $t("conversations.model.providerUnavailableOption", { provider }) }}
        </option>
        <option v-for="item in providers" :key="item" :value="item">
          {{ item }}
        </option>
      </select>
    </label>
    <div class="flex gap-2 items-end">
      <label class="field flex-1 min-w-0"
        >{{ $t("conversations.model.model") }}
        <select
          v-model="model"
          data-testid="runtime-model"
          :disabled="loading || !operator.canMutate || !selectionEnabled || !providerAvailable"
        >
          <option value="">
            {{
              provider
                ? $t("conversations.model.selectDiscovered")
                : $t("conversations.model.runtimeDefault")
            }}
          </option>
          <option v-if="invalidated" :value="model" disabled>
            {{
              loading
                ? $t("conversations.model.modelCheckingOption", { model })
                : $t("conversations.model.modelUnavailableOption", { model })
            }}
          </option>
          <option v-for="item in models" :key="item.model" :value="item.model">
            {{
              item.default
                ? $t("conversations.model.defaultOption", { label: item.label })
                : item.label
            }}
          </option>
        </select>
      </label>
      <button
        type="button"
        class="btn shrink-0"
        data-testid="discover-models"
        :disabled="loading || !operator.canMutate || !selectionEnabled || !providerAvailable"
        @click="discover"
      >
        {{ loading ? $t("common.loading") : $t("conversations.model.discover") }}
      </button>
    </div>
    <label v-if="model && effortOptions.length" class="field">
      {{ $t("conversations.model.effort") }}
      <select
        v-model="effort"
        data-testid="reasoning-effort"
        :disabled="loading || !operator.canMutate || !selectionEnabled"
      >
        <option value="">
          {{
            selectedEntry?.default_effort
              ? $t("conversations.model.effortDefault", {
                  effort: selectedEntry.default_effort,
                })
              : $t("conversations.model.effortInherit")
          }}
        </option>
        <option v-for="item in effortOptions" :key="item" :value="item">
          {{
            item === selectedEntry?.default_effort
              ? $t("conversations.model.defaultOption", { label: item })
              : item
          }}
        </option>
      </select>
    </label>
    <button
      v-if="selected"
      type="button"
      class="btn"
      data-testid="reset-model-selection"
      :disabled="!operator.canMutate"
      @click="resetSelection"
    >
      {{ $t("conversations.model.clearSelection") }}
    </button>
    <p v-if="error" data-testid="model-discovery-error" class="error" role="alert">
      {{ error }}
    </p>
    <p class="help">{{ props.help ?? $t("conversations.model.explicitHelp") }}</p>
  </div>
</template>
