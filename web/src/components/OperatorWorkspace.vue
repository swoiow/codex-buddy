<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { operatorRequest } from '../api/client'
import type { ApprovalRecord, ApprovalRequest, TeamWorkflow, ThreadState } from '../types/operator'
import ApprovalInbox from './ApprovalInbox.vue'
import TeamWorkflowPanel from './TeamWorkflowPanel.vue'
import ThreadControls from './ThreadControls.vue'

const props = defineProps<{ token: string }>()
const emit = defineEmits<{ changed: [] }>()
const threads = ref<ThreadState[]>([])
const pending = ref<ApprovalRequest[]>([])
const history = ref<ApprovalRecord[]>([])
const workflows = ref<TeamWorkflow[]>([])
const enabled = ref(false)
const busy = ref(false)
const error = ref('')
const message = ref('')
let timer: ReturnType<typeof setTimeout> | undefined
let read: AbortController | undefined
let active = false
let revision = 0

async function refresh() {
  if (!active || read) return
  const controller = new AbortController()
  read = controller
  const current = ++revision
  try {
    const [t, a, w] = await Promise.all([
      operatorRequest<{ threads: ThreadState[] }>(props.token, 'threads', undefined, controller.signal),
      operatorRequest<{ pending: ApprovalRequest[]; history: ApprovalRecord[] }>(
        props.token, 'approvals', undefined, controller.signal,
      ),
      operatorRequest<{ enabled: boolean; workflows: TeamWorkflow[] }>(
        props.token, 'teams/dynamic', undefined, controller.signal,
      ),
    ])
    if (active && current === revision) {
      threads.value = t.threads
      pending.value = a.pending
      history.value = a.history
      workflows.value = w.workflows
      enabled.value = w.enabled
      error.value = ''
    }
  } catch (cause) {
    if (active && current === revision) {
      pending.value = []
      threads.value = []
      error.value = String(cause)
    }
  } finally {
    if (read === controller) read = undefined
    if (active) {
      clearTimeout(timer)
      timer = setTimeout(refresh, 2500)
    }
  }
}
async function execute(path: string, body: object, description: string) {
  if (busy.value || !active) return
  busy.value = true
  message.value = ''
  error.value = ''
  // Invalidate a snapshot that might still display a resolved request.
  revision++
  read?.abort()
  read = undefined
  try {
    await operatorRequest(props.token, path, body)
    if (active) {
      message.value = description
      emit('changed')
    }
  } catch (cause) {
    if (active) error.value = String(cause) + '; refresh before repeating an action.'
  } finally {
    busy.value = false
    if (active) void refresh()
  }
}
function decide(request: ApprovalRequest, decision: 'accept' | 'decline') {
  return execute('approvals/decide', {
    id: request.id, digest: request.digest, decision,
  }, 'Decision recorded; runtime delivery is tracked separately.')
}
function control(thread: ThreadState, action: 'steer' | 'interrupt', text?: string) {
  if (!thread.active_turn) return
  return execute('turns/control', {
    thread_id: thread.thread_id, turn_id: thread.active_turn, action, text,
  }, 'Control acknowledged; wait for the next runtime event.')
}
function submit(manifest: string) {
  try {
    const body = JSON.parse(manifest)
    if (!window.confirm('Authorize these dynamic team steps for execution?')) return
    return execute('teams/dynamic', body, 'Workflow preparation queued.')
  } catch {
    error.value = 'Invalid workflow JSON.'
  }
}
onMounted(() => { active = true; void refresh() })
onUnmounted(() => { active = false; revision++; clearTimeout(timer); read?.abort() })
</script>

<template>
  <section class="workspace">
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="message" role="status">{{ message }}</p>
    <ApprovalInbox :pending="pending" :history="history" :busy="busy" @decide="decide" />
    <ThreadControls :threads="threads" :busy="busy" @control="control" />
    <TeamWorkflowPanel :enabled="enabled" :workflows="workflows" :busy="busy" @submit="submit" />
  </section>
</template>
