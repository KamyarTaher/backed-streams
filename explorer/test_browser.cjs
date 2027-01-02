"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const data = require("./data.json");
const t = data.tables;
const { capacity, operator, pilot } = t.parameters;
const format = (value, digits = 2) => Number(value).toLocaleString("en-US", {
  minimumFractionDigits: digits, maximumFractionDigits: digits,
});

function unavailable(message) {
  console.error(message);
  process.exit(77);
}

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch (error) {
  if (error.code === "MODULE_NOT_FOUND") unavailable("Playwright is unavailable");
  throw error;
}

async function main() {
  const scratch = path.resolve(process.argv[2]);
  assert.ok(path.basename(scratch).startsWith("backed-streams-browser-"));
  const profile = fs.mkdtempSync(path.join(scratch, "profile-"));
  const context = await chromium.launchPersistentContext(profile, {
    headless: true, offline: true, colorScheme: "light", acceptDownloads: true,
    viewport: { width: 1366, height: 900 }, serviceWorkers: "block",
    args: ["--disable-background-networking", "--no-first-run"],
  }).catch(error => {
    if (error.message.includes("Executable doesn't exist")) unavailable("Packaged Chromium is unavailable");
    throw error;
  });
  try {
    const page = context.pages()[0];
    page.setDefaultTimeout(5000);
    const requests = new Set(), errors = [];
    const local = new Set(["index.html", "styles.css", "data.js", "app.js"].map(
      file => pathToFileURL(path.join(__dirname, file)).href));
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => {
      if (message.type() === "error") errors.push(message.text());
    });
    context.on("request", request => {
      requests.add(request.url());
      if (!local.has(request.url()) && !request.url().startsWith("blob:")) errors.push(request.url());
    });
    await context.route("**/*", route => local.has(route.request().url()) ?
      route.continue() : route.abort());
    await page.goto(pathToFileURL(path.join(__dirname, "index.html")).href);
    const content = selector => page.locator(selector).innerText();
    const button = selector => page.locator(selector).click();
    async function panel(id) {
      await button('nav a[href="#' + id + '"]');
      await page.waitForSelector("#" + id + ":visible");
      assert.equal(await page.locator("article:visible").count(), 1);
    }
    async function checkDownload(selector, filename, expected) {
      const download = page.waitForEvent("download");
      await button(selector);
      const file = await download;
      assert.equal(file.suggestedFilename(), filename);
      assert.deepEqual(fs.readFileSync(await file.path()), fs.readFileSync(expected));
    }

    assert.deepEqual(errors, []);
    assert.equal(await page.locator("article:visible").getAttribute("id"), "lifetime");
    async function checkOpening() {
      assert.equal(await page.inputValue('[name="launch"]:checked'), "5");
      assert.equal(await page.inputValue('[name="scenario"]:checked'), "all_pass");
      assert.equal(await page.inputValue('[name="qualification"]:checked'), "2");
      assert.equal(await content("#promotion .amount"), "171,646.05 FIL");
      assert.equal(await content("#promotion .state"), "2 funded periods");
      assert.match(await content("#comparison"), /171,646.05 FIL.*2-quarter.*0.00 FIL.*proposed 4 quarters/);
    }
    await checkOpening();
    const cases = await page.evaluate(() => {
      const snapshot = JSON.parse(globalThis.BACKED_STREAMS_JSON);
      const query = selector => document.querySelector(selector);
      const pick = (name, value) => query('input[name="' + name + '"][value="' + value + '"]').click();
      const outputs = [];
      for (const row of snapshot.tables.funded_lifetime) {
        pick("launch", row.launch_check);
        pick("scenario", row.scenario);
        for (const q of snapshot.tables.parameters.capacity.qualification_periods) {
          pick("qualification", q);
          outputs.push({
            comparison: Array.from(document.querySelectorAll("#comparison strong"), n => n.textContent),
            pool: query("#promotion .amount").textContent,
            status: query("#promotion .state").textContent,
            marker: query("#timeline .cut-label").textContent,
            bars: document.querySelectorAll("#timeline .period").length,
            first: query("#period-table tbody tr td:nth-child(2)").textContent,
          });
        }
      }
      return outputs;
    });
    const periods = capacity.qualification_periods;
    assert.equal(cases.length, t.funded_lifetime.length * periods.length);
    cases.forEach((result, i) => {
      const q = periods[i % periods.length];
      const row = t.funded_lifetime[Math.floor(i / periods.length)];
      assert.equal(result.pool, format(row["pool_after_promotion_" + q + "q_fil"]) + " FIL");
      assert.deepEqual(result.comparison, [2, 4].map(k => format(row["pool_after_promotion_" + k + "q_fil"]) + " FIL"));
      assert.equal(result.bars, capacity.periods);
      assert.equal(result.marker, q + "Q threshold");
      assert.equal(result.first, row.period_1_fil);
      if (!row["qualified_epoch_" + q + "q"]) assert.match(result.status, /Too few/);
      else if (!row["first_promoted_epoch_" + q + "q"]) assert.match(result.status, /No funded/);
      else assert.ok(result.status.startsWith(row["positive_promoted_periods_" + q + "q"] + " "));
    });
    await button("#reset");
    await checkOpening();
    const defaultPool = await content("#promotion .amount");
    await page.check('[name="scenario"][value="q6_miss"]');
    assert.notEqual(await content("#promotion .amount"), defaultPool);
    await page.locator(".period").first().focus();
    assert.match(await content("#first"), /Period 1/);
    await button("#theme");
    assert.equal(await page.locator("html").getAttribute("data-theme"), "dark");
    await page.emulateMedia({ media: "print" });
    const printColors = await page.evaluate(() => ({
      bg: getComputedStyle(document.body).backgroundColor,
      ink: getComputedStyle(document.body).color,
    }));
    assert.equal(printColors.bg, "rgb(244, 246, 249)");
    assert.equal(printColors.ink, "rgb(18, 32, 58)");
    await page.emulateMedia({ media: "screen" });

    await panel("headroom");
    await page.locator("#share").press("Home");
    assert.equal(await content("#share-value"), "0%");
    assert.match(await content("#flows"), /100\.0%/);
    assert.equal(await content("#flows .hero-value strong"), "0.00 FIL");
    await page.locator("#share").press("End");
    const ref = t.attacks.find(row => row.rule === "Backed streams");
    assert.equal(await content("#flows .hero-value strong"), format(ref.honest_under_attack_fil) + " FIL");

    await panel("economics");
    for (const apr of operator.apr) {
      await page.check('[name="apr"][value="' + apr + '"]');
      const row = t.operator_economics.find(r => +r.apr === apr);
      assert.equal(await content("#returns .meter:first-child strong"), format(+row.npv_fil * 100, 1) + "%");
    }
    for (const micro of operator.price_micro_usd) {
      await page.check('[name="price"][value="' + micro + '"]');
      for (const drop of [true, false]) {
        await page.locator("#drop").setChecked(drop);
        const row = t.operator_economics.find(r => r.case === "grant_setting" && +r.price_at_setting_usd === micro / 1e6);
        const initial = +row.grant_fil * micro / 1e6;
        const deferred = 1 - t.parameters.registry.upfront_bps / 10000;
        const usd = initial * (drop ? 1 - deferred * operator.drop_after_upfront : 1);
        assert.equal(await content("#stress .hero-value strong"), "$" + format(usd));
      }
    }

    await panel("pilot");
    for (const choice of await page.locator("#boundary button").all()) {
      await choice.click();
      const k = +(await choice.getAttribute("value"));
      const row = t.blind_test.find(r => r.outcome === "timely_upheld" && +r.count === k);
      assert.ok((await content("#interval")).includes(format(+row.low * 100) + "%"));
      assert.equal(await page.locator(".verdict.pass").count(), Number(row.clears_15pct_lower_bound === "True"));
      assert.ok((await content("#decision")).includes(pilot.live_allocation_pct + "% live allocation"));
    }
    await page.locator("#upheld").press("Home");
    assert.match(await content("#interval"), /0\.00% to/);
    await page.locator("#upheld").press("End");
    assert.match(await content("#interval"), /to 100\.00%/);

    await panel("verification");
    const ledger = await content("#ledger");
    assert.equal(await page.locator("#ledger .card").count(), 9);
    for (const value of ["124/124", "16/21", "467/467", "128,000", "37/37", "10/10 invariants",
      "32,768", "0 handler reverts", "16/16", "34/34", "0 open", "22,695 B", "20,617 B",
      format(data.verification.obligations, 0) + " obligations"]) {
      assert.ok(ledger.includes(value), "Missing verification value " + value);
    }
    assert.equal(await page.locator("#ledger .card").filter({hasText: "Halmos"}).locator("strong").innerText(), "10/10");
    for (const [index, record] of t.wire_conformance.records.entries()) {
      await page.selectOption("#record", String(index));
      const values = await page.locator("#wire tbody td:nth-child(4)").allTextContents();
      assert.deepEqual(values, record.fields.map(field => String(field.encoded)));
    }
    await checkDownload("#download", "data.json", path.join(__dirname, "data.json"));
    await button("#provenance summary");
    assert.equal(await page.locator("#sources li").count(), Object.keys(data.sources).length);
    await checkDownload('[data-table="funded_lifetime.csv"]', "funded_lifetime.csv",
      path.join(__dirname, "..", "sim", "results", "funded_lifetime.csv"));

    // Check widest 7-character bar labels (slow_adoption_2_misses) in the viewport sweep.
    await panel("lifetime");
    await page.check('[name="launch"][value="2"]');
    await page.check('[name="scenario"][value="slow_adoption_2_misses"]');
    await page.check('[name="qualification"][value="2"]');
    const layout = await page.evaluate(async () => {
      const ids = [...document.querySelectorAll("article")].map(article => article.id);
      document.querySelectorAll("details").forEach(d => { d.open = true; });
      return ids;
    });
    const widths = [320, 390, 710, 768, 920, 1090, 1366];
    for (const width of widths) {
      await page.setViewportSize({ width, height: 860 });
      for (const id of layout) {
        await page.evaluate(key => {
          document.querySelector('nav a[href="#' + key + '"]').click();
        }, id);
        await page.waitForSelector("#" + id + ":visible");
        const issues = await page.evaluate(() => {
          const d = document.documentElement;
          const problems = [];
          if (d.scrollWidth > innerWidth + 1) problems.push("document overflow");
          const nav = document.querySelector("nav");
          if (nav.scrollWidth > nav.clientWidth + 1) problems.push("nav overflow");
          if (/\b(?:NaN|undefined|Infinity)\b/.test(document.body.innerText)) problems.push("invalid value");
          const labels = [...document.querySelectorAll("article:not([hidden]) .bar-label")];
          for (let i = 1; i < labels.length; i++) {
            if (labels[i - 1].getBoundingClientRect().right > labels[i].getBoundingClientRect().left)
              problems.push("bar label collision");
          }
          return problems;
        });
        assert.deepEqual(issues, [], width + "px " + id + ": " + issues.join(", "));
      }
    }
    assert.deepEqual(errors, []);
    // Verify deep-linked non-lifetime panels draw the timeline SVG on beforeprint.
    const deep = await context.newPage();
    try {
      deep.on("pageerror", error => errors.push(error.message));
      await deep.goto(pathToFileURL(path.join(__dirname, "index.html")).href + "#headroom");
      await deep.waitForSelector("#headroom:visible");
      assert.equal(await deep.locator("#timeline svg").count(), 0);
      await deep.evaluate(() => window.dispatchEvent(new Event("beforeprint")));
      assert.equal(await deep.locator("#timeline svg").count(), 1);
    } finally {
      await deep.close();
    }
    assert.deepEqual(errors, []);
    for (const asset of local) assert.ok(requests.has(asset), asset);
    console.log("Headless Chromium passed", cases.length, "funding paths,", widths.length,
      "viewport widths, both themes, offline downloads and zero external requests.");
  } finally {
    await context.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
