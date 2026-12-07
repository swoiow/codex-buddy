import { expect, test } from '@playwright/test'
import { createHash, randomUUID } from 'node:crypto'
import type { Job, ManagedSession, TurnEvidence } from '../../src/types/operator'

test('compiled UI, real Bee and controlled native runtime deliver an independently reviewed task',async({page})=>{
  const headers={Authorization:'Bearer '+'o'.repeat(32)}
  const instruction='Inspect unique evidence '+randomUUID()
  await page.goto('/')
  await page.getByTestId('operator-token').fill('o'.repeat(32))
  await page.getByTestId('operator-unlock').click()
  await expect(page.getByTestId('task-composer')).toBeVisible()
  await page.getByTestId('connections').click()
  await page.getByTestId('observer-token').fill('r'.repeat(32))
  await page.getByTestId('connect-observer').click()
  await page.getByTestId('nav-threads').click()
  await page.getByTestId('thread-name').fill('Browser contract session')
  const created=page.waitForResponse(response=>response.url().endsWith('/api/v1/sessions')&&response.request().method()==='POST')
  await page.getByTestId('create-thread').click()
  const creation=await created
  expect(creation.ok()).toBeTruthy()
  const session=await creation.json() as ManagedSession
  const row=page.getByTestId('managed-thread-'+session.id)
  await expect(row.getByTestId('use-thread')).toBeEnabled({timeout:20000})
  await row.getByTestId('use-thread').click()
  const thread=await page.getByTestId('execution-target').inputValue()
  expect(thread).not.toBe('')
  await page.getByTestId('task-instruction').fill(instruction)
  const submitted=page.waitForResponse(response=>response.url().endsWith('/api/v1/jobs')&&response.request().method()==='POST')
  await page.getByTestId('queue-task').click()
  const submission=await submitted
  expect(submission.ok()).toBeTruthy()
  const job=await submission.json() as Job
  expect(job.session).toBe(thread)
  await expect(page.getByTestId('runtime-output')).toBeVisible({timeout:25000})
  const ledger=async()=>{
    const response=await page.request.get('/api/v1/jobs',{headers})
    expect(response.ok()).toBeTruthy()
    return (await response.json() as {jobs:Job[]}).jobs.find(item=>item.id===job.id)!
  }
  const completed=await ledger()
  expect(completed.state).toBe('verifying')
  expect(completed.session).toBe(thread)
  expect(completed.turn).toBeTruthy()
  const projection=await page.request.post('/api/v1/turns/evidence',{
    headers,data:{thread_id:thread,turn_id:completed.turn},
  })
  expect(projection.ok()).toBeTruthy()
  const evidence=await projection.json() as TurnEvidence
  expect(evidence.text).toContain(instruction)
  expect(evidence.digest).toBe(createHash('sha256').update(evidence.text!).digest('hex'))
  await page.getByTestId('open-review').click()
  await expect(page.getByTestId('review-accept')).toBeDisabled()
  const attestation='Independently compared evidence '+evidence.digest
  await page.getByTestId('review-evidence').fill(attestation)
  page.once('dialog',dialog=>dialog.accept())
  await page.getByTestId('review-accept').click()
  await expect.poll(async()=>(await ledger()).state).toBe('accepted')
  expect((await ledger()).evidence).toBe(attestation)
  await page.getByTestId('nav-observer').click()
  await expect(page.locator('[data-testid^="event-"]').first()).toBeVisible({timeout:10000})
})
