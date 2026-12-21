import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { before, after, test } from "node:test";
import { chromium } from "@playwright/test";
import { captureCurrentJob, runCurrentAction } from "../actions.js";

const script = await readFile(new URL("../content.js", import.meta.url), "utf8");
let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

const profile = {
  first_name: "Alex", last_name: "Example", email: "alex@example.org",
  phone: "555-010-1200", city: "Austin", state: "TX", country: "United States",
  work_authorized: true, requires_sponsorship: false,
  linkedin_url: "https://www.linkedin.com/in/example", github_url: "https://github.com/example",
  portfolio_url: "https://example.org",
};
const resume = {
  metadata: { id: "test-resume", name: "Alex-Resume.pdf", type: "application/pdf", size: 26 },
  dataUrl: "data:application/pdf;base64," + Buffer.from("%PDF-1.4\nfixture resume\n%%EOF").toString("base64"),
};

async function fixture(html, run) {
  const context = await browser.newContext();
  const page = await context.newPage();
  await page.route("**/*", route => {
    if (route.request().isNavigationRequest()) return route.fulfill({ contentType: "text/html", body: html });
    return route.abort();
  });
  await page.goto("https://boards.greenhouse.io/example/jobs/123");
  await page.addScriptTag({ content: script });
  try { return await run(page); } finally { await context.close(); }
}
const execute = (page, action, extra = {}) => page.evaluate(
  options => globalThis.__jobpilotRun(options), { action, profile, ...extra },
);

test("details fills verified contact fields and preserves manual and unsafe answers", async () => {
  await fixture(`<form>
    <label>First name <input name="first_name" required></label>
    <label>Email <input type="email" name="email" value="manual@example.org" required></label>
    <label>Desired salary <input name="desired_salary" required></label>
    <label>Gender <select name="gender" required><option value="">Choose</option><option>Female</option></select></label>
    <label>Agree to terms <input name="consent" type="checkbox" required></label>
    <label>Authorized to work in the United States <select name="work_auth" required><option value="">Choose</option><option>Yes</option><option>No</option></select></label>
  </form>`, async page => {
    const result = await execute(page, "details");
    assert.equal(await page.locator('[name="first_name"]').inputValue(), "Alex");
    assert.equal(await page.locator('[name="email"]').inputValue(), "manual@example.org");
    assert.equal(await page.locator('[name="desired_salary"]').inputValue(), "");
    assert.equal(await page.locator('[name="gender"]').inputValue(), "");
    assert.equal(await page.locator('[name="consent"]').isChecked(), false);
    assert.equal(await page.locator('[name="work_auth"]').inputValue(), "Yes");
    assert.equal(result.filled.length, 2);
    assert.equal(result.resume.status, "not-requested");
    assert.ok(result.required.some(item => /salary/i.test(item.label)));
    assert.ok(result.required.some(item => /gender/i.test(item.label)));
    assert.ok(result.required.some(item => /terms/i.test(item.label)));
  });
});

test("inspect reports missing radio groups, checkboxes, native and React controls without claiming fills", async () => {
  await fixture(`<form>
    <label>Salary expectations <input name="salary" required></label>
    <label>Gender <select name="gender" required><option value="">Choose</option><option>Female</option></select></label>
    <fieldset><legend>Citizenship *</legend><label><input type="radio" name="citizenship" value="yes" required>Yes</label><label><input type="radio" name="citizenship" value="no" required>No</label></fieldset>
    <label>Privacy consent <input type="checkbox" name="privacy" required></label>
    <div class="field"><label for="veteran">Veteran status *</label><div class="react-select__control"><input id="veteran" role="combobox" aria-required="true" aria-expanded="false"></div></div>
  </form>`, async page => {
    const result = await execute(page, "inspect");
    assert.equal(result.filled.length, 0);
    assert.ok(result.required.some(item => /salary/i.test(item.label)));
    assert.ok(result.required.some(item => /gender/i.test(item.label)));
    assert.equal(result.required.filter(item => item.type === "radio").length, 1);
    assert.ok(result.required.some(item => /privacy/i.test(item.label)));
    assert.ok(result.required.some(item => /veteran/i.test(item.label)));
    assert.equal(await page.locator('[name="privacy"]').isChecked(), false);
  });
});

test("unknown authorization remains unanswered instead of defaulting to yes", async () => {
  await fixture(`<label>Authorized to work in the United States <select name="auth" required><option value="">Choose</option><option>Yes</option><option>No</option></select></label>`, async page => {
    const result = await execute(page, "details", { profile: { ...profile, work_authorized: null } });
    assert.equal(await page.locator("select").inputValue(), "");
    assert.equal(result.filled.length, 0);
    assert.equal(result.required.length, 1);
  });
});

test("US work authorization does not answer a different country's question", async () => {
  await fixture(`<label>Authorized to work in Canada <select name="auth" required><option value="">Choose</option><option>Yes</option><option>No</option></select></label>`, async page => {
    const result = await execute(page, "details");
    assert.equal(await page.locator("select").inputValue(), "");
    assert.equal(result.filled.length, 0);
    assert.equal(result.required.length, 1);
  });
});

test("country-mismatched and country-unknown authorization stays manual", async () => {
  for (const [country, question] of [["Canada", "Authorized to work in the United States"], ["", "Authorized to work"]]) {
    await fixture(`<label>${question}<select name="auth" required><option value="">Choose</option><option>Yes</option><option>No</option></select></label>`, async page => {
      const result = await execute(page, "details", { profile: { ...profile, country } });
      assert.equal(await page.locator("select").inputValue(), "");
      assert.equal(result.filled.length, 0);
    });
  }
});

test("resume assignment is prepared, not employer acceptance, and leaves contact fields alone", async () => {
  await fixture(`<label>First name <input name="first_name"></label><div class="field"><label for="resume">Resume</label><input type="file" id="resume" name="resume"></div>`, async page => {
    const result = await execute(page, "resume", { resume });
    assert.equal(result.resume.status, "prepared");
    assert.equal(await page.locator('[name="first_name"]').inputValue(), "");
    assert.equal(await page.locator('[type="file"]').evaluate(input => input.files[0]?.name), "Alex-Resume.pdf");
  });
});

test("resume acceptance requires rendered attachment evidence", async () => {
  await fixture(`<div class="field"><label for="resume">Resume</label><input type="file" id="resume" name="resume"><div id="attachment"></div></div>
    <script>document.querySelector('#resume').addEventListener('change', event => {
      document.querySelector('#attachment').textContent = event.target.files[0].name;
      const button = document.createElement('button'); button.type = 'button'; button.textContent = 'Remove resume'; document.querySelector('#attachment').append(button);
    });</script>`, async page => {
    const result = await execute(page, "resume", { resume });
    assert.equal(result.resume.status, "accepted");
  });
});

test("an upload error defeats attachment appearance", async () => {
  await fixture(`<div class="field"><label for="resume">Resume</label><input type="file" id="resume" name="resume"><div id="attachment"></div></div>
    <script>document.querySelector('#resume').addEventListener('change', event => {
      document.querySelector('#attachment').innerHTML = '<span>Alex-Resume.pdf</span><button type="button">Remove resume</button><div role="alert" class="error">Upload failed: invalid file</div>';
    });</script>`, async page => {
    const result = await execute(page, "resume", { resume });
    assert.equal(result.resume.status, "failed");
  });
});

test("a lone unrelated upload is never used as the resume target", async () => {
  await fixture(`<label>Cover letter <input type="file" name="cover_letter"></label>`, async page => {
    const result = await execute(page, "resume", { resume });
    assert.equal(result.resume.status, "no-target");
    assert.equal(await page.locator('[type="file"]').evaluate(input => input.files.length), 0);
  });
});

test("a preexisting resume file is preserved", async () => {
  await fixture(`<label>Resume <input type="file" name="resume"></label>`, async page => {
    await page.locator('[type="file"]').setInputFiles({ name: "Manual-Resume.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-fixture") });
    const result = await execute(page, "resume", { resume });
    assert.equal(result.resume.status, "already-attached");
    assert.equal(await page.locator('[type="file"]').evaluate(input => input.files[0].name), "Manual-Resume.pdf");
  });
});

test("numbered history sections use verified row numbers, preserve manual titles, and skip ambiguous fields", async () => {
  const saved = { ...profile, work_history: [
    { company: "Current Co", title: "Current title", start_date: "2025-01", end_date: "2026-09", current: true },
    { company: "Previous Co", title: "Previous title", start_date: "2022-03", end_date: "2024-12", current: false },
  ], education: [{ school: "Example School", degree: "Certificate", field: "Computer Science", start_date: "2020", end_date: "2021" }] };
  await fixture(`<label>Company <input id="ambiguous-company"></label><label>Start date <input id="ambiguous-date"></label>
    <fieldset><legend>Work experience 2</legend><label>Company <input id="company-2"></label><label>Job title <input id="title-2" value="Manual title"></label><label>Start date <input type="month" id="start-2"></label><label>End date <input type="month" id="end-2"></label></fieldset>
    <fieldset><legend>Work experience 1</legend><label>Company <input id="company-1"></label><label>Job title <input id="title-1"></label><label>Start date <input type="month" id="start-1"></label><label>End date <input type="month" id="end-1"></label><label>Employer email <input id="employer-email"></label><label>City <input id="employer-city"></label></fieldset>
    <fieldset><legend>Education 1</legend><label>School <input id="school-1"></label><label>Degree <input id="degree-1"></label><label>Field of study <input id="field-1"></label><label>Email <input id="school-email"></label></fieldset>`, async page => {
    await execute(page, "details", { profile: saved });
    for (const [id, value] of [
      ["company-2", "Previous Co"], ["start-2", "2022-03"], ["end-2", "2024-12"], ["title-2", "Manual title"],
      ["company-1", "Current Co"], ["title-1", "Current title"], ["start-1", "2025-01"], ["end-1", ""],
      ["school-1", "Example School"], ["degree-1", "Certificate"], ["field-1", "Computer Science"],
      ["employer-email", ""], ["employer-city", ""], ["school-email", ""],
      ["ambiguous-company", ""], ["ambiguous-date", ""],
    ]) assert.equal(await page.locator("#" + id).inputValue(), value, id);
  });
});

test("job capture reads JSON-LD as data and does not execute description HTML", async () => {
  await fixture(`<h1>Fallback heading</h1>
    <script type="application/ld+json">not valid json</script>
    <script type="application/ld+json">{"@graph":[{"@type":["JobPosting"],"title":"Software Engineer","hiringOrganization":{"name":"Example Co"},"description":"<p>Build useful software.</p><img src=x onerror='globalThis.executed=true'>","identifier":{"value":"REQ-123"}}]}</script>`, async page => {
    const previous = globalThis.chrome;
    globalThis.chrome = {
      tabs: { query: async () => [{ id: 1, url: page.url(), title: "Job" }] },
      scripting: { executeScript: async request => [{ frameId: 0, result: await page.evaluate(
        source => (0, eval)("(" + source + ")")(), request.func.toString(),
      ) }] },
    };
    try {
      const result = await captureCurrentJob();
      assert.equal(result.title, "Software Engineer");
      assert.equal(result.company, "Example Co");
      assert.equal(result.request_id, "REQ-123");
      assert.ok(result.description.includes("Build useful software."));
      assert.equal(await page.evaluate(() => globalThis.executed), undefined);
    } finally { globalThis.chrome = previous; }
  });
});

test('Ashby capture gets the company from its page title when application metadata is absent', async () => {
  await fixture('<title>Platform Engineer @ Example Company</title><h1>Platform Engineer</h1>', async page => {
    // Same DOM as an Ashby application; no JSON-LD JobPosting is present.
    await page.route('https://jobs.ashbyhq.com/**', route=>route.fulfill({contentType:'text/html',body:'<title>Platform Engineer @ Example Company</title><h1>Platform Engineer</h1>'}));
    await page.goto('https://jobs.ashbyhq.com/example/req-123/application');
    const previous=globalThis.chrome;
    globalThis.chrome={tabs:{query:async()=>[{id:1,url:page.url()}]},scripting:{executeScript:async request=>[
      {frameId:0,result:await page.evaluate(source=>(0,eval)('('+source+')')(),request.func.toString())}
    ]}};
    try {
      const captured=await captureCurrentJob();
      assert.equal(captured.title,'Platform Engineer');
      assert.equal(captured.company,'Example Company');
    } finally {globalThis.chrome=previous;}
  });
});

test("the real action callbacks fill a modern Greenhouse form and independently confirm its nested resume", async () => {
  await fixture(`<form id="application-form">
    <label>First Name *<input id="first_name" value="Applicant correction" required></label>
    <label>Last Name *<input id="last_name" required></label>
    <label>Email *<input id="email" type="email" required></label>
    <label>Country *<select id="country" required><option value="">Select...</option><option>USA</option></select></label>
    <div class="field-wrapper"><label id="candidate-location-label" for="candidate-location">Location (City)*</label>
      <div class="select__control"><input id="candidate-location" role="combobox" aria-labelledby="candidate-location-label" aria-controls="places" aria-required="true"><span class="select__single-value"></span></div>
      <div id="places" role="listbox"></div></div>
    <label>Are you currently located in the United States? *<select id="located" required><option value="">Select...</option><option>Yes</option><option>No</option></select></label>
    <label>What is your current location: City, State *<input id="current-location" required></label>
    <label>Will you now or in the future require sponsorship (i.e. H1b, OPT, H4, F1, etc.) to legally work in the United States *<select id="sponsorship" required><option value="">Select...</option><option>Yes</option><option>No</option></select></label>
    <div class="file-upload"><div id="upload-label-resume">Resume/CV *</div><div class="file-upload__wrapper"><div class="button-container"><div class="secondary-button"><label for="resume">Attach</label><div><input id="resume" type="file"></div></div></div><p>Accepted file types: pdf, doc, docx, txt, rtf</p><div id="attachment"></div></div></div>
    <script>
      document.querySelector('#country').addEventListener('change', () => { const input=document.querySelector('#last_name'); input.replaceWith(input.cloneNode(true)); });
      document.querySelector('#candidate-location').addEventListener('input', () => setTimeout(() => { document.querySelector('#places').innerHTML='<div role="option">Austin Gardens Colonia, Texas, United States</div><div role="option">Austin, Texas, United States</div>'; },200));
      document.querySelector('#places').addEventListener('click', event => { document.querySelector('.select__single-value').textContent=event.target.textContent; document.querySelector('#candidate-location').value=''; });
      document.querySelector('#resume').addEventListener('change', event => { document.querySelector('#attachment').textContent=event.target.files[0].name; });
    </script></form>`, async page => {
    const previous=globalThis.chrome;
    const payloads=[];
    globalThis.chrome={tabs:{query:async()=>[{id:1,url:page.url()}]},scripting:{executeScript:async request=>{
      if(request.files) { await page.addScriptTag({content:script}); return [{frameId:0,documentId:'fixture-document'}]; }
      payloads.push(request.args?.[0]);
      return [{frameId:0,documentId:'fixture-document',result:await page.evaluate(({source,args})=>(0,eval)('('+source+')')(...(args||[])),{source:request.func.toString(),args:request.args})}];
    }}};
    try {
      const details=await runCurrentAction('details',profile,null,{expectedUrl:page.url()});
      assert.equal(details.status,'complete');
      assert.equal(await page.locator('#first_name').inputValue(),'Applicant correction');
      assert.equal(await page.locator('#last_name').inputValue(),'Example');
      assert.equal(await page.locator('.select__single-value').textContent(),'Austin, Texas, United States');
      assert.equal(await page.locator('#current-location').inputValue(),'Austin, TX');
      assert.equal(await page.locator('#located').inputValue(),'Yes');
      assert.equal(await page.locator('#sponsorship').inputValue(),'No');
      assert.ok(details.frames[0].required.some(item=>/resume/i.test(item.label)));
      const upload=await runCurrentAction('resume',profile,resume,{expectedUrl:page.url()});
      assert.equal(upload.frames[0].resume.status,'accepted');
      assert.equal(upload.frames[0].required.length,0);
      assert.ok(payloads.filter(p=>p?.action==='resume').every(p=>Object.keys(p.profile).length===0));
    } finally {globalThis.chrome=previous;}
  });
});

test("same-document signup and reference sections are outside application scope", async () => {
  await fixture(`<form id="signup"><label>Email<input id="other" name="email" required></label>
    <label>CV<input type="file" id="other-file"></label></form>
    <form id="application-form"><label>Email<input id="applicant" name="email"></label>
    <fieldset><legend>Professional reference</legend>
      <label>Email<input id="ref" name="email" required></label>
      <label>Résumé<input type="file" id="ref-file"></label></fieldset>
    <section><h2>Emergency contact</h2><label>First name<input id="emergency"></label></section>
    <label>Cover letter<input type="file" id="cover"></label>
    <label>Resume<input type="file" id="resume"></label></form>`, async page => {
    await page.locator('#cover').setInputFiles({name:'Existing.pdf', mimeType:'application/pdf', buffer:Buffer.from('%PDF-cover')});
    const result = await execute(page,'details');
    assert.equal(await page.locator('#applicant').inputValue(),profile.email);
    assert.equal(await page.locator('#other').inputValue(),'');
    assert.equal(await page.locator('#ref').inputValue(),'');
    assert.equal(await page.locator('#emergency').inputValue(),'');
    assert.equal(result.required.length,0);
    await execute(page,'resume',{resume});
    assert.deepEqual(await page.locator('input[type=file]').evaluateAll(
      fields=>fields.map(field=>field.files[0]?.name || '')),['','','Existing.pdf',resume.metadata.name]);
  });
});

test("multiple application forms in one frame cannot receive any profile or file data", async () => {
  const form = '<form><label>Email<input name="email"></label><label>Resume<input type="file"></label></form>';
  await fixture(form+form, async page => {
    assert.equal(await page.evaluate(()=>globalThis.__jobpilotDiscover().ambiguous),true);
    assert.equal((await execute(page,'details')).status,'interrupted');
    assert.equal((await execute(page,'resume',{resume})).status,'interrupted');
    assert.ok(await page.locator('input').evaluateAll(fields=>fields.every(el=>!el.value)));
  });
});

test("replacement form cannot inherit the previous form's discovery", async () => {
  await fixture('<form><label>First name<input name="first_name"></label></form>', async page => {
    const {scopeId} = await page.evaluate(()=>globalThis.__jobpilotDiscover());
    await page.evaluate(()=>document.querySelector('form').replaceWith(document.querySelector('form').cloneNode(true)));
    assert.equal((await execute(page,'details',{scopeId})).status,'interrupted');
    assert.equal(await page.locator('input').inputValue(),'');
  });
});

test("a trusted clear survives retries and a replacement input", async () => {
  await fixture('<form><label>First name<input id="first_name" required></label><label>Last name<input id="last_name"></label></form>',async page=>{
    const run = execute(page,'details');
    await page.waitForFunction(()=>!!document.querySelector('#last_name').value);
    await page.locator('#first_name').fill('');
    await page.evaluate(()=>{
      const field=document.querySelector('#first_name'), replacement=field.cloneNode(true);
      replacement.id='new-first-name';
      field.replaceWith(replacement);
    });
    const result = await run;
    assert.equal(await page.locator('#new-first-name').inputValue(),'');
    assert.ok(!result.filled.some(f=>f.key==='first_name'));
    assert.ok(result.required.some(f=>/first name/i.test(f.label)));
    assert.ok(result.skipped.some(f=>/preserved/.test(f.reason)));
  });
});

test("dropdowns do not activate submit buttons or another form's options",async()=>{
  for (const otherForm of [false,true]) {
    const option = otherForm ? '<div role="option">United States</div>' : '<button role="option">United States</button>';
    const menu = '<div id="countries" role="listbox">'+option+'</div>';
    const html = '<form id="application-form"><label>Country<input id="country" role="combobox" aria-controls="countries"></label>'+
      (otherForm ? '</form><form id="signup">'+menu+'</form>' : menu+'</form>')+
      '<script>window.submits=0;window.optionsClicked=0;document.addEventListener("submit", e=>{e.preventDefault();window.submits++});document.querySelector("[role=option]").onclick=()=>window.optionsClicked++;</script>';
    await fixture(html,async page=>{
      const result = await execute(page,'details');
      assert.deepEqual(await page.evaluate(()=>[window.submits,window.optionsClicked]),[0,0]);
      assert.equal(await page.locator('#country').inputValue(),'');
      assert.equal(result.filled.length,0);
    });
  }
});
