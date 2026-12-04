<script setup lang="ts">
import { ref } from 'vue'
import type { TeamWorkflow } from '../types/operator'

defineProps<{ enabled: boolean; workflows: TeamWorkflow[]; busy: boolean }>()
const emit = defineEmits<{ submit: [manifest: string] }>()
const manifest = ref('')
</script>

<template>
  <section class="panel">
    <h3>Dynamic team workflows</h3>
    <p>Independent threads per step, existing DAG and manual acceptance. Read-only execution mode.</p>
    <form v-if="enabled" @submit.prevent="emit('submit', manifest)">
      <label>Workflow DAG
        <textarea v-model="manifest" required placeholder="Paste examples/dynamic-team.json" />
      </label>
      <button :disabled="busy || !manifest.trim()" type="submit">Provision and queue team</button>
    </form>
    <p v-else>Enable a local dynamic workspace in server TOML to provision teams.</p>
    <article v-for="workflow in workflows" :key="workflow.id">
      <b>{{ workflow.state }} · {{ workflow.id }}</b>
      <small v-for="thread in workflow.threads" :key="thread.step">
        {{ thread.step }} · {{ thread.state }} · {{ thread.thread_id || 'Unallocated' }}
      </small>
    </article>
  </section>
</template>

<style scoped>
.panel{border-top:1px solid #ccd4df;padding:12px 0}
label{display:grid;gap:8px;margin-bottom:10px}textarea{min-height:110px;font:inherit;padding:8px}
</style>
