import assert from "node:assert/strict";
import AxeBuilder from "@axe-core/playwright";
import { createServer } from "node:http";
import { mkdir, readFile } from "node:fs/promises";
import { before, after, test } from "node:test";
import { chromium, expect } from "@playwright/test";

const root = new URL("../", import.meta.url);
const manifest=JSON.parse(await readFile(new URL('manifest.json',root),'utf8'));
let server, browser, base;
before(async () => {
  server = createServer(async (req, res) => {
    const name = new URL(req.url, "http://localhost").pathname.slice(1);
    if (!/^[a-z0-9.-]+$/.test(name)) { res.writeHead(404).end(); return; }
    try {
      const body = await readFile(new URL(name, root));
      res.setHeader("Content-Type", name.endsWith(".js") ? "text/javascript" : name.endsWith(".css") ? "text/css" : "text/html");
      res.end(body);
    } catch { res.writeHead(404).end(); }
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${server.address().port}`;
  browser = await chromium.launch();
});
after(async () => { await browser?.close(); await new Promise(resolve => server?.close(resolve)); });

async function workspace(run, { width = 400, seed = null } = {}) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: "reduce" });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", route => {
    const url = route.request().url();
    if (!url.startsWith(base)) return route.abort();
    if (seed && url.endsWith("/initial-data.json")) return route.fulfill({ contentType: "application/json", body: JSON.stringify(seed) });
    if (seed && url.endsWith("/initial-resume.pdf")) return route.fulfill({ contentType: "application/pdf", body: "%PDF-1.4\nfixture seeded resume\n%%EOF" });
    return route.continue();
  });
  await page.addInitScript(installedManifest => {
    const data = JSON.parse(localStorage.getItem("__testExtensionData") || "{}");
    globalThis.__storageData = data;
    globalThis.__extensionCalls = [];
    const event = { addListener() {}, removeListener() {} };
    let modelQueue = Promise.resolve();
    globalThis.chrome = {
      runtime: {
        getManifest: () => installedManifest,
        getURL: path => new URL(path, location.href).href,
        onMessage: event,
        sendMessage: async message => {
          if (message.type !== "jobpilot:model") throw new Error("Unknown mocked worker message");
          const result = modelQueue.then(async () => {
            try {
              const model = await import("./model.js");
              try { await model.initializeLocalData(); } catch { /* Optional seed cannot block the panel. */ }
              return { ok: true, result: await model.executeModelOperation(message.operation, message.args) };
            } catch (error) { return { ok: false, error: error.message }; }
          });
          modelQueue = result.then(() => {}, () => {});
          return result;
        },
      },
      storage: {
        local: {
          get: async keys => {
            if (keys == null) return structuredClone(data);
            if (typeof keys === "string") return { [keys]: structuredClone(data[keys]) };
            return Object.fromEntries((Array.isArray(keys) ? keys : Object.keys(keys)).map(key => [key, structuredClone(data[key] ?? keys[key])]));
          },
          set: async values => {
            Object.assign(data, structuredClone(values));
            localStorage.setItem("__testExtensionData", JSON.stringify(data));
          },
          remove: async keys => {
            for (const key of [keys].flat()) delete data[key];
            localStorage.setItem("__testExtensionData", JSON.stringify(data));
          },
        },
        onChanged: event,
      },
      tabs: {
        query: async () => [{ id: 17, url: "https://boards.greenhouse.io/example/jobs/123", title: "Software Engineer at Example Co" }],
        onActivated: event, onUpdated: event,
      },
      scripting: {
        executeScript: async request => {
          globalThis.__extensionCalls.push({ files: request.files, args: request.args });
          if (request.files) return [{ frameId: 0 }];
          if (request.args?.[0]?.probe) return [{frameId: 0, result: {pageUrl: 'https://boards.greenhouse.io/example/jobs/123',
            hasForm: true, isTop: true, visibleEmbeds: []}}];
          if (request.args?.[0]?.action) return [{ frameId: 0, result: {
            action: request.args[0].action, provider: "Greenhouse", pageUrl: "https://boards.greenhouse.io/example/jobs/123",
            filled: [], skipped: [], failed: [], required: [{ label: "Salary expectations", type: "text" }],
            resume: { status: "not-requested", message: "" },
          } }];
          return [{ frameId: 0, result: { company: "Example Co", title: "Software Engineer", url: "https://boards.greenhouse.io/example/jobs/123" } }];
        },
      },
    };
  },manifest);
  await page.goto(base + "/sidepanel.html");
  try { await run(page); assert.deepEqual(errors, [], "side panel must not throw browser errors"); }
  finally { await context.close(); }
}

async function expandMore(page) {
  const disclosure = page.locator('#more');
  if (!await disclosure.evaluate(node=>node.open)) await disclosure.locator('> summary').click();
  await expect(page.locator('[role=tablist]')).toBeVisible();
}

const twoResumes = {
  profile: {first_name: 'Example'},
  resumes: ['Default', 'General'].map(label => ({
    path: 'initial-resume.pdf', name: `${label}.pdf`, label,
  })),
};

test('résumé changes save immediately with pending notes and survive reopening', async () => {
  await workspace(async page => {
    const select = page.locator('#apply-resume');
    await expect(select.locator('option')).toHaveCount(3);
    const [initial, general] = await select.evaluate(el => Array.from(el.options).slice(1).map(o => o.value));
    await expect(select).toHaveValue(initial);
    const saved = await select.evaluate(el => {
      const notes = document.querySelector('#job-notes');
      notes.value = 'Keep this draft';
      notes.dispatchEvent(new Event('input', {bubbles: true}));
      // Inspect storage in the same event loop turn, before the panel can close.
      return [2, 1, 2].map(index => {
        el.selectedIndex = index;
        el.dispatchEvent(new Event('change', {bubbles: true}));
        return globalThis.__storageData.jobpilot_ui_v1?.selectedResumeId;
      });
    });
    assert.deepEqual(saved, [general, initial, general]);
    await page.reload();
    await expect(select).toHaveValue(general);
    await expect(page.locator('#job-notes')).toHaveValue('Keep this draft');
    assert.equal(await page.evaluate(() => __storageData.jobpilot_profile_v1.selected_resume_id), initial);
    await page.locator('#attach-resume').click();
    await expect(page.locator('#chosen-filename')).toHaveText('General.pdf');
    await page.locator('#cancel-attach').click();
    assert.equal(await page.evaluate(() => __extensionCalls.filter(c => c.args?.[0]?.resume).length), 0);
  }, {seed: twoResumes});
});

test('clearing the résumé does not restore the profile default on reopen', async () => {
  await workspace(async page => {
    const select = page.locator('#apply-resume');
    await expect(select.locator('option')).toHaveCount(3);
    await expandMore(page);
    await select.selectOption('');
    await page.reload();
    await expect(select.locator('option')).toHaveCount(3);
    await expect(select).toHaveValue('');
    await page.locator('#attach-resume').click();
    await expect(page.locator('#confirm-attach')).toBeDisabled();
  }, {seed: twoResumes});
});

test('résumé storage failure gives a visible warning', async () => {
  await workspace(async page => {
    const select = page.locator('#apply-resume');
    await expect(select.locator('option')).toHaveCount(3);
    await expandMore(page);
    await page.evaluate(() => {
      chrome.storage.local.set = async () => { throw new Error('Storage unavailable'); };
    });
    await select.selectOption({label: 'General'});
    await expect(page.locator('#notice')).toContainText('Could not save this workspace');
  }, {seed: twoResumes});
});

test("profile edits persist and an unanswered work-authorization question remains unknown", async () => {
  await workspace(async page => {
    await expect(page.locator('#extension-version')).toHaveText(` ${manifest.version}`);
    await expandMore(page);
    await page.locator('[data-tab="profile"]').click();
    await page.locator('[name="first_name"]').fill("Alex");
    await page.locator('[name="last_name"]').fill("Example");
    await page.locator('[name="preferred_name"]').fill("Lex");
    await page.locator('[name="address_line1"]').fill("123 Example Street");
    await page.locator('[name="address_line2"]').fill("Unit 2");
    await page.locator('[name="email"]').fill("alex@example.org");
    await page.locator('[name="city"]').fill("Austin");
    await page.locator("#save-profile").click();
    await expect(page.locator("#notice")).toContainText(/saved/i);
    await page.reload();
    await expect(page.locator('#extension-version')).toHaveText(` ${manifest.version}`);
    await expandMore(page);
    await page.locator('[data-tab="profile"]').click();
    await expect(page.locator('[name="email"]')).toHaveValue("alex@example.org");
    await expect(page.locator('[name="preferred_name"]')).toHaveValue("Lex");
    await expect(page.locator('[name="address_line1"]')).toHaveValue("123 Example Street");
    await expect(page.locator('[name="address_line2"]')).toHaveValue("Unit 2");
    await expect(page.locator('[name="work_authorized"]')).toHaveValue("");
    await expect(page.locator('[name="requires_sponsorship"]')).toHaveValue("");
    assert.equal(await page.evaluate(() => __extensionCalls.length), 0, "opening and editing the panel cannot inject into the job page");
  });
});

test("first-use seeded PDF enters real local IndexedDB and edited details survive restart", async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator('[data-tab="profile"]').click();
    await expect(page.locator('[name="email"]')).toHaveValue("seeded@example.org");
    await expect(page.locator("#resume-library")).toContainText("Seeded-Resume.pdf");
    const storedFile = await page.evaluate(async () => {
      const model = await import("./model.js");
      const profile = await model.getProfile();
      return model.getResume(profile.selected_resume_id);
    });
    assert.equal(storedFile.metadata.name, "Seeded-Resume.pdf");
    assert.ok(storedFile.dataUrl.startsWith("data:application/pdf;base64,"));
    assert.equal(Buffer.from(storedFile.dataUrl.split(",")[1], "base64").toString(), "%PDF-1.4\nfixture seeded resume\n%%EOF");
    await page.locator('[name="email"]').fill("edited@example.org");
    await page.locator("#save-profile").click();
    await expect(page.locator("#resume-upload")).toBeEnabled();
    await page.reload();
    await expandMore(page);
    await page.locator('[data-tab="profile"]').click();
    await expect(page.locator('[name="email"]')).toHaveValue("edited@example.org");
    await expect(page.locator("#resume-library")).toContainText("Seeded-Resume.pdf");
  }, { seed: { profile: { first_name: "Seeded", last_name: "Example", email: "seeded@example.org" },
    resumes: [{ path: "initial-resume.pdf", name: "Seeded-Resume.pdf", label: "Software" }] } });
});

test("saving started then submitted updates one record and stores the selected resume snapshot", async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator('[data-tab="profile"]').click();
    await page.locator("#resume-label").fill("Software engineering");
    await page.locator("#resume-upload").setInputFiles({ name: "Alex-Resume.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4\nfixture\n%%EOF") });
    await expect(page.locator("#resume-library")).toContainText("Alex-Resume.pdf");
    await page.locator('[data-tab="apply"]').click();
    await page.locator("#job-title").fill("Software Engineer");
    await page.locator("#job-company").fill("Example Co");
    await page.locator("#job-url").fill("https://boards.greenhouse.io/example/jobs/123?utm_source=test");
    const selected = await page.locator("#apply-resume option").evaluateAll(options => options.find(option => option.value)?.value);
    assert.ok(selected);
    await page.locator("#apply-resume").selectOption(selected);
    await page.locator("#save-started").click();
    await page.locator("#save-submitted").click();
    await page.locator('[data-tab="applications"]').click();
    await expect(page.locator("#application-list")).toContainText("Example Co");
    await expect(page.locator("#application-count")).toHaveText("1");
    await expect(page.locator("#application-list")).toContainText(/submitted/i);
    assert.equal(await page.evaluate(() => __extensionCalls.length), 0, "tracker controls do not submit or modify employer pages");
  });
});

test("local export contains records without embedding PDF bytes", async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator('[data-tab="profile"]').click();
    await page.locator('[name="first_name"]').fill("Alex");
    await page.locator("#save-profile").click();
    await expect(page.locator("#resume-upload")).toBeEnabled();
    await page.locator("#resume-upload").setInputFiles({ name: "Alex-Resume.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4\nfixture\n%%EOF") });
    await expect(page.locator("#resume-library")).toContainText("Alex-Resume.pdf");
    const downloadPromise = page.waitForEvent("download");
    await page.locator("#export-data").click();
    const download = await downloadPromise;
    const contents = await readFile(await download.path(), "utf8");
    assert.ok(contents.includes("Alex"));
    assert.ok(contents.includes("Alex-Resume.pdf"));
    assert.ok(!contents.includes("data:application/pdf"));
    assert.ok(!contents.includes(Buffer.from("%PDF-1.4\nfixture\n%%EOF").toString("base64")));
  });
});

test("autofill results show zero fills and the required answers that still need the applicant", async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator("#capture-job").click();
    await expect(page.locator("#job-company")).toHaveValue("Example Co");
    await expect(page.locator("#fill-details")).toBeEnabled();
    await page.locator("#fill-details").click();
    await expect(page.locator("#report-summary")).toContainText(/0.*filled|filled.*0/i);
    await expect(page.locator("#report-details")).toContainText("Salary expectations");
    const calls = await page.evaluate(() => __extensionCalls);
    assert.equal(calls.filter(call => call.args?.[0]?.action === "details").length, 1);
    assert.equal(calls.find(call => call.args?.[0]?.action === "details").args[0].resume, null);
  }, {seed: {profile: {first_name: "Alex"}}});
});

test("partial autofill exposes warnings and confirmed results without reporting that the action finished", async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator('#capture-job').click();
    await page.evaluate(() => {
      const execute = chrome.scripting.executeScript;
      chrome.scripting.executeScript = async request => {
        if (!request.args?.[0]?.action) return execute(request);
        __extensionCalls.push({files: request.files, args: request.args});
        return [{frameId: 0, result: {action: 'details', status: 'partial', filled: [{label: 'Email'}], skipped: [],
          failed: [{label: 'Location', reason: 'The form replaced this field'}], required: [{label: 'Location'}],
          warnings: ['Location selection still needs review']}}];
      };
    });
    await page.locator('#fill-details').click();
    await expect(page.locator('#report-summary')).toContainText('Autofill needs attention');
    await expect(page.locator('#report-summary')).toContainText('1 field confirmed filled');
    await expect(page.locator('#report-details')).toContainText('Location selection still needs review');
    await expect(page.locator('#notice')).not.toContainText('Autofill finished');
    await expect(page.locator('#fill-details')).toBeEnabled();
    assert.equal(await page.evaluate(() => __extensionCalls.filter(call => call.args?.[0]?.action === 'details').length), 1);
  }, {seed: {profile: {first_name: "Alex"}}});
});

test("a disconnected new action replaces an older successful report and leaves profile data intact", async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator('#capture-job').click();
    await page.evaluate(async () => {
      await chrome.storage.local.set({jobpilot_ui_v1: {job: {title: 'Software Engineer', company: 'Example Co',
        url: 'https://boards.greenhouse.io/example/jobs/123'}, report: {uiAction: 'details', status: 'complete',
        frames: [{frameId: 0, filled: [{label: 'Old result'}, {label: 'Second old result'}]}]}}});
    });
    await page.reload();
    await expect(page.locator('#report-summary')).toContainText('2 fields confirmed filled');
    await page.evaluate(() => {
      chrome.scripting.executeScript = async () => { throw new Error('The document was removed'); };
    });
    await page.locator('#fill-details').click();
    await expect(page.locator('#report-summary')).toContainText('Autofill interrupted');
    await expect(page.locator('#report-summary')).toContainText('0 fields confirmed filled');
    await expect(page.locator('#report-details')).not.toContainText('Old result');
    await expect(page.locator('#report-details')).toContainText('Inspect the current page');
    await expect(page.locator('#fill-details')).toBeEnabled();
    await expandMore(page);
    await page.locator('[data-tab="profile"]').click();
    await expect(page.locator('[name="email"]')).toHaveValue('seeded@example.org');
    await expect(page.locator('#resume-library')).toContainText('Seeded-Resume.pdf');
  }, {seed: {profile: {first_name: 'Seeded', last_name: 'Example', email: 'seeded@example.org'},
    resumes: [{path: 'initial-resume.pdf', name: 'Seeded-Resume.pdf'}]}});
});

test("closing the panel during a pending action restores an interrupted result without automatic replay", async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator('#capture-job').click();
    await page.evaluate(() => {
      chrome.scripting.executeScript = () => new Promise(() => {});
    });
    await page.locator('#fill-details').click();
    await expect(page.locator('#report-summary')).toContainText('Action in progress');
    await expect.poll(() => page.evaluate(() => __storageData.jobpilot_ui_v1?.report?.status)).toBe('running');
    await expect.poll(() => page.evaluate(() => __storageData.jobpilot_runs_v1?.[0]?.status)).toBe('running');
    await page.reload();
    await expect(page.locator('#notice')).toContainText('Last action interrupted');
    await expect(page.locator('[role=tablist]')).toBeHidden();
    await expandMore(page);
    await expect(page.locator('#report-summary')).toContainText('Autofill interrupted');
    await expect(page.locator('#report-details')).toContainText('Its final result is unknown');
    await expect(page.locator('#fill-details')).toBeEnabled();
    assert.equal(await page.evaluate(() => __storageData.jobpilot_runs_v1.length), 1);
    assert.equal(await page.evaluate(() => __storageData.jobpilot_runs_v1[0].health), 'problem');
    assert.ok(await page.evaluate(() => __storageData.jobpilot_runs_v1[0].warnings.includes('panel_closed')));
    assert.equal(await page.evaluate(() => __extensionCalls.length), 0, 'opening the panel must not replay an uncertain action');
  }, {seed: {profile: {first_name: "Alex"}}});
});

test("an interrupted inspection cannot claim that no required fields remain", async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator('#capture-job').click();
    await page.evaluate(() => {
      chrome.scripting.executeScript = async () => { throw new Error('The document was removed'); };
    });
    await page.locator('#inspect-form').click();
    await expect(page.locator('#report-summary')).toContainText('Inspection was incomplete');
    await expect(page.locator('#report-summary')).not.toContainText('No empty visible required fields');
  });
});

test('a failed autofill is automatically logged, survives another run and exports diagnostic evidence only', async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator('#capture-job').click();
    await page.evaluate(() => {
      const execute = chrome.scripting.executeScript;
      chrome.scripting.executeScript = async request => request.args?.[0]?.action === 'details'
        ? [{frameId: 0, result: {status: 'partial', pageUrl: 'https://boards.greenhouse.io/example/jobs/123?secret=token',
          failed: [{label: 'Location', value: 'private address', reason: 'This field changed or is ambiguous. Review it manually.'}],
          skipped: [{label: 'Resume Private Example.pdf', reason:'Use Attach résumé separately'}],
          resume: {status: 'failed', filename: 'private.pdf', dataUrl: 'private bytes', message: 'Exception for private@example.org'}}}]
        : execute(request);
    });
    await page.locator('#fill-details').click();
    await expect(page.locator('#report-log-status')).toContainText('Saved in History');
    await expect(page.locator('#problem-count')).toHaveText('1');
    await page.locator('#inspect-form').click();
    await expect(page.locator('#report-summary')).toContainText('required');
    await page.locator('#clear-report').click();
    await page.reload();
    await expandMore(page);
    await page.locator('[data-tab="history"]').click();
    await expect(page.locator('#run-history')).toContainText('Fill details');
    await expect(page.locator('#run-history')).toContainText('Location');
    assert.equal(await page.evaluate(() => __storageData.jobpilot_runs_v1.length), 2);
    const downloading = page.waitForEvent('download');
    await page.locator('#export-problems').click();
    const download = await downloading;
    const text = await readFile(await download.path(), 'utf8');
    const exported = JSON.parse(text);
    assert.equal(exported.runs.length, 1);
    assert.equal(exported.runs[0].frames[0].failed[0].reason, 'ambiguous_field');
    for (const secret of ['private address', 'private.pdf', 'Private Example', 'private bytes', 'private@example.org', '?secret', 'token']) assert.ok(!text.includes(secret));
    const path = process.env.JOBPILOT_TEST_ARTIFACTS || '/tmp/jobpilot-extension-checks';
    await mkdir(path, {recursive: true});
    await page.screenshot({path: path + '/jobpilot-problem-history.png', fullPage: true});
  }, {seed: {profile: {first_name: "Alex"}}});
});

test('expected manual answers stay out of open problems until reported, with reversible resolution', async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator('#capture-job').click();
    await page.locator('#inspect-form').click();
    await expect(page.locator('#report-log-status')).toContainText('Saved in History');
    await expect(page.locator('#problem-count')).toHaveText('0');
    await page.locator('#report-problem').click();
    await expect(page.locator('[data-tab="history"]')).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator('#problem-count')).toHaveText('1');
    await page.getByRole('button', {name: 'Mark resolved', exact: true}).click();
    await expect(page.locator('#problem-count')).toHaveText('0');
    await page.locator('#history-filter').selectOption('all');
    await expect(page.locator('#run-history')).toContainText('Resolved');
    await page.getByRole('button', {name: 'Reopen', exact: true}).click();
    await expect(page.locator('#problem-count')).toHaveText('1');
    await page.reload();
    await expect(page.locator('#problem-count')).toHaveText('1');
  });
});

test('diagnostic storage failure preserves action results without retrying autofill', async () => {
  await workspace(async page => {
    await expandMore(page);
    await page.locator('#capture-job').click();
    await page.evaluate(() => {
      const send = chrome.runtime.sendMessage;
      chrome.runtime.sendMessage = message => message.operation === 'saveRun'
        ? Promise.resolve({ok: false, error: 'Storage quota exceeded'}) : send(message);
    });
    await page.locator('#fill-details').click();
    await expect(page.locator('#notice')).toContainText('history could not be saved');
    await expect(page.locator('#report-summary')).toContainText('confirmed filled');
    await expect(page.locator('#report-problem')).toBeDisabled();
    assert.equal(await page.evaluate(() => __extensionCalls.filter(call => call.args?.[0]?.action === 'details').length), 1);
  }, {seed: {profile: {first_name: "Alex"}}});
});

test('the last pre-history report migrates once without replaying actions or copying answers', async () => {
  await workspace(async page => {
    await page.evaluate(async () => chrome.storage.local.set({jobpilot_ui_v1: {
      job: {company: 'Example', title: 'Engineer', url: 'https://jobs.ashbyhq.com/example/req/application'},
      report: {uiAction: 'details', status: 'partial', checkedAt: '2026-10-08T10:00:00Z',
        frames: [{failed: [{label: 'Email', value: 'private@example.org', reason: 'This field changed or is ambiguous. Review it manually.'}]}]},
    }}));
    await page.reload();
    await expect(page.locator('#report-log-status')).toContainText('Saved in History');
    await page.reload();
    await expect(page.locator('#problem-count')).toHaveText('1');
    const records = await page.evaluate(() => __storageData.jobpilot_runs_v1);
    assert.equal(records.length, 1);
    assert.equal(records[0].startedAt, '2026-10-08T10:00:00.000Z');
    assert.equal(records[0].version, '', 'a migrated report must not claim it ran on the new version');
    assert.ok(!JSON.stringify(records).includes('private@example.org'));
    assert.equal(await page.evaluate(() => __extensionCalls.length), 0);
  });
});

test("panel fits narrow widths and keeps keyboard navigation available", async () => {
  await workspace(async page => {
    const overflowing = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
    assert.equal(overflowing, false);
    await expandMore(page);
    await page.locator('[data-tab="apply"]').focus();
    await page.keyboard.press("ArrowRight");
    await expect(page.locator('[data-tab="profile"]')).toBeFocused();
    await expect(page.locator('[data-tab="profile"]')).toHaveAttribute("aria-selected", "true");
    const path = process.env.JOBPILOT_TEST_ARTIFACTS || "/tmp/jobpilot-extension-checks";
    await mkdir(path, { recursive: true });
    await page.screenshot({ path: path + "/jobpilot-profile-narrow.png", fullPage: true });
  }, { width: 320 });
});


const pdfSeed = {
  profile: {first_name:'Example'},
  resumes: [{path:'initial-resume.pdf',name:'Example-Engineer.pdf',label:'Engineering'}],
};
const quickControls = ['Fill details','Attach résumé','More'];

async function assertCompact(page) {
  await expect(page.locator('#fill-details')).toBeEnabled();
  const controls = page.locator('button:visible,summary:visible,select:visible,input:visible,textarea:visible,a:visible');
  assert.deepEqual(await controls.allTextContents(), quickControls);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
}

async function auditPanel(page) {
  const result = await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze();
  assert.deepEqual(result.violations.map(item=>[item.id,item.nodes.map(node=>node.target)]),[]);
}

test('only two actions and More appear on every open, including a saved tab', async ()=>{
  await workspace(async page=>{
    for (const width of [280,320,400]) {
      await page.setViewportSize({width,height:600});
      await assertCompact(page);
    }
    await auditPanel(page);
    await page.locator('#fill-details').focus();
    await page.keyboard.press('Tab');
    await expect(page.locator('#attach-resume')).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(page.locator('#more > summary')).toBeFocused();
    await page.keyboard.press('Space');
    await page.locator('#tab-history').click();
    await expect.poll(()=>page.evaluate(()=>__storageData.jobpilot_ui_v1?.tab)).toBe('history');
    await page.reload();
    await assertCompact(page);
    await expandMore(page);
    await expect(page.locator('#panel-history')).toBeVisible();
    assert.equal(await page.evaluate(()=>__extensionCalls.length),0);
  });
});

test('empty actions lead directly to their setup fields, never to the employer', async ()=>{
  await workspace(async page=>{
    await page.locator('#fill-details').click();
    await expect(page.locator('[name=first_name]')).toBeFocused();
    await page.locator('[name=first_name]').fill('Example');
    await page.locator('#more > summary').click();
    await page.locator('#fill-details').click();
    await expect(page.locator('#notice')).toContainText('Save your changes');
    await expect(page.locator('#save-profile')).toBeFocused();
    await page.locator('#more > summary').click();
    await page.locator('#attach-resume').click();
    await expect(page.locator('#resume-upload')).toBeFocused();
    await expect(page.locator('[name=first_name]')).toHaveValue('Example');
    assert.equal(await page.evaluate(()=>__extensionCalls.length),0);
  },{width:280});
});

test('Fill details works directly from the collapsed panel and shows a short result', async ()=>{
  await workspace(async page=>{
    await page.locator('#fill-details').click();
    await expect(page.locator('#notice')).toContainText('0 filled. 1 required.');
    await assertCompact(page);
    await expandMore(page);
    await expect(page.locator('#report-details')).toContainText('Salary expectations');
    const actions=await page.evaluate(()=>__extensionCalls.filter(c=>c.args?.[0]?.action));
    assert.deepEqual(actions.map(call=>call.args[0].action),['details']);
    assert.equal(actions[0].args[0].resume,null);
  },{seed:pdfSeed});
});

test('picker shows the PDF, Escape cancels, and only confirmation sends a single file', async ()=>{
  await workspace(async page=>{
    await expect(page.locator('#attach-resume')).toBeEnabled();
    const original = await page.locator('#apply-resume').inputValue();
    await page.locator('#attach-resume').click();
    await expect(page.locator('#chosen-filename')).toHaveText('Example-Engineer.pdf');
    await expect(page.locator('#resume-destination')).toHaveText('boards.greenhouse.io');
    await auditPanel(page);
    await page.locator('#resume-choice').selectOption('');
    await expect(page.locator('#confirm-attach')).toBeDisabled();
    await page.keyboard.press('Escape');
    await expect(page.locator('dialog')).toBeHidden();
    assert.equal(await page.locator('#apply-resume').inputValue(),original);
    assert.equal(await page.evaluate(()=>__extensionCalls.length),0);
    await page.evaluate(()=>{
      const execute=chrome.scripting.executeScript;
      chrome.scripting.executeScript=async req=>{
        const results=await execute(req);
        if (req.args?.[0]?.action==='resume') results[0].result.resume={status:'prepared'};
        return results;
      };
    });
    await page.locator('#attach-resume').click();
    await page.locator('#confirm-attach').click();
    await expect(page.locator('#notice')).toContainText('Check that the page accepted it');
    const calls=await page.evaluate(()=>__extensionCalls.filter(c=>c.args?.[0]?.resume));
    assert.equal(calls.length,1);
    assert.equal(calls[0].args[0].resume.metadata.name,'Example-Engineer.pdf');
    assert.deepEqual(calls[0].args[0].profile,{});
    await assertCompact(page);
  },{width:280,seed:pdfSeed});
});

test('Only a confirmed résumé earns an attachment success message', async ()=>{
  for (const [status, notice, summary] of [
    ['prepared', /upload unconfirmed/i, /selected.*upload unconfirmed/i],
    ['failed', /upload failed/i, /upload failed/i],
    ['no-target', /no unique résumé field/i, /no unique résumé field/i],
    ['already-attached', /existing attachment/i, /existing attachment/i],
    ['accepted', /page shows the résumé/i, /Attached Example-Engineer\.pdf/],
  ]) {
    await workspace(async page=>{
      await page.evaluate(status=>{
        const execute=chrome.scripting.executeScript;
        chrome.scripting.executeScript=async req=>{
          const results=await execute(req);
          if (req.args?.[0]?.action==='resume') Object.assign(results[0].result,{
            status:['accepted','already-attached'].includes(status)?'complete':'partial',
            resume:{status,filename:'Example-Engineer.pdf'},
            required:status==='prepared'?[{label:'Location (City)*',type:'combobox'}]:[],
          });
          return results;
        };
      },status);
      await page.locator('#attach-resume').click();
      await page.locator('#confirm-attach').click();
      await expect(page.locator('#notice')).toContainText(notice);
      await expandMore(page);
      const upload=page.locator('#report-upload');
      await expect(upload).toBeVisible();
      if (status==='prepared') await expect(page.locator('#report-details')).toContainText('Location (City)*');
      assert.equal(await upload.evaluate(el=>el.classList.contains('good')),status==='accepted');
      // The newer panel adds a checklist to the shared report.
      const checklist=page.locator('#report-checklist');
      if (await checklist.count()) {
        await expect(checklist).toContainText(summary);
        if (status==='prepared') await expect(checklist).toContainText(/Left for you.*Location \(City\)/);
        if (status!=='accepted') await expect(checklist).not.toContainText(/\battached\b/i);
        if (!['accepted','already-attached'].includes(status)) {
          await expect(checklist).not.toContainText(/✓|submit when ready|no required gaps/i);
          await expect(checklist).toContainText(/check|review|manually/i);
        }
        if (status==='prepared' && process.env.JOBPILOT_TEST_ARTIFACTS) {
          await mkdir(process.env.JOBPILOT_TEST_ARTIFACTS,{recursive:true});
          await page.locator('#report-card').screenshot({path:process.env.JOBPILOT_TEST_ARTIFACTS+'/unconfirmed.png'});
        }
      }
    },{width:320,seed:pdfSeed});
  }
});

test('a changed role or a different tab with the same role cancels a pending attachment', async ()=>{
  for (const [id,role] of [[17,456],[18,123]]) {
    await workspace(async page=>{
      await page.locator('#attach-resume').click();
      await expect(page.locator('dialog')).toBeVisible();
      await page.evaluate(({id,role})=>{
        chrome.tabs.query=async()=>[{id,url:'https://boards.greenhouse.io/example/jobs/'+role}];
      },{id,role});
      await page.locator('#confirm-attach').click();
      await expect(page.locator('#notice')).toContainText('tab or job changed');
      assert.equal(await page.evaluate(()=>__extensionCalls.length),0);
    },{seed:pdfSeed});
  }
});

test('a file removed after opening the picker cannot be attached', async ()=>{
  await workspace(async page=>{
    await page.locator('#attach-resume').click();
    await expect(page.locator('dialog')).toBeVisible();
    await page.evaluate(async()=>{
      const model=await import('./model.js');
      await model.deleteResume(document.querySelector('#resume-choice').value);
    });
    await page.locator('#confirm-attach').click();
    await expect(page.locator('#notice')).toContainText('no longer in the library');
    assert.equal(await page.evaluate(()=>__extensionCalls.length),0);
  },{seed:pdfSeed});
});
