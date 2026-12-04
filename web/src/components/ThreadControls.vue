<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { ThreadState } from '../types/operator'

const props = defineProps<{ threads: ThreadState[]; busy: boolean }>()
const emit = defineEmits<{
  control: [thread: ThreadState, action: 'steer' | 'interrupt', text?: string]
}>()
const selected = ref('')
const text = ref('')
const target = computed(() => props.threads.find(thread => thread.thread_id === selected.value))
watch(target, current => {
  if (!current) selected.value = ''
})
function steer() {
  if (target.value?.active_turn && text.value.trim()) {
    emit('control', target.value, 'steer', text.value)
  }
}
function interrupt() {
  if (target.value?.active_turn && window.confirm('Interrupt the displayed active turn?')) {
    emit('control', target.value, 'interrupt')
  }
}
</script>

<template>
  <section class="panel">
    <h3>Owned threads · {{ threads.length }} connected</h3>
    <select v-model="selected">
      <option value="">Select an owned thread</option>
      <option v-for="thread in threads" :key="thread.thread_id" :value="thread.thread_id">
        {{ thread.thread_id }} · {{ thread.busy ? 'Busy' : 'Idle' }}
      </option>
    </select>
    <p v-if="target">Active turn: {{ target.active_turn || 'No observed active turn' }}</p>
    <form v-if="target?.active_turn" @submit.prevent="steer">
      <label>Steering input
        <textarea v-model="text" maxlength="16000" required />
      </label>
      <div class="toolbar">
        <button type="submit" :disabled="busy || !text.trim()">Steer active turn</button>
        <button type="button" :disabled="busy" @click="interrupt">Interrupt</button>
      </div>
    </form>
    <small>Commands target an exact turn; acknowledgment is not runtime completion.</small>
  </section>
</template>

<style scoped>
.panel{border-top:1px solid #ccd4df;padding:12px 0}
label{display:grid;gap:8px}textarea{min-height:70px;padding:8px;font:inherit}
</style>
