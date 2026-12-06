<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useOperatorStore } from '../stores/operator'
import type { ExecutionPlan, ModelSelection, RoleSpec, StageAssignment, AgentSpec, TeamWorkflow } from '../types/operator'
import ModelPicker from './ModelPicker.vue'

const emit = defineEmits<{queued:[id:string]}>()
const operator = useOperatorStore()
const workspace = ref('')
const objective = ref('')
const roles = ref<RoleSpec[]>([])
const agents = ref<AgentSpec[]>([])
const assignments = ref<StageAssignment[]>([])
const criteria = ref<Record<string,string>>({})
const selection = ref<ModelSelection>()
const selectionReady = ref(true)
const agentReady = ref<Record<string,boolean>>({})
const lifecycle = computed(()=>Boolean(operator.capabilities?.features.agent_lifecycle))
const maxAssignments = computed(()=>lifecycle.value?32:8)
const submitting = ref(false)
const preview = ref<ExecutionPlan|null>(null)
const workspaces = computed(()=>operator.capabilities?.workspaces??[])
watch(workspaces, list=>{if(!list.some(item=>item.id===workspace.value))workspace.value=list[0]?.id??''},{immediate:true})
const editable = computed(()=>operator.canMutate&&!submitting.value&&!preview.value)
function addRole(){
  if(roles.value.length>=8)return
  roles.value.push({id:crypto.randomUUID(),name:'',base_prompt:''})
}
function addAgent(roleId:string){
  if(agents.value.length>=8||assignments.value.length>=maxAssignments.value||!roles.value.some(role=>role.id===roleId))return
  const id=crypto.randomUUID()
  agents.value.push({id,role_id:roleId})
  agentReady.value[id]=true
  addAssignment(id)
}
function addAssignment(agentId:string){
  if(assignments.value.length>=maxAssignments.value||!agents.value.some(item=>item.id===agentId))return
  const id=crypto.randomUUID()
  assignments.value.push({id,agent_id:agentId,stage:'',task:'',acceptance:[],depends_on:[]})
  criteria.value[id]=''
}
function removeAssignment(id:string){
  assignments.value=assignments.value.filter(item=>item.id!==id)
  delete criteria.value[id]
  for(const item of assignments.value)item.depends_on=item.depends_on.filter(dep=>dep!==id)
}
function removeAgent(id:string){
  for(const item of assignments.value.filter(item=>item.agent_id===id))removeAssignment(item.id)
  agents.value=agents.value.filter(item=>item.id!==id)
  delete agentReady.value[id]
}
function previousStage(item:StageAssignment){
  const index=assignments.value.findIndex(prior=>prior.id===item.id)
  return assignments.value.slice(0,index).reverse().find(prior=>prior.agent_id===item.agent_id)?.id
}
function dependencies(item:StageAssignment){
  const previous=previousStage(item)
  return previous?[...new Set([...item.depends_on,previous])]:[...item.depends_on]
}
function agentLabel(id:string){
  const index=agents.value.findIndex(agent=>agent.id===id)
  return (roleOf(id)?.name||'Role')+' · Agent '+(index+1)
}
function removeRole(id:string){
  for(const agent of agents.value.filter(item=>item.role_id===id))removeAgent(agent.id)
  roles.value=roles.value.filter(item=>item.id!==id)
}
function roleOf(agentId:string){
  const agent=agents.value.find(item=>item.id===agentId)
  return roles.value.find(item=>item.id===agent?.role_id)
}
function lines(id:string){return (criteria.value[id]??'').split(/\r?\n/).map(item=>item.trim()).filter(Boolean)}
function sizeValid(value:string, max:number){return Boolean(value.trim())&&value.trim().length<=max}
const valid=computed(()=>editable.value&&selectionReady.value&&
  workspaces.value.some(item=>item.id===workspace.value)&&sizeValid(objective.value,8000)&&
  roles.value.length>0&&agents.value.length>0&&assignments.value.length<=maxAssignments.value&&
  agents.value.every(agent=>agentReady.value[agent.id]!==false&&assignments.value.some(item=>item.agent_id===agent.id))&&
  roles.value.every(role=>sizeValid(role.name,100)&&sizeValid(role.base_prompt,8000)&&agents.value.some(agent=>agent.role_id===role.id))&&
  assignments.value.every((item,index)=>sizeValid(item.stage,100)&&sizeValid(item.task,8000)&&
    lines(item.id).length>0&&lines(item.id).length<=12&&lines(item.id).every(line=>line.length<=1000)&&
    item.depends_on.every(dep=>assignments.value.slice(0,index).some(prior=>prior.id===dep))))
function review(){
  if(!valid.value)return
  preview.value={
    id:crypto.randomUUID(),version:lifecycle.value?2:1,workspace_id:workspace.value,objective:objective.value.trim(),
    roles:roles.value.map(item=>({...item,name:item.name.trim(),base_prompt:item.base_prompt.trim()})),
    agents:agents.value.map(item=>({id:item.id,role_id:item.role_id,...(lifecycle.value&&item.selection?{selection:{...item.selection}}:{})})),
    assignments:assignments.value.map(item=>({...item,stage:item.stage.trim(),task:item.task.trim(),acceptance:lines(item.id),depends_on:dependencies(item)})),
    ...(selection.value?{selection:{...selection.value}}:{})
  }
}
function previewSelection(agentId:string){
  return preview.value?.agents.find(agent=>agent.id===agentId)?.selection ?? preview.value?.selection
}
function previewRole(agentId:string){
  const plan=preview.value
  return plan?.roles.find(role=>role.id===plan.agents.find(agent=>agent.id===agentId)?.role_id)
}
async function submit(){
  if(!preview.value||!operator.canMutate||submitting.value)return
  submitting.value=true
  const plan=preview.value
  try{
    const result=await operator.mutate<TeamWorkflow>('plans',plan,'Execution plan authorized.','Plan '+plan.id)
    if(result)emit('queued',result.id)
  }finally{submitting.value=false}
}
</script>
<template>
  <div class="grid gap-4 xl:grid-cols-[minmax(0,1.3fr)_minmax(280px,1fr)]" data-testid="composition-builder">
    <section class="panel grid gap-4 min-w-0">
      <div><h3 class="title">Task-driven composition</h3><p class="help">Define only the roles and independent agents needed for this task. Every stage has a separate assignment and acceptance criteria.</p></div>
      <fieldset :disabled="!editable" class="grid gap-4 min-w-0">
        <label class="field">Workspace<select data-testid="plan-workspace" v-model="workspace"><option v-for="item in workspaces" :key="item.id" :value="item.id">{{item.label}}</option></select></label>
        <div v-if="operator.capabilities?.features.model_selection" class="grid gap-1"><p class="help">Shared runtime defaults; an agent may override these below.</p><ModelPicker v-model="selection" v-model:ready="selectionReady"/></div>
        <label class="field">Task objective<textarea data-testid="plan-objective" v-model="objective" rows="3" maxlength="8000"/></label>
        <div class="flex justify-between items-center"><h4 class="section-title">Role definitions</h4><button type="button" class="btn" data-testid="plan-add-role" :disabled="roles.length>=8" @click="addRole">Add role</button></div>
        <article v-for="role in roles" :key="role.id" data-testid="plan-role" class="rounded-lg border border-line p-3 grid gap-3">
          <label class="field">Role name<input data-testid="plan-role-name" v-model="role.name" maxlength="100"/></label>
          <label class="field">Base responsibilities<textarea data-testid="plan-role-base" v-model="role.base_prompt" rows="3" maxlength="8000"/></label>
          <div class="flex flex-wrap gap-2"><button type="button" class="btn" data-testid="plan-add-agent" :disabled="agents.length>=8||assignments.length>=maxAssignments" @click="addAgent(role.id)">Add agent instance</button><button type="button" class="btn btn-danger" data-testid="plan-remove-role" @click="removeRole(role.id)">Remove role and its agents</button></div>
        </article>
        <template v-if="lifecycle">
          <h4 class="section-title">Agent instances · {{agents.length}} / 8</h4>
          <article v-for="agent in agents" :key="agent.id" data-testid="plan-agent" class="rounded-lg border border-line p-3 grid gap-2">
            <b>{{agentLabel(agent.id)}}</b>
            <p class="help">All assignments on this agent reuse its thread. Unspecified model inherits the shared selection.</p>
            <ModelPicker v-if="operator.capabilities?.features.model_selection" v-model="agent.selection" v-model:ready="agentReady[agent.id]"/>
            <div class="flex flex-wrap gap-2"><button type="button" class="btn" data-testid="plan-add-stage" :disabled="assignments.length>=maxAssignments" @click="addAssignment(agent.id)">Add stage</button><button type="button" class="btn btn-danger" data-testid="plan-remove-agent" @click="removeAgent(agent.id)">Remove agent</button></div>
          </article>
        </template>
        <h4 class="section-title">Stage assignments · {{assignments.length}} / {{maxAssignments}}</h4>
        <article v-for="(item,index) in assignments" :key="item.id" data-testid="plan-assignment" class="rounded-lg border border-line p-3 grid gap-3">
          <div class="flex items-center justify-between gap-2"><b>{{agentLabel(item.agent_id)}} · {{index+1}}</b><button v-if="lifecycle" type="button" class="btn btn-danger" data-testid="plan-remove-stage" :disabled="assignments.filter(a=>a.agent_id===item.agent_id).length===1" @click="removeAssignment(item.id)">Remove stage</button><button v-else type="button" class="btn btn-danger" data-testid="plan-remove-agent" @click="removeAgent(item.agent_id)">Remove agent</button></div>
          <label class="field">Stage<input data-testid="plan-stage" v-model="item.stage" maxlength="100"/></label>
          <label class="field">Stage task<textarea data-testid="plan-task" v-model="item.task" rows="3" maxlength="8000"/></label>
          <label class="field">Acceptance criteria (one per line)<textarea data-testid="plan-acceptance" v-model="criteria[item.id]" rows="3" maxlength="12000"/></label>
          <div v-if="index"><p class="section-title mb-2">Wait for accepted predecessors</p><label v-for="prior in assignments.slice(0,index)" :key="prior.id" class="flex gap-2 items-center text-sm"><input v-if="prior.id===previousStage(item)" data-testid="plan-required-dependency" type="checkbox" checked disabled/><input v-else data-testid="plan-dependency" type="checkbox" v-model="item.depends_on" :value="prior.id"/>{{agentLabel(prior.agent_id)}} · {{prior.stage}}</label></div>
        </article>
        <button type="button" class="btn btn-primary" data-testid="plan-review" :disabled="!valid" @click="review">Review execution plan</button>
      </fieldset>
    </section>
    <aside class="panel self-start grid gap-3 min-w-0">
      <h3 class="title">Authorization preview</h3>
      <p v-if="!preview" class="help">Review the exact plan before it is queued. One independent read-only thread per agent; later stages on the same agent wait for its accepted previous stage.</p>
      <template v-else>
        <p class="whitespace-pre-wrap break-words">{{preview.objective}}</p>
        <article v-for="item in preview.assignments" :key="item.id" data-testid="plan-preview-assignment" class="rounded-lg border border-line p-3 grid gap-2">
          <b>{{agentLabel(item.agent_id)}} · {{item.stage}}</b>
          <p class="help">{{previewSelection(item.agent_id)?.provider||'Runtime default'}} · {{previewSelection(item.agent_id)?.model||'Inherited default'}}</p>
          <p class="help whitespace-pre-wrap break-words">{{previewRole(item.agent_id)?.base_prompt}}</p>
          <p class="whitespace-pre-wrap break-words">{{item.task}}</p>
          <ul class="list-disc pl-5"><li v-for="(criterion,i) in item.acceptance" :key="i">{{criterion}}</li></ul>
          <p class="help">{{item.depends_on.length}} accepted predecessor(s) required</p>
        </article>
        <p class="help">Workspace: {{preview.workspace_id}} · {{preview.selection?.model||'Runtime default'}}. Every assignment requires manual acceptance.</p>
        <div class="flex flex-wrap gap-2"><button type="button" class="btn" data-testid="plan-edit" :disabled="submitting" @click="preview=null">Edit plan</button><button type="button" class="btn btn-primary" data-testid="plan-authorize" :disabled="submitting||!operator.canMutate" @click="submit">Authorize and queue</button></div>
      </template>
    </aside>
  </div>
</template>
