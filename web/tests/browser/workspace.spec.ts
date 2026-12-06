import { expect, test, type Page } from '@playwright/test'
import type { Job, NewJob, WorkflowManifest, TeamWorkflow, ApprovalRequest, ManagedSession } from '../../src/types/operator'

const credential = 'fixture-operator'
const now = '2026-12-04T18:00:00Z'
const approval: ApprovalRequest = {
  id: 'fixture-approval', method: 'item/commandExecution/requestApproval',
  thread_id: 'primary-thread', turn_id: 'fixture-turn', digest: 'a'.repeat(64),
  params: { command: 'echo fixture', cwd: '/fixture' }, expires_in: 90,
}
function jobFrom(body: NewJob): Job {
  return { ...body, state: 'queued', turn: null, evidence: null, workflow: null,
    dependencies: JSON.stringify(body.depends_on??[]), due: body.due??now, created: now,
    after_turn: body.after_turn??null, completion_policy: body.completion_policy??'manual' }
}
async function fixture(page: Page, mode: 'read-only'|'write-enabled'='write-enabled') {
  const model = {
    mode, jobs: [] as Job[], workflows: [] as TeamWorkflow[],
    requests: [] as string[], submissions: [] as NewJob[], teams: [] as WorkflowManifest[],
    reviews: [] as { id:string; decision:string; evidence:string }[],
    approvals: [approval], decisions: [] as object[],
    failNextSubmission: false,
    staticThreads: true,
    sessions: [] as ManagedSession[], creations: [] as object[], lifecycle: [] as string[],
  }
  await page.route('**/health', route => route.fulfill({json:{status:'ok',mode:model.mode,managed_threads:['primary-thread']}}))
  await page.route('**/api/v1/**', async route => {
    const request=route.request()
    const path=new URL(request.url()).pathname.slice('/api/v1/'.length)
    model.requests.push(request.method()+' '+path)
    if(model.mode==='read-only')return route.fulfill({status:403,json:{}})
    if(request.headers().authorization!=='Bearer '+credential)return route.fulfill({status:401,json:{}})
    const body=request.method()==='POST'?request.postDataJSON():null
    if(path==='capabilities')return route.fulfill({json:{contract:1,features:{static_jobs:model.staticThreads,hook_continuation:true,static_teams:model.staticThreads,dynamic_teams:true,manual_approvals:true,runtime_text:true,facts:false,model_selection:false,provider_selection:false,reusable_threads:true,schedule_editing:false,automatic_summary:false},workspaces:[{id:'alpha',label:'Alpha workspace',policy:'read-only'},{id:'beta',label:'Beta workspace',policy:'read-only'}]}})
    if(path==='sessions'&&body){
      model.creations.push(body)
      const item:ManagedSession={...body,thread_id:null,state:'queued',created:now,updated:now,available:false,configuration_available:true,connected:false,busy:false,can_pause:false,can_resume:false,can_retire:true}
      model.sessions.unshift(item);return route.fulfill({json:item})
    }
    if(path==='sessions')return route.fulfill({json:{sessions:model.sessions.map(item=>{
      const idle=!model.jobs.some(job=>job.session===item.thread_id&&!['accepted','failed','cancelled'].includes(job.state))
      return {...item,available:item.state==='ready',can_pause:item.state==='ready'&&idle,can_resume:item.state==='paused'&&idle,can_retire:['queued','ready','paused'].includes(item.state)&&idle}
    })}})
    if(path.startsWith('sessions/')&&path.endsWith('/lifecycle')){
      const item=model.sessions.find(session=>session.id===path.split('/')[1])!
      model.lifecycle.push(body.action)
      item.state=body.action==='pause'?'paused':body.action==='resume'?'ready':'retired'
      return route.fulfill({json:item})
    }
    if(path==='threads'&&!model.staticThreads)return route.fulfill({json:{threads:[],configured_threads:[],default_thread:null,role_threads:{},capture_text:true,approvals_enabled:true}})
    if(path==='threads')return route.fulfill({json:{
      threads:[{thread_id:'primary-thread',busy:false,active_turn:null}],
      configured_threads:['primary-thread','architect-thread','analyst-thread','backend-thread','frontend-thread','auditor-thread'],
      default_thread:'primary-thread',role_threads:{architect:'architect-thread',analyst:'analyst-thread',backend:'backend-thread',frontend:'frontend-thread',auditor:'auditor-thread'},
      capture_text:true,approvals_enabled:true,
    }})
    if(path==='jobs'&&body){
      model.submissions.push(body)
      const job=jobFrom(body);model.jobs.unshift(job)
      if(model.failNextSubmission){model.failNextSubmission=false;return route.abort('failed')}
      return route.fulfill({json:job})
    }
    if(path==='jobs')return route.fulfill({json:{jobs:model.jobs}})
    if(path.startsWith('jobs/')&&path.endsWith('/review')){
      const id=path.split('/')[1],job=model.jobs.find(item=>item.id===id)!
      model.reviews.push({id,...body});job.state=body.decision;job.evidence=body.evidence
      return route.fulfill({json:job})
    }
    if(path==='facts')return route.fulfill({json:{providers:[]}})
    if(path==='approvals')return route.fulfill({json:{pending:model.approvals,history:[]}})
    if(path==='approvals/decide'){
      model.decisions.push(body);model.approvals=[]
      return route.fulfill({json:{status:'decision_recorded'}})
    }
    if(path==='teams/dynamic'&&body){
      model.teams.push(body)
      const workflow:TeamWorkflow={id:body.id,workspace_id:body.workspace_id,state:'queued',threads:body.steps.map((step:{id:string})=>({step:step.id,state:'queued',thread_id:null}))}
      model.workflows.unshift(workflow)
      return route.fulfill({json:workflow})
    }
    if(path==='teams/dynamic')return route.fulfill({json:{enabled:true,workflows:model.workflows}})
    if(path==='teams'&&body){
      model.teams.push(body)
      const jobs:Job[]=body.steps.map((step:{id:string;role:Job['role'];prompt:string})=>({
        ...jobFrom({id:step.id,session:step.role+'-thread',transport:'app-server',role:step.role,prompt:step.prompt}),
        workflow:body.id,
      }))
      model.jobs.unshift(...jobs);return route.fulfill({json:{jobs}})
    }
    if(path==='turns/evidence')return route.fulfill({json:{
      thread_id:body.thread_id,turn_id:body.turn_id,turn_status:'completed',state:'complete',
      selection:'final_answer',text:'Fixture assistant result. Tests still require independent review.',digest:'b'.repeat(64),truncated:false,
    }})
    return route.fulfill({status:404,json:{}})
  })
  return model
}
async function unlock(page:Page) {
  await page.getByLabel('Operator token',{exact:true}).fill(credential)
  await page.getByRole('button',{name:'Unlock operator',exact:true}).click()
  await expect(page.getByRole('heading',{name:'New task',exact:true})).toBeVisible()
}

test('read-only and invalid credentials do not expose or call protected operations',async({page})=>{
  const model=await fixture(page,'read-only')
  await page.goto('/')
  await expect(page.getByRole('heading',{name:'Read-only mode'})).toBeVisible()
  await page.getByRole('button',{name:'Teams',exact:true}).click()
  await expect(page.getByRole('heading',{name:'Read-only mode'})).toBeVisible()
  expect(model.requests).toEqual([])
  model.mode='write-enabled'
  await page.getByRole('button',{name:'Connections',exact:true}).click()
  await page.getByRole('button',{name:'Check backend',exact:true}).click()
  await page.getByRole('button',{name:'Tasks',exact:true}).click()
  await page.getByLabel('Operator token',{exact:true}).fill('wrong-fixture-token')
  await page.getByRole('button',{name:'Unlock operator',exact:true}).click()
  await expect(page.getByText('Operator credential rejected.',{exact:true})).toBeVisible()
  expect(model.requests).toEqual(['GET capabilities'])
  await unlock(page)
  expect(model.requests).toContain('GET jobs')
  model.mode='read-only'
  await page.getByRole('button',{name:'Connections',exact:true}).click()
  await page.getByRole('button',{name:'Check backend',exact:true}).click()
  await page.getByRole('button',{name:'Tasks',exact:true}).click()
  await expect(page.getByRole('heading',{name:'Read-only mode'})).toBeVisible()
  await expect(page.getByRole('button',{name:'Queue task',exact:true})).toHaveCount(0)
})

test('single task selects owned target, shows output, and accepts only with independent evidence',async({page})=>{
  const model=await fixture(page)
  await page.goto('/')
  await unlock(page)
  await expect(page.getByLabel('Execution target')).toHaveValue('primary-thread')
  await page.getByLabel('Task instruction').fill('Review the fixture architecture')
  await page.getByRole('button',{name:'Queue task',exact:true}).click()
  await expect.poll(()=>model.submissions.length).toBe(1)
  expect(model.submissions[0].session).toBe('primary-thread')
  expect(model.submissions[0].completion_policy).toBeUndefined()
  expect(model.submissions[0].id).toMatch(/^[0-9a-f-]{36}$/)
  model.jobs[0].state='verifying';model.jobs[0].turn='fixture-turn'
  await page.getByRole('button',{name:'Refresh',exact:true}).click()
  await expect(page.getByText('Fixture assistant result. Tests still require independent review.')).toBeVisible()
  expect(model.reviews).toHaveLength(0)
  await page.getByRole('button',{name:'Open independent review',exact:true}).click()
  await expect(page.getByRole('button',{name:'Accept with evidence'})).toBeDisabled()
  await page.getByLabel('Independent review evidence').fill('Independent fixture test passed.')
  page.once('dialog',dialog=>dialog.accept())
  await page.getByRole('button',{name:'Accept with evidence'}).click()
  await expect.poll(()=>model.reviews.length).toBe(1)
  expect(model.reviews[0]).toMatchObject({id:model.jobs[0].id,decision:'accepted',evidence:'Independent fixture test passed.'})
  await expect(page.getByText('Independent fixture test passed.',{exact:true})).toBeVisible()
})

test('ambiguous submission blocks additional commands without retrying',async({page})=>{
  const model=await fixture(page)
  model.failNextSubmission=true
  await page.goto('/')
  await unlock(page)
  await page.getByLabel('Task instruction').fill('Submit once despite lost response')
  await page.getByRole('button',{name:'Queue task',exact:true}).click()
  await expect(page.getByText(/Delivery was not confirmed/)).toBeVisible()
  await expect(page.getByRole('button',{name:'Queue task',exact:true})).toBeDisabled()
  await expect.poll(()=>model.submissions.length).toBe(1)
  await expect(page.getByRole('button',{name:/Submit once despite lost response/})).toBeVisible()
})

test('visual dynamic team builder submits explicit dependency graph',async({page})=>{
  const model=await fixture(page)
  await page.goto('/')
  await unlock(page)
  await page.getByRole('button',{name:'Teams',exact:true}).click()
  await page.getByRole('button',{name:'Independent read-only threads',exact:true}).click()
  await page.getByLabel('Workspace',{exact:true}).selectOption('beta')
  await page.getByRole('button',{name:'Parallel review template',exact:true}).click()
  await expect(page.getByText('Steps · 3 / 8')).toBeVisible()
  await page.getByRole('button',{name:'+ Add step',exact:true}).click()
  await expect(page.getByText('Steps · 4 / 8')).toBeVisible()
  await page.getByRole('button',{name:'Remove step 4',exact:true}).click()
  await page.getByLabel('Shared objective (optional)').fill('Assess fixture risks')
  page.once('dialog',dialog=>dialog.accept())
  await page.getByRole('button',{name:'Authorize and queue team'}).click()
  await expect.poll(()=>model.teams.length).toBe(1)
  expect(model.teams[0].workspace_id).toBe('beta')
  const steps=model.teams[0].steps
  expect(steps.map(step=>step.role)).toEqual(['analyst','analyst','auditor'])
  expect(steps[2].depends_on).toEqual([steps[0].id,steps[1].id])
  expect(steps[0].prompt).toContain('Assess fixture risks')
  await expect(page.getByRole('heading',{name:'Thread preparation'})).toBeVisible()
})

test('approval decision carries the exact displayed request digest',async({page})=>{
  const model=await fixture(page)
  await page.goto('/')
  await unlock(page)
  await page.getByRole('button',{name:/^Approvals/}).click()
  await expect(page.getByText(/echo fixture/)).toBeVisible()
  page.once('dialog',dialog=>dialog.accept())
  await page.getByRole('button',{name:'Approve once'}).click()
  await expect.poll(()=>model.decisions.length).toBe(1)
  expect(model.decisions[0]).toEqual({id:approval.id,digest:approval.digest,decision:'accept'})
  await expect(page.getByText('No pending approval requests.')).toBeVisible()
})

test('observer reconnect reuses cursor and deduplicates replayed events',async({page})=>{
  await fixture(page,'read-only')
  const cursors:number[]=[]
  const row={seq:1,source:'hook',session_id:'fixture-session',kind:'SessionStart',at:now}
  await page.routeWebSocket('**/ws/v1/events',socket=>{
    socket.onMessage(message=>{
      const auth=JSON.parse(String(message));cursors.push(auth.after)
      if(cursors.length===1){
        socket.send(JSON.stringify({events:[row]}))
        setTimeout(()=>socket.close({code:1011}),200)
      }else socket.send(JSON.stringify({events:[row,{...row,seq:2,kind:'Stop'}]}))
    })
  })
  await page.goto('/')
  await expect(page.getByRole('heading',{name:'Read-only mode'})).toBeVisible()
  await page.getByRole('button',{name:'Connections',exact:true}).click()
  await page.getByLabel('Observer token',{exact:true}).fill('fixture-read')
  await page.getByRole('button',{name:'Connect observer',exact:true}).click()
  await expect.poll(()=>cursors.length).toBe(2)
  expect(cursors).toEqual([0,1])
  await page.getByRole('button',{name:'Observer',exact:true}).click()
  await expect(page.getByText('SessionStart',{exact:true})).toHaveCount(1)
  await expect(page.getByText('Stop',{exact:true})).toHaveCount(1)
})

test('phone viewport keeps navigation and task controls usable',async({page})=>{
  await page.setViewportSize({width:390,height:844})
  await fixture(page)
  await page.goto('/')
  await unlock(page)
  await expect(page.getByLabel('Task instruction')).toBeVisible()
  await expect(page.getByRole('button',{name:'Queue task',exact:true})).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
  await page.getByRole('button',{name:'Teams',exact:true}).click()
  await expect(page.getByRole('heading',{name:'Build a team'})).toBeVisible()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})

test('new task selects an authorized workspace without any configured thread',async({page})=>{
  const model=await fixture(page)
  model.staticThreads=false
  await page.goto('/')
  await unlock(page)
  await expect(page.getByRole('button',{name:'Existing thread',exact:true})).toBeDisabled()
  await expect(page.getByRole('button',{name:'New workspace thread',exact:true})).toHaveAttribute('aria-pressed','true')
  await page.getByLabel('Workspace',{exact:true}).selectOption('beta')
  await page.getByLabel('Task instruction').fill('Analyze the workspace')
  await page.getByRole('button',{name:'Queue task',exact:true}).click()
  await expect.poll(()=>model.teams.length).toBe(1)
  expect(model.teams[0].workspace_id).toBe('beta')
  expect(model.teams[0].steps).toEqual([{id:'task',role:'operator',prompt:'Analyze the workspace'}])
  expect(model.submissions).toHaveLength(0)
  await expect(page.getByRole('heading',{name:'Thread preparation'})).toBeVisible()
  await expect(page.getByRole('heading',{name:'Thread preparation'}).locator('..').getByText('Beta workspace',{exact:true})).toBeVisible()
})


test('reusable thread creation, two tasks, pause resume and retirement',async({page})=>{
  const model=await fixture(page)
  model.staticThreads=false
  await page.goto('/')
  await unlock(page)
  await page.getByRole('button',{name:'Threads',exact:true}).click()
  await page.getByLabel('Thread name',{exact:true}).fill('Research thread')
  await page.getByLabel('Workspace',{exact:true}).selectOption('beta')
  await page.getByRole('button',{name:'Create thread',exact:true}).click()
  await expect.poll(()=>model.creations.length).toBe(1)
  expect(model.creations[0]).toMatchObject({name:'Research thread',workspace_id:'beta'})
  await expect(page.getByRole('heading',{name:'Research thread',exact:true})).toBeVisible()
  await expect(page.getByRole('button',{name:'Use for task',exact:true})).toHaveCount(0)
  model.sessions[0].state='ready';model.sessions[0].thread_id='owned-reusable-thread'
  await page.getByRole('button',{name:'Refresh',exact:true}).click()
  await page.getByRole('button',{name:'Use for task',exact:true}).click()
  await expect(page.getByLabel('Execution target')).toHaveValue('owned-reusable-thread')
  for(const instruction of ['First research task','Continue prior conversation']){
    await page.getByLabel('Task instruction').fill(instruction)
    await page.getByRole('button',{name:'Queue task',exact:true}).click()
    await expect.poll(()=>model.submissions.some(job=>job.prompt===instruction)).toBe(true)
    await expect(page.getByLabel('Task instruction')).toHaveValue('')
    await expect(page.getByLabel('Task instruction')).toBeEnabled()
  }
  expect(model.submissions.map(job=>job.session)).toEqual(['owned-reusable-thread','owned-reusable-thread'])
  expect(model.creations).toHaveLength(1)
  await page.getByRole('button',{name:'Threads',exact:true}).click()
  await expect(page.getByRole('button',{name:'Pause management'})).toBeDisabled()
  for(const job of model.jobs)job.state='accepted'
  await page.getByRole('button',{name:'Refresh',exact:true}).click()
  await page.getByRole('button',{name:'Pause management'}).click()
  await expect(page.getByRole('button',{name:'Resume management'})).toBeVisible()
  await page.getByRole('button',{name:'Resume management'}).click()
  await expect(page.getByRole('button',{name:'Use for task'})).toBeVisible()
  page.once('dialog',dialog=>dialog.accept())
  await page.getByRole('button',{name:'Retire locally'}).click()
  await expect(page.getByRole('heading',{name:'Research thread',exact:true})).toHaveCount(0)
  await page.getByLabel('Show retired threads').check()
  await expect(page.getByRole('heading',{name:'Research thread',exact:true})).toBeVisible()
  expect(model.lifecycle).toEqual(['pause','resume','retire'])
  expect(model.sessions[0].thread_id).toBe('owned-reusable-thread')
})
