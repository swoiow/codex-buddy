<script setup lang="ts">
import type { ApprovalRecord, ApprovalRequest } from '../types/operator'

defineProps<{ pending: ApprovalRequest[]; history: ApprovalRecord[]; busy: boolean }>()
const emit = defineEmits<{
  decide: [request: ApprovalRequest, decision: 'accept' | 'decline']
}>()
function decide(request: ApprovalRequest, decision: 'accept' | 'decline') {
  if (decision === 'accept' && !window.confirm(
    'Approve this exact displayed request once? Review all parameters before proceeding.',
  )) return
  emit('decide', request, decision)
}
</script>

<template>
  <section class="panel">
    <h3>Approval inbox · {{ pending.length }} pending</h3>
    <p>Explicit decisions only. Requests expire to decline; no session-wide grants.</p>
    <article v-for="item in pending" :key="item.id">
      <b>{{ item.method }}</b>
      <small>{{ item.thread_id }} · {{ item.turn_id }} · {{ item.expires_in }}s remaining at last refresh</small>
      <pre>{{ JSON.stringify(item.params, null, 2) }}</pre>
      <small class="digest">Request SHA-256: {{ item.digest }}</small>
      <div class="toolbar">
        <button :disabled="busy" @click="decide(item, 'decline')">Decline</button>
        <button :disabled="busy" @click="decide(item, 'accept')">Approve once</button>
      </div>
    </article>
    <details v-if="history.length">
      <summary>Recent decisions (metadata only)</summary>
      <article v-for="item in history.slice(0, 20)" :key="item.id">
        <b>{{ item.state }} · {{ item.decision || 'undecided' }}</b>
        <small>{{ item.method }} · {{ item.thread_id }}</small>
      </article>
    </details>
  </section>
</template>

<style scoped>
.panel{border-top:1px solid #ccd4df;padding:12px 0}.digest{overflow-wrap:anywhere}
pre{max-height:300px;overflow:auto}
</style>
