<script setup lang="ts">
import {ref} from 'vue'
type Job={id:string;session:string;role:string;state:string;transport:string;prompt:string;turn?:string;evidence?:string}
const runtimeOnly=ref(false)
const team=ref(''), provider=ref(''), args=ref('{}'), fact=ref(''), providers=ref<{name:string;tool:string}[]>([])
const token=ref(''), session=ref(''), prompt=ref(''), role=ref('operator'), transport=ref('app-server'), after=ref(''), dependency=ref(''), due=ref(''), evidence=ref(''), error=ref(''), rows=ref<Job[]>([])
async function api(path:string,body?:object){
 const res=await fetch('/api/v1/'+path,{method:body?'POST':'GET',headers:{Authorization:'Bearer '+token.value,'Content-Type':'application/json'},...(body?{body:JSON.stringify(body)}:{})})
 if(!res.ok)throw new Error('Request rejected: '+res.status)
 return res.json()
}
async function refresh(){try{rows.value=(await api('jobs')).jobs;providers.value=(await api('facts')).providers;error.value=''}catch(e){error.value=String(e)}}
async function enqueue(){try{
 const id=crypto.randomUUID()
 await api('jobs',{id,session:session.value,role:role.value,prompt:prompt.value,transport:transport.value,...(runtimeOnly.value&&role.value==='operator'&&transport.value==='app-server'?{completion_policy:'runtime_completed'}:{}),...(transport.value==='hook'?{after_turn:after.value}:{}),...(dependency.value?{depends_on:[dependency.value]}:{}),...(due.value?{due:new Date(due.value).toISOString()}:{})})
 prompt.value='';await refresh()
}catch(e){error.value=String(e)}}
async function submitTeam(){try{const data=JSON.parse(team.value);await api('teams',data);await refresh()}catch(e){error.value=String(e)}}
async function lookupFact(){try{fact.value=JSON.stringify(await api('facts/'+encodeURIComponent(provider.value),JSON.parse(args.value)),null,2);error.value=''}catch(e){error.value=String(e)}}
async function review(job:Job,decision:string){try{if(!evidence.value.trim())throw new Error('Evidence is required');await api('jobs/'+job.id+'/review',{decision,evidence:evidence.value});evidence.value='';await refresh()}catch(e){error.value=String(e)}}
</script>
<template>
<section class="jobs"><h2>Operator · Task queue</h2><p>Write mode must be explicitly enabled on the server. Never accept a step without independent evidence.</p>
<div class="toolbar"><input v-model="token" type="password" placeholder="Operator token" autocomplete="off"><button @click="refresh">Load queue</button></div>
<p v-if="error" role="alert">{{error}}</p>
<form @submit.prevent="enqueue" class="jobform">
<label>Session / dedicated thread<input v-model="session" required></label>
<label>Transport<select v-model="transport"><option>app-server</option><option>hook</option></select></label>
<label v-if="transport==='hook'">Exact predecessor turn ID<input v-model="after" required></label>
<label>Role<select v-model="role"><option v-for="r in ['operator','architect','analyst','backend','frontend','auditor']" :key="r">{{r}}</option></select></label>
<label>Depends on accepted job ID<input v-model="dependency"></label>
<label>Not before (local time, optional)<input v-model="due" type="datetime-local"></label>
<label>Authorized user input<textarea v-model="prompt" required maxlength="16000"></textarea></label>
<label v-if="role==='operator'&&transport==='app-server'"><span><input type="checkbox" v-model="runtimeOnly"> Authorize runtime-only completion (no artifact validation)</span></label><button type="submit">Queue authorized input</button></form>
<details><summary>Submit independent role team</summary><p>Paste the team DAG JSON with a new workflow UUID. Submitting authorizes its queued prompts.</p><label>Team DAG<textarea v-model="team" placeholder="Paste examples/team-dag.json"></textarea></label><button @click="submitTeam" :disabled="!team.trim()">Queue team</button></details>
<details v-if="providers.length"><summary>External facts · manual review</summary><label>Provider<select v-model="provider"><option value="">Select</option><option v-for="p in providers" :key="p.name" :value="p.name">{{p.name}} · {{p.tool}}</option></select></label><label>Tool arguments (JSON)<textarea v-model="args"></textarea></label><button @click="lookupFact" :disabled="!provider">Read fact</button><pre v-if="fact">{{fact}}</pre><p>Inspect the data and cite its reference or digest in review evidence. No automatic acceptance.</p></details>
<label>Review evidence<textarea v-model="evidence" placeholder="Test result, artifact or independent review"></textarea></label>
<article v-for="j in rows" :key="j.id"><b>{{j.role}} · {{j.state}}</b><small>{{j.id}} · {{j.session}} · {{j.transport}}</small><pre>{{j.prompt}}</pre><small v-if="j.evidence">{{j.evidence}}</small><div class="toolbar" v-if="['verifying','uncertain'].includes(j.state)"><button @click="review(j,'accepted')">Accept with evidence</button><button @click="review(j,'failed')">Mark failed</button></div><button v-if="j.state==='queued'" @click="review(j,'cancelled')">Cancel queued job</button></article>
</section></template>
<style scoped>.jobs{margin-top:30px;border-top:1px solid #ccd4df;padding-top:14px}.jobform{display:grid;gap:10px;margin-bottom:18px}label{display:grid;gap:5px;font-size:14px}textarea{min-height:90px;border:1px solid #ccd4df;border-radius:6px;padding:10px;font:inherit;resize:vertical}form button{justify-self:start}</style>
