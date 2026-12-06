<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useOperatorStore } from '../stores/operator'
import { describeError } from '../api/client'
import type { ModelSelection, RuntimeModel } from '../types/operator'

const selected = defineModel<ModelSelection | undefined>({ required: true })
const ready = defineModel<boolean>('ready', { required: true })
const operator = useOperatorStore()
const provider = ref('')
const model = ref('')
const models = ref<RuntimeModel[]>([])
const loading = ref(false)
const error = ref('')
let request: AbortController | undefined
const providers = computed(() => operator.capabilities?.model_providers ?? [])

watch([provider, model], () => {
  selected.value = model.value ? { model: model.value, provider: provider.value || null } : undefined
  ready.value = !provider.value || Boolean(model.value && models.value.some(item => item.model === model.value))
}, { flush: 'sync', immediate: true })

async function discover() {
  request?.abort()
  const controller = new AbortController()
  request = controller
  loading.value = true
  error.value = ''
  try {
    const catalog = await operator.readModels(provider.value || null, controller.signal)
    if (controller !== request) return
    models.value = catalog?.models ?? []
    if (!catalog) error.value = 'Runtime catalog unavailable.'
    if (model.value && !models.value.some(item => item.model === model.value)) model.value = ''
  } catch (cause) {
    if (controller !== request) return
    models.value = []
    model.value = ''
    error.value = describeError(cause)
  } finally {
    if (controller === request) { loading.value = false; request = undefined }
  }
}
watch(provider, () => {
  model.value = ''
  models.value = []
  void discover()
})
onUnmounted(() => { request?.abort(); request = undefined; selected.value = undefined; ready.value = true })
</script>

<template>
  <div class="grid gap-2 rounded-lg border border-line p-3">
    <h4 class="section-title">Runtime selection</h4>
    <label class="field">Provider
      <select v-model="provider" data-testid="model-provider" :disabled="!operator.canMutate">
        <option value="">Configured runtime default</option>
        <option v-for="item in providers" :key="item" :value="item">{{ item }}</option>
      </select>
    </label>
    <div class="flex gap-2 items-end">
      <label class="field flex-1 min-w-0">Model
        <select v-model="model" data-testid="runtime-model" :disabled="loading || !operator.canMutate">
          <option value="">{{ provider ? 'Select a discovered model' : 'Runtime default' }}</option>
          <option v-for="item in models" :key="item.model" :value="item.model">{{ item.label }}{{ item.default ? ' (default)' : '' }}</option>
        </select>
      </label>
      <button type="button" class="btn shrink-0" data-testid="discover-models" :disabled="loading || !operator.canMutate" @click="discover">{{ loading ? 'Loading…' : 'Discover' }}</button>
    </div>
    <p v-if="error" data-testid="model-discovery-error" class="error" role="alert">{{ error }}</p>
    <p class="help">Explicit selections are retained for the new thread. Catalog membership does not prove inference access.</p>
  </div>
</template>
