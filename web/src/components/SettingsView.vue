<script setup lang="ts">
import { ref, watch } from 'vue'
import { useConnectionStore } from '../stores/connection'
import { useOperatorStore } from '../stores/operator'
import { useObserverStore } from '../stores/observer'
import { describeError } from '../api/client'
import StatusPill from './StatusPill.vue'
import ThreadControls from './ThreadControls.vue'
const connection=useConnectionStore()
const operator=useOperatorStore()
const observer=useObserverStore()
const observerToken=ref('')
const provider=ref('')
const argumentsText=ref('{}')
const fact=ref<Record<string,unknown>|null>(null)
const factError=ref('')
const factBusy=ref(false)
let factGeneration=0
watch(()=>[operator.status,operator.capabilities?.features.facts],()=>{if(operator.status!=='ready'||!operator.capabilities?.features.facts){factGeneration++;fact.value=null;factBusy.value=false;provider.value='';factError.value=''}})
watch(provider,()=>{factGeneration++;fact.value=null;factError.value='';factBusy.value=false})
function connect(){observer.connect(observerToken.value);observerToken.value=''}
async function readFact(){
  if(!operator.capabilities?.features.facts||!provider.value||operator.status!=='ready'||!connection.writeEnabled||factBusy.value)return
  const current=++factGeneration
  factBusy.value=true;factError.value='';fact.value=null
  try{
    const args:unknown=JSON.parse(argumentsText.value)
    if(!args||typeof args!=='object'||Array.isArray(args))throw new SyntaxError()
    const result=await operator.readFact(provider.value,args)
    if(current===factGeneration)fact.value=result
  }catch(cause){if(current===factGeneration)factError.value=cause instanceof SyntaxError?'Tool arguments must be a JSON object.':describeError(cause)}
  finally{if(current===factGeneration)factBusy.value=false}
}
</script>
<template>
  <div class="grid gap-4 lg:grid-cols-2">
    <section class="panel grid gap-3 self-start"><h2 class="title">Connection & credentials</h2><div class="flex justify-between items-center"><span>Backend</span><StatusPill :state="connection.status"/></div><div class="flex justify-between items-center"><span>Server mode</span><StatusPill :state="connection.writeEnabled?'ready':'idle'" :label="connection.status==='online'?(connection.health?.mode||'Unknown'):'Unavailable'"/></div><p class="help">Same-origin API and WebSocket. Tokens remain in browser memory, not local storage.</p><button class="btn" data-testid="check-backend" @click="connection.refresh()">Check backend</button>
      <div class="border-t border-line pt-3"><div class="flex justify-between items-center gap-2 mb-3"><h3 class="section-title">Observer</h3><StatusPill :state="observer.status"/></div>
      <form class="grid gap-2" @submit.prevent="connect"><label class="field">Observer token<input data-testid="observer-token" v-model="observerToken" type="password" autocomplete="off" required placeholder="BUDDY_READ_TOKEN"></label><div class="flex flex-wrap gap-2"><button data-testid="connect-observer" class="btn btn-primary" :disabled="!observerToken.trim()||connection.status!=='online'">Connect observer</button><button data-testid="disconnect-observer" class="btn" type="button" @click="observer.disconnect()">Disconnect</button><button data-testid="clear-observer" class="btn" type="button" @click="observer.clear()">Clear buffer</button></div></form>
      <p v-if="observer.detail" class="help mt-2" role="status">{{observer.detail}}</p><p class="help mt-2">The operator token is separate; it cannot authenticate the event stream.</p></div>
      <div v-if="operator.hasSession" class="border-t border-line pt-3"><h3 class="section-title mb-2">Operator</h3><button data-testid="lock-operator" class="btn" @click="operator.lock()">Lock operator</button></div>
    </section>
    <ThreadControls v-if="operator.hasSession"/>
    <section v-if="operator.capabilities" class="panel grid gap-3 lg:col-span-2"><h2 class="title">Authorized workspaces</h2><p class="help">Configured on the server. New threads are independent and read-only; filesystem paths are not exposed.</p><div v-if="!operator.capabilities.workspaces.length" class="empty">No workspace roots configured.</div><div v-for="item in operator.capabilities.workspaces" :key="item.id" class="flex justify-between items-center rounded-lg border border-line p-3"><span>{{item.label}}</span><StatusPill state="idle" :label="item.policy"/></div><p class="help">Model selection is available for new workspace threads when enabled; explicit provider IDs are deployment-owned. Schedule editing is not yet available.</p></section>
    <section v-if="operator.hasSession" class="panel grid gap-3 lg:col-span-2">
      <h2 class="title">External facts</h2><p class="help">Read a deployment-allowlisted MCP tool; results and digests never accept a task automatically.</p>
      <div v-if="!operator.providers.length" class="empty">No configured fact providers.</div>
      <form v-else @submit.prevent="readFact" class="grid gap-3"><label class="field">Provider<select data-testid="fact-provider" v-model="provider" :disabled="factBusy"><option value="">Select provider</option><option v-for="p in operator.providers" :key="p.name" :value="p.name">{{p.name}} · {{p.tool}}</option></select></label><label class="field">Tool arguments (advanced JSON)<textarea data-testid="fact-arguments" v-model="argumentsText" rows="4" :disabled="factBusy"></textarea></label><button data-testid="read-fact" class="btn" :disabled="!operator.capabilities?.features.facts||!provider||factBusy||operator.status!=='ready'||!connection.writeEnabled">{{factBusy?'Reading…':'Read fact'}}</button></form>
      <p data-testid="fact-error" v-if="factError" class="error" role="alert">{{factError}}</p><pre data-testid="fact-result" v-if="fact" class="rounded-lg bg-canvas p-3 max-h-96 overflow-auto">{{JSON.stringify(fact,null,2)}}</pre>
    </section>
  </div>
</template>
