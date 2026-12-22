import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {after, before, test} from 'node:test';
import {chromium} from '@playwright/test';

// Both builds run these fixtures. Only the newer build supports saved disclosures.
const script = await readFile(new URL('../content.js', import.meta.url), 'utf8');
const withPreferences = process.env.JOBPILOT_TEST_DISCLOSURES === '1';
const profile = {portfolio_url:'https://example.org/work', country:'USA', phone:'+1 212 555 0100'};
const resume = {metadata:{name:'sample.pdf'},dataUrl:'data:application/pdf;base64,JVBERi0xLjQK'};
let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

async function fixture(provider, html, check) {
  const page = await browser.newPage({serviceWorkers:'block'});
  const url = provider === 'ashby' ? 'https://jobs.ashbyhq.com/example/job/application'
    : 'https://job-boards.greenhouse.io/example/jobs/123';
  await page.route('**/*', route => route.request().url() === url && route.request().method() === 'GET'
    ? route.fulfill({contentType:'text/html; charset=utf-8',body:html}) : route.abort());
  try {
    await page.goto(url);
    await page.evaluate(() => {
      window.submissions = 0;
      document.addEventListener('submit', e => { e.preventDefault(); window.submissions++; });
    });
    await page.addScriptTag({content:script});
    await check(page, (action='details', saved=profile, scopeId) =>
      page.evaluate(args=>globalThis.__jobpilotRun(args),{action,profile:saved,resume,scopeId}));
    assert.equal(await page.evaluate(()=>window.submissions),0);
  } finally { await page.close(); }
}

const parser = '<div class="ashby-application-form-autofill-pane"><div class="ashby-application-form-autofill-input-root"><h3>Autofill from resume</h3><input type="file"></div></div>';
const file = (id, title='Résumé') => `<div class="ashby-application-form-field-entry">
  <label class="ashby-application-form-question-title">${title}</label>
  <input type="file" hidden id="${id}" onchange="this.parentElement.append(this.files[0].name)"></div>`;
const application = body => `<form class="ashby-application-form-container">${body}<button>Submit</button></form>`;
const files = page => page.locator('[type=file]').evaluateAll(els=>els.map(el=>el.files.length));

test('Ashby ignores a separate parser form and attaches only to the application résumé', async () => {
  await fixture('ashby','<form>'+parser+'</form>'+application(file('upload')+file('cover','Cover letter')+
    '<fieldset disabled>'+file('disabled')+'</fieldset>'),async (page,run)=>{
    const probe=await page.evaluate(()=>globalThis.__jobpilotDiscover());
    assert.equal(probe.ambiguous,false);
    assert.ok(probe.scopeId);
    assert.equal((await run('resume',profile,probe.scopeId)).resume.status,'accepted');
    assert.equal((await run('resume')).resume.status,'already-attached');
    assert.deepEqual(await files(page),[0,1,0,0]);
  });
});

test('Ashby skips the in-form parser and refuses ambiguous, helper-only or replaced forms', async () => {
  const helper='<div><h3>Autofill from résumé</h3><input type="file" id="resume"></div>';
  for (const body of [parser,helper,parser+file('first')+file('second'),file('resume','Cover letter')]) {
    await fixture('ashby',application(body),async (page,run)=>{
      const result=await run('resume');
      assert.ok(result.status==='interrupted' || result.resume.status==='no-target',body);
      assert.ok((await files(page)).every(count=>count===0));
    });
  }
  await fixture('ashby',application(parser+file('target')),async (page,run)=>{
    const {scopeId}=await page.evaluate(()=>globalThis.__jobpilotDiscover());
    await page.evaluate(()=>document.forms[0].replaceWith(document.forms[0].cloneNode(true)));
    assert.equal((await run('resume',profile,scopeId)).status,'interrupted');
    assert.deepEqual(await files(page),[0,0]);
    assert.equal((await run('resume')).resume.status,'accepted');
    assert.deepEqual(await files(page),[0,1]);
  });
});

test('Ashby only uses an explicit personal website label for the optional suffix', async () => {
  const field = (id,title,value='') => `<div class="ashby-application-form-field-entry">
    <label class="ashby-application-form-question-title">${title}</label><input id="${id}" value="${value}"></div>`;
  await fixture('ashby',application(field('q1','Personal Website (optional)')+field('q2','Personal website (optional)','keep')+
    field('website','Team website (optional)')+field('personal_website_optional','Sample link')+
    field('q3','Reference personal website (optional)')+field('q4','Personal website (optional) and explanation')),async (page,run)=>{
    assert.deepEqual((await run()).filled.map(f=>f.key),['portfolio_url']);
    assert.deepEqual(await page.locator('input').evaluateAll(els=>els.map(el=>el.value)),[profile.portfolio_url,'keep','','','','']);
  });
});

// React Select hides the search input after committing a value. The visible
// country chip contains a shared dial code and a country-specific flag.
function dropdown(id, mode='normal') {
  const country=id==='country';
  const options=country ? '<div role="option"><span class="iti__flag iti__ca"></span>Canada +1</div><div role="option"><span class="iti__flag iti__us"></span>United States +1</div>'
    : '<div role="option">Female</div><div role="option">Decline To Self Identify</div>';
  return `<div class="select-shell"><label for="${id}">${country?'Country':'Gender'}</label>
    <div class="select__control"><input id="${id}" role="combobox" aria-expanded="false"></div>
    <div id="${id}-choices" role="listbox" hidden>${options}</div>
    <script>{
      const el=document.getElementById('${id}'), ctrl=el.parentElement, menu=document.getElementById('${id}-choices');
      const open=()=>{ el.setAttribute('aria-controls',menu.id); el.setAttribute('aria-expanded','true'); menu.hidden=false; };
      ctrl.onmousedown=open;
      // The live React control ignores a synthetic ArrowDown.
      const mode='${mode}';
      const target=menu.lastElementChild;
      if(mode==='disabled') target.setAttribute('aria-disabled','true');
      if(mode==='duplicate') menu.append(target.cloneNode(true));
      if(mode==='changed') target.onmousedown=()=>menu.append(target.cloneNode(true));
      if(mode==='edit') target.onmousedown=()=>{el.value='my search';};
      menu.onclick=e=>{
        ctrl.dataset.clicked='1';
        if(mode==='ignored')return;
        const chip=document.createElement('div');
        chip.className='select__single-value';
        if ('${id}'==='country') {
          if(mode!=='codeOnly')chip.append(mode==='canada'?menu.firstElementChild.firstElementChild.cloneNode():e.target.firstElementChild.cloneNode());
          chip.append(mode==='badCode'?'+44':'+1');
        } else chip.textContent=e.target.textContent;
        if(mode==='invisible')chip.hidden=true;
        ctrl.prepend(chip);
        el.style.opacity='0'; el.value='';
        if(mode!=='open'){ menu.hidden=true; el.setAttribute('aria-expanded','false'); el.removeAttribute('aria-controls'); }
      };
    }</script></div>`;
}
const phone = mode => '<fieldset class="phone-input"><legend>Phone</legend>'+dropdown('country',mode)+'<input type="tel" id="phone"></fieldset>';
const form = body => '<form id="application-form">'+body+'<button>Submit</button></form>';

test('Greenhouse confirms a retained matching country flag and code when the search goes transparent',async()=>{
  await fixture('greenhouse',form(phone()),async(page,run)=>{
    const result=await run();
    assert.ok(result.filled.some(f=>f.key==='country'),JSON.stringify(result.failed));
    assert.equal(await page.locator('.select__single-value .iti__us').count(),1);
    assert.equal((await run()).filled.length,0);
  });
});

test('Greenhouse rejects ambiguous dial codes, wrong or invisible chips and uncommitted selections',async()=>{
  for(const mode of ['canada','codeOnly','badCode','invisible','open','ignored']){
    await fixture('greenhouse',form(phone(mode)),async(page,run)=>{
      const result=await run();
      assert.equal(await page.locator('[data-clicked]').count(),1,mode);
      assert.ok(!result.filled.some(f=>f.key==='country'),mode);
    });
  }
});

test('Greenhouse refuses conflicting numbers, disabled and duplicated options and mid-click changes',async()=>{
  for(const mode of ['conflict','disabled','duplicate','changed','edit']){
    await fixture('greenhouse',form(phone(mode)),async(page,run)=>{
      const result=await run('details',mode==='conflict'?{...profile,phone:'+44 20 7946 0000'}:profile);
      assert.ok(!result.filled.some(f=>f.key==='country'),mode);
      assert.equal(await page.locator('[data-clicked]').count(),0,mode);
      if(mode==='edit')assert.equal(await page.locator('#country').inputValue(),'my search');
    });
  }
});

test('Gender stays manual without a saved preference and requires explicit support for decline',async()=>{
  await fixture('greenhouse',form(dropdown('gender')),async(page,run)=>{
    await run();
    assert.equal(await page.locator('[data-clicked]').count(),0);
    const result=await run('details',{disclosure_preferences:{other_demographics:'decline'}});
    assert.equal(await page.locator('[data-clicked]').count(),withPreferences?1:0);
    assert.equal(result.filled.some(f=>f.key==='disclosure_preferences.other_demographics'),withPreferences);
    if(withPreferences)assert.equal(await page.locator('.select__single-value').textContent(),'Decline To Self Identify');
  });
});

test('A duplicated native value cannot select a different country',async()=>{
  await fixture('greenhouse',form('<label for="country">Country</label><select id="country"><option value="">Select</option><option value="1">Canada</option><option value="1">United States</option></select>'),async(page,run)=>{
    await run();
    assert.equal(await page.locator('select').inputValue(),'');
  });
});

test('Greenhouse continues after a city lookup disables itself, without treating a search as an answer',async()=>{
  const city=`<div class="select-shell"><label for="candidate-location">Location (City)*</label>
    <div class="select__control"><input role="combobox" id="candidate-location"
      oninput="setTimeout(()=>this.disabled=true,25)"></div></div>`;
  await fixture('greenhouse',form(city+dropdown('gender')+'<label>First Name<input id="first_name"></label>'),async(page,run)=>{
    const result=await run('details',{city:'Example',first_name:'Alex',disclosure_preferences:{other_demographics:'decline'}});
    assert.equal(await page.locator('#candidate-location').isDisabled(),true);
    assert.equal(await page.locator('#first_name').inputValue(),'Alex');
    assert.ok(!result.filled.some(f=>f.key==='location'));
    assert.equal(result.filled.some(f=>f.key==='disclosure_preferences.other_demographics'),withPreferences);
    for (const report of [result, await run('inspect'), await run('resume')]) {
      assert.deepEqual(report.required.filter(row=>row.label.includes('Location')),
        [{label:'Location (City)*',type:'combobox'}],report.action);
    }
    // Recheck current DOM state. Neither a search string nor a stale failure is an answer.
    await page.locator('.select__control').first().evaluate(control=>{
      const selection=document.createElement('span');
      selection.className='select__single-value';
      selection.textContent='Example, NY';
      control.append(selection);
    });
    assert.ok(!(await run('inspect')).required.some(row=>row.label.includes('Location')));
  });
});

test('Only a visible, required Greenhouse city in the application can be reported while disabled',async()=>{
  const city=(label,attrs='')=>`<div class="select__control"><input role="combobox" disabled aria-label="${label}" ${attrs}></div>`;
  const requiredCity=city('City','aria-required="true" value="search text"');
  const body=form('<label>First Name<input></label>'+requiredCity+
    city('Location (City)')+city('Country*')+city('Location (City)*','hidden')+
    '<fieldset><legend>Emergency contact</legend>'+requiredCity+'</fieldset>')+
    '<form aria-label="Newsletter">'+requiredCity+'</form>';
  for (const provider of ['greenhouse','ashby']) {
    await fixture(provider,body,async(page,run)=>{
      const report=await run('details',{city:'Example'});
      assert.deepEqual(report.required,provider==='greenhouse'?[{label:'City',type:'combobox'}]:[]);
      assert.equal(await page.locator('[role=combobox]').first().inputValue(),'search text');
      assert.ok(!report.filled.length && !report.failed.length);
      assert.equal(await page.locator('[role=combobox]:enabled').count(),0);
    });
  }
});

test('A disabled city widget stays visible when Greenhouse hides just the search input',async()=>{
  const control=`<label for="candidate-location">Location (City)*</label>
    <div class="select__control select__control--is-disabled select__control--error">
      <div class="select__input-container" style="visibility:hidden">
        <input id="candidate-location" class="select__input" disabled role="combobox" aria-required="true">
      </div>
    </div>`;
  await fixture('greenhouse',form('<label>First Name<input></label>'+control),async(page,run)=>{
    assert.equal(await page.locator('#candidate-location').isVisible(),false);
    for (const action of ['inspect','details','resume']) {
      const {required}=await run(action,{city:'Example'});
      assert.deepEqual(required,[{label:'Location (City)*',type:'combobox'}],action);
    }
    await page.locator('.select__control').evaluate(el=>el.hidden=true);
    assert.deepEqual((await run('inspect')).required,[]);
  });
});

test('Rechecking a re-enabled city does not duplicate a required gap',async()=>{
  await fixture('greenhouse',form('<label>First Name<input></label><div class="select__control"><input role="combobox" disabled aria-label="Location (City)*"></div>'),async(page,run)=>{
    assert.equal((await run('inspect')).required.length,1);
    await page.locator('[role=combobox]').evaluate(el=>el.disabled=false);
    assert.equal((await run('inspect')).required.length,1);
  });
});

test('Ashby upload error outside the form takes precedence over the optimistic filename',async()=>{
  const body=application(file('upload','Resume*'))+`<script>
    document.addEventListener('change',event=>{
      const name=event.target.files[0].name;
      setTimeout(()=>{
        const toast=document.createElement('div');
        toast.className='_toast_mock _negative_mock';
        toast.innerHTML='<h2>ERROR</h2><p></p>';
        toast.querySelector('p').textContent=name+' failed to upload';
        document.body.append(toast);
      },350);
    });
  </script>`;
  await fixture('ashby',body,async(page,run)=>{
    assert.equal((await run('resume')).resume.status,'failed');
    await page.locator('._toast_mock').evaluate(el=>el.remove());
    await page.addScriptTag({content:script});
    const inspected=await run('inspect');
    assert.deepEqual(inspected.required,[{label:'Resume*',type:'file'}]);
    assert.equal((await run('resume')).resume.status,'failed');
    assert.deepEqual(await files(page),[1]);
    await page.locator('#upload').evaluate(el=> {
      const f=new DataTransfer();
      f.items.add(new File(['different bytes'],'sample.pdf',{type:'application/pdf'}));
      el.files=f.files;
    });
    assert.deepEqual((await run('inspect')).required,[]);
  });
});

test('Hidden errors and errors for another file cannot reject a displayed Ashby résumé',async()=>{
  await fixture('ashby', application(file('upload'))+
    '<div role="alert" hidden>sample.pdf failed to upload</div><div class="_toast_mock"><p>other-sample.pdf failed to upload</p></div>',
    async(page,run)=>assert.equal((await run('resume')).resume.status,'accepted'));
});

test('Reinspection keeps a pending upload required and recognizes a later rendered file without replacing it',async()=>{
  const body=form('<div class="field"><label for="resume">Resume*</label><input id="resume" type="file" required><span id="result"></span></div>');
  await fixture('greenhouse',body,async(page,run)=>{
    assert.equal((await run('resume')).resume.status,'prepared');
    for (const html of ['', '<progress></progress>sample.pdf','Uploading sample.pdf']) {
      await page.locator('#result').evaluate((el,text)=>el.innerHTML=text,html);
      assert.deepEqual((await run('inspect')).required,[{label:'Resume*',type:'file'}]);
    }
    await page.locator('#result').evaluate(el=>el.textContent='sample.pdf');
    assert.deepEqual((await run('inspect')).required,[]);
    assert.deepEqual(await files(page),[1]);
  });
});
