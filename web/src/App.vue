<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import Jobs from './Jobs.vue'
type EventRow={seq:number;session_id:string;kind:string;at:string;turn_id?:string;agent_id?:string;agent_type?:string;tool_name?:string;status?:string;item_type?:string;prompt?:string;last_assistant_message?:string;delta?:string}
const showJobs=ref(false)
const token=ref(''), state=ref('Disconnected'), selected=ref(''), rows=ref<EventRow[]>([])
let socket:WebSocket|undefined, retry:ReturnType<typeof setTimeout>|undefined, active=false, cursor=0
let failures=0
const maxRetries=5
const sessions=computed(()=>[...new Set(rows.value.map(r=>r.session_id))])
const visible=computed(()=>rows.value.filter(r=>!selected.value||r.session_id===selected.value).slice().reverse())
function connect(){
  if(!token.value||socket)return
  clearTimeout(retry)
  failures=0
  active=true
  openSocket()
}
function openSocket(){
  if(!active||!token.value||socket)return
  state.value='Connecting'
  const ws=new WebSocket((location.protocol==='https:'?'wss:':'ws:')+'//'+location.host+'/ws/v1/events')
  socket=ws
  ws.onopen=()=>{if(socket!==ws)return;ws.send(JSON.stringify({token:token.value,after:cursor}));state.value='Authenticating'}
  ws.onmessage=e=>{if(socket!==ws)return;state.value='Connected';failures=0;const data=JSON.parse(e.data) as {events:EventRow[]};for(const r of data.events){if(r.seq>cursor){rows.value.push(r);cursor=r.seq}}if(rows.value.length>5000)rows.value.splice(0,rows.value.length-5000)}
  ws.onclose=e=>{
    if(socket!==ws)return
    socket=undefined
    if(!active){state.value='Disconnected';return}
    if(e.code===1008){
      active=false
      state.value='Authentication or policy rejected; check token and configuration'
      return
    }
    if(failures>=maxRetries){
      active=false
      state.value='Connection unavailable; check backend health and allowed origin, then reconnect'
      return
    }
    failures++
    state.value='Reconnecting ('+failures+'/'+maxRetries+')'
    retry=setTimeout(openSocket,Math.min(1000*2**(failures-1),10000))
  }
}
function disconnect(){active=false;clearTimeout(retry);socket?.close();socket=undefined;state.value='Disconnected'}
onUnmounted(disconnect)
</script>
<template>
<main><header><div><h1>Codex Buddy</h1><small>Execution observer · {{state}}</small></div><button @click="showJobs=!showJobs">{{showJobs?'Hide operator':'Operator'}}</button></header>
<section class="toolbar"><input v-model="token" type="password" placeholder="Observer token" autocomplete="off"><button @click="connect">Connect</button><button @click="disconnect">Disconnect</button><select v-model="selected"><option value="">All sessions</option><option v-for="s in sessions" :key="s">{{s}}</option></select></section>
<section class="summary"><div><small>Sessions</small><strong>{{sessions.length}}</strong></div><div><small>Buffered events</small><strong>{{rows.length}}</strong></div><div><small>Cursor</small><strong>{{rows.at(-1)?.seq||0}}</strong></div></section>
<h2>Timeline</h2><p v-if="!visible.length">Connect to a running observer and start Codex.</p>
<article v-for="r in visible" :key="r.seq"><small>#{{r.seq}} · {{r.at}}</small><b>{{r.kind}}</b><small>{{r.session_id}} · {{r.turn_id||'session'}} · {{r.agent_type||r.item_type||''}} {{r.tool_name||''}} {{r.status||''}}</small><pre v-if="r.prompt||r.last_assistant_message||r.delta">{{r.prompt||r.last_assistant_message||r.delta}}</pre></article><Jobs v-if="showJobs"/></main>
</template>
<style>
:root{font-family:system-ui,sans-serif;color:#17212d;background:#f5f7fa}body{margin:0}main{max-width:1000px;margin:auto;padding:24px}header,.toolbar,.summary{display:flex;gap:12px;align-items:center;flex-wrap:wrap}header{justify-content:space-between}h1{margin:0;font-size:26px}h2{font-size:18px}header span{font-size:12px;font-weight:700;color:#176b65}.toolbar{margin:22px 0}input,select,button{padding:10px;border:1px solid #ccd4df;background:white;border-radius:6px;font:inherit;max-width:100%}button{cursor:pointer}.summary>div,article{background:white;border:1px solid #dce2eb;border-radius:8px;padding:14px}.summary>div{flex:1;min-width:100px}.summary strong{display:block;font-size:24px}article{margin:8px 0;display:grid;gap:5px;overflow-wrap:anywhere}small{color:#526273}pre{white-space:pre-wrap;margin:0;font:inherit}@media(max-width:600px){main{padding:12px}}
</style>
