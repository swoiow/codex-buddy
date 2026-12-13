<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useOperatorStore } from "../stores/operator";
import { useConnectionStore } from "../stores/connection";
import { describeError } from "../api/client";
import type { FactEvidence } from "../types/operator";

const props = defineProps<{ reviewReference?: boolean; remaining?: number }>();
const emit = defineEmits<{ reference: [value: string] }>();
const { t } = useI18n();
const operator = useOperatorStore();
const connection = useConnectionStore();
const provider = ref("");
const argumentsText = ref("{}");
const fact = ref<FactEvidence | null>(null);
const error = ref("");
const busy = ref(false);
let generation = 0;
const allowed = computed(
  () =>
    operator.capabilities?.features.facts === true &&
    operator.status === "ready" &&
    connection.writeEnabled,
);
const reference = computed(() =>
  fact.value
    ? t("conversations.facts.reference", {
        provider: fact.value.provider,
        tool: fact.value.tool,
        retrievedAt: fact.value.retrieved_at,
        sha256: fact.value.sha256,
      })
    : "",
);
function reset() {
  generation++;
  fact.value = null;
  error.value = "";
  busy.value = false;
}
watch(allowed, (value) => {
  if (!value) {
    reset();
    provider.value = "";
    argumentsText.value = "{}";
  }
});
watch(provider, reset);
onUnmounted(() => {
  generation++;
});
async function retrieve() {
  if (!allowed.value || !provider.value || busy.value) return;
  const current = ++generation;
  fact.value = null;
  error.value = "";
  busy.value = true;
  try {
    const args: unknown = JSON.parse(argumentsText.value);
    if (!args || typeof args !== "object" || Array.isArray(args)) throw new SyntaxError();
    const result = await operator.readFact(provider.value, args);
    if (current === generation) fact.value = result;
  } catch (cause) {
    if (current === generation)
      error.value =
        cause instanceof SyntaxError
          ? t("conversations.facts.argumentsError")
          : describeError(cause);
  } finally {
    if (current === generation) busy.value = false;
  }
}
function addReference() {
  if (
    props.reviewReference &&
    allowed.value &&
    operator.canMutate &&
    reference.value &&
    reference.value.length <= (props.remaining ?? 0)
  )
    emit("reference", reference.value);
}
</script>
<template>
  <section data-testid="fact-panel" class="panel grid gap-3">
    <h3 class="section-title">{{ $t("conversations.facts.externalFacts") }}</h3>
    <p class="help">{{ $t("conversations.facts.readAllowlisted") }}</p>
    <div v-if="!operator.providers.length" class="empty">
      {{ $t("conversations.facts.noProviders") }}
    </div>
    <form v-else @submit.prevent="retrieve" class="grid gap-3">
      <label class="field"
        >{{ $t("conversations.facts.provider")
        }}<select data-testid="fact-provider" v-model="provider" :disabled="busy || !allowed">
          <option value="">{{ $t("conversations.facts.selectProvider") }}</option>
          <option v-for="p in operator.providers" :key="p.name" :value="p.name">
            {{ p.name }} · {{ p.tool }}
          </option>
        </select></label
      >
      <label class="field"
        >{{ $t("conversations.facts.toolArguments")
        }}<textarea
          data-testid="fact-arguments"
          v-model="argumentsText"
          rows="4"
          :disabled="busy || !allowed"
        ></textarea>
      </label>
      <button data-testid="read-fact" class="btn" :disabled="!allowed || !provider || busy">
        {{ busy ? $t("conversations.facts.reading") : $t("conversations.facts.readFact") }}
      </button>
    </form>
    <p data-testid="fact-error" v-if="error" class="error" role="alert">
      {{ error }}
    </p>
    <div data-testid="fact-result" v-if="fact && allowed" class="grid gap-2">
      <p class="help">{{ fact.provider }} / {{ fact.tool }} · {{ fact.retrieved_at }}</p>
      <p class="mono break-all" data-testid="fact-digest">
        {{ $t("conversations.facts.digest", { sha256: fact.sha256 }) }}
      </p>
      <pre class="rounded-lg bg-canvas p-3 max-h-96 overflow-auto">{{
        JSON.stringify(fact.data, null, 2)
      }}</pre>
      <button
        v-if="reviewReference"
        type="button"
        data-testid="fact-reference"
        class="btn"
        :disabled="!operator.canMutate || reference.length > (remaining ?? 0)"
        @click="addReference"
      >
        {{ $t("conversations.facts.addDigest") }}
      </button>
      <p v-if="reviewReference" class="help">{{ $t("conversations.facts.referenceHelp") }}</p>
    </div>
  </section>
</template>
