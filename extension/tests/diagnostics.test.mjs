import assert from 'node:assert/strict';
import {beforeEach, test} from 'node:test';
import {sanitizeRun} from '../diagnostics.js';
import {executeModelOperation as run} from '../model.js';

let data;
beforeEach(() => {
  data = {};
  globalThis.chrome = {runtime: {getManifest: () => ({version: '0.8.3'})}, storage: {local: {
    get: async key => ({[key]: structuredClone(data[key])}),
    set: async values => Object.assign(data, structuredClone(values)),
  }}};
});
const input = (id = 'run-1') => ({id, action: 'details', job: {company: 'Example', title: 'Engineer',
  url: 'https://jobs.ashbyhq.com/example/requisition/application?token=private#secret'},
  report: {status: 'complete', frames: [{frameId: 0, filled: [{label: 'Email'}],
    required: [{label: 'Salary', type: 'text'}], skipped: [{label: 'Salary', reason: 'Answer this question yourself'}]}]}});

test('diagnostic allowlist excludes answers, profile, upload details, HTML, credentials and raw exceptions', () => {
  const record = input();
  record.profile = {email: 'private@example.org', address_line1: '42 Private Lane'};
  record.job.notes = 'Private note';
  Object.assign(record.report, {html: '<input value="private">', error: 'secret exception at /Users/alex/private.pdf'});
  Object.assign(record.report.frames[0], {pageUrl: 'https://private.test/?password=secret',
    failed: [{label: 'Contact private@example.org +1 (312) 555-1234', value: 'Secret answer', reason: 'Exception with personal data'}],
    resume: {status: 'failed', filename: 'private-resume.pdf', dataUrl: 'data:application/pdf;base64,SECRET', message: 'Another secret'}});
  const saved = sanitizeRun(record, null, '0.8.3');
  const json = JSON.stringify(saved);
  for (const secret of ['private@example.org', 'Private Lane', 'Private note', '<input', '/Users/', 'Secret answer', 'private-resume', 'base64', '?token', '#secret', '555-1234', 'Exception with']) assert.ok(!json.includes(secret), secret);
  assert.equal(saved.url, 'https://jobs.ashbyhq.com/example/requisition');
  assert.equal(saved.error, 'unknown');
  assert.equal(saved.frames[0].failed[0].reason, 'unknown');
  assert.match(saved.frames[0].failed[0].label, /email omitted/);
  assert.match(saved.frames[0].failed[0].label, /number omitted/);
});

test('manual choices and missing facts are distinct from unmapped controls and failed uploads', () => {
  const record = input();
  assert.equal(sanitizeRun(record).health, 'manual');
  record.report.frames[0].skipped[0].reason = 'No saved profile value';
  assert.equal(sanitizeRun(record).health, 'manual');
  record.report.frames[0].skipped[0].reason = 'No verified mapping for this question';
  assert.equal(sanitizeRun(record).health, 'problem');
  for (const status of ['failed', 'prepared', 'no-target']) {
    record.report.frames[0].skipped = [];
    record.report.frames[0].resume = {status};
    assert.equal(sanitizeRun(record).health, 'problem');
  }
  record.report = {status: 'interrupted', frames: []};
  assert.equal(sanitizeRun(record).health, 'problem');
});

test('URL diagnostics retain public requisitions but omit unrelated paths and all queries', () => {
  for (const [url, expected] of [
    ['https://boards.greenhouse.io/example/embed/job_app?gh_jid=123&email=secret', 'https://boards.greenhouse.io/example/jobs/123'],
    ['https://jobs.lever.co/example/req-123/apply?token=secret', 'https://jobs.lever.co/example/req-123'],
    ['https://example.org/private/path?token=secret', 'https://example.org/'],
    ['https://user:password@jobs.ashbyhq.com/example/req/application#secret', 'https://jobs.ashbyhq.com/example/req'],
    ['file:///Users/private.pdf', ''],
  ]) assert.equal(sanitizeRun({report: {pageUrl: url}}).url, expected);
});

test('checkpoints replace their run, retain review state, and new attempts keep the last 50', async () => {
  const first = input(); first.report.status = 'running';
  await run('saveRun', [first]);
  first.report.status = 'partial'; first.report.frames[0].failed = [{label: 'Location', reason: 'This control could not be filled. Other supported fields were still checked.'}];
  await run('saveRun', [first]);
  await run('updateRun', ['run-1', {reported: true, resolved: true, profile: {email: 'secret'}}]);
  const saved = await run('saveRun', [first]);
  assert.equal(saved.version, '0.8.3');
  assert.equal(saved.reported, true); assert.equal(saved.resolved, true);
  assert.equal((await run('listRuns', [])).length, 1);
  for (let i = 2; i <= 51; i++) await run('saveRun', [input(`run-${i}`)]);
  const records = await run('listRuns', []);
  assert.equal(records.length, 50);
  assert.equal(records[0].id, 'run-51');
  assert.ok(!records.some(item => item.id === 'run-1'));
  await assert.rejects(run('updateRun', ['run-1', {resolved: true}]), /no longer/);
});

test('large forms keep failure evidence and bound diagnostic size', () => {
  const record = input();
  record.report.frames[0].filled = Array.from({length: 1000}, () => ({label: 'x'.repeat(1000)}));
  record.report.frames[0].failed = [{label: 'Location', reason: 'This field changed or is ambiguous. Review it manually.'}];
  const saved = sanitizeRun(record);
  assert.equal(saved.health, 'problem'); assert.equal(saved.truncated, true);
  assert.equal(saved.frames[0].failed[0].label, 'Location');
  assert.ok(JSON.stringify(saved).length < 50000);
});


test('file labels and filenames are redacted in new and older exported histories', async () => {
  const record = input();
  const frame = record.report.frames[0];
  frame.skipped = [{label:'Attach Private Example.pdf', reason:'Use Attach résumé separately'}];
  frame.required = [{label:'Private Example',type:'file'}];
  frame.failed = [{label:'Upload Private Example.docx',reason:'control_failed'}];
  const saved = await run('saveRun',[record]);
  assert.ok(!JSON.stringify(saved).includes('Private Example'));
  const old = Object.values(data).find(Array.isArray)[0].frames[0];
  old.skipped[0].label='Resume Private Example';
  old.failed[0].label='Upload Private Example.docx';
  old.required[0].label='Private Example';
  const exported = await run('listRuns',[]);
  assert.equal(exported[0].frames[0].skipped[0].label,'File attachment');
  assert.ok(!JSON.stringify(exported).includes('Private Example'));
});

test('an issue at question 201 or frame 9 still affects health', () => {
  const record = input();
  const frame = record.report.frames[0];
  frame.required = [];
  frame.skipped = Array.from({length:200}, () => ({label:'Email',reason:'existing_answer'}));
  frame.skipped.push({label:'Review this',reason:'unmapped_question'});
  const saved = sanitizeRun(record);
  assert.equal(saved.health,'problem');
  assert.equal(saved.frames[0].skipped.length,200);
  assert.equal(saved.truncated,true);
  record.report.frames = [...Array.from({length:8}, () => ({})), {required:[{label:'Phone'}]}];
  assert.equal(sanitizeRun(record).health,'manual');
  record.report.frames[8].error = 'interrupted';
  assert.equal(sanitizeRun(record).health,'problem');
});
