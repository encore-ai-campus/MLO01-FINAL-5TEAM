"use strict";

// New anonymous browser context per visit. No artificial waiting after the third view.
function classify(marks, ack) {
  const { entry, reflection, response, visible } = marks;
  if (!entry?.visit_id) return "missing_entry";
  if (Object.values(marks).some(m => m && m.visit_id !== entry.visit_id)) return "mixed_visit";
  if (marks.error) return "request_error";
  if (visible?.kind === "previous") return "previous_only";
  if (!reflection) return "not_confirmed";
  if (reflection.status !== "applied") return reflection.status || "unavailable";
  const pos = reflection.position;
  if (!ack?.event_id || !Number.isInteger(ack.partition) || !Number.isInteger(ack.offset) ||
      !pos || reflection.event_id !== ack.event_id ||
      pos.run_id !== ack.replay_run_id || pos.partition !== ack.partition || pos.offset !== ack.offset)
    return "different_action";
  if (!response || response.fallback) return "no_personal_response";
  if (!visible || visible.kind !== "updated") return "not_visible";
  if (!response.request_id || response.request_id !== visible.request_id) return "different_response";
  if (!(entry.ms <= reflection.ms && reflection.ms <= response.ms && response.ms <= visible.ms))
    return "invalid_order";
  return "visible";
}

function summarize(rows) {
  // Right-censored failures sort after all measured durations, never dropped.
  const times = rows.map(r => r.outcome === "visible" ? r.marks.visible.ms : Infinity).sort((a,b) => a-b);
  const p95 = times[Math.ceil(times.length * .95) - 1];
  return { visits: rows.length, failures: times.filter(t => !Number.isFinite(t)).length,
    over_target: times.filter(t => t > 2500).length,
    p95_ms: Number.isFinite(p95) ? p95 : null, target_ms: 2500,
    pass: times.length > 0 && p95 <= 2500 };
}

async function visit(browser, origin, ids) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  let stage = "product";
  try {
    const page = await ctx.newPage();
    if (process.env.HOME_PROBE_LOCAL_JS === "1") {
      // Replace only this browser's measurement script, never a server file.
      await page.route(url => url.origin === origin && url.pathname === "/static/screen_recommendations.js",
        route => route.fulfill({path: require("node:path").join(__dirname, "../static/screen_recommendations.js"),
          contentType: "application/javascript"}));
    }
    page.setDefaultTimeout(16000);
    let ack;
    for (const id of ids) {
      const [reply] = await Promise.all([
        page.waitForResponse(r => new URL(r.url()).pathname === "/api/behavior/view/" &&
          r.request().method() === "POST" && String(r.request().postDataJSON().product_id) === id),
        page.goto(origin + "/store/products/" + id + "/", { waitUntil: "domcontentloaded" }),
      ]);
      if (!reply.ok()) return { outcome: "view_http_" + reply.status() };
      ack = await reply.json();
      if (ack.event_id !== reply.request().postDataJSON().event_id) return {outcome: "wrong_ack"};
    }
    stage = "home";
    const home = await page.goto(origin + "/store/home/", { waitUntil: "domcontentloaded" });
    if (!home.ok()) return {outcome: "home_http_" + home.status()};
    await page.waitForFunction(() => performance.getEntriesByType("measure").some(m =>
      m.name === "rec.home.visible" || m.name === "rec.home.error" ||
      (m.name === "rec.home.response" && m.detail.fallback) ||
      (m.name === "rec.home.reflection" && m.detail.status !== "applied")
    )).catch(e => { if (e.name !== "TimeoutError") throw e; });
    const data = await page.evaluate(() => ({
      time_origin_ms: performance.timeOrigin,
      marks: Object.fromEntries(performance.getEntriesByType("measure")
        .filter(m => m.name.startsWith("rec.home."))
        .map(m => [m.name.slice(9), { ...m.detail, ms: m.duration }])),
    }));
    return { ...data, third: { event_id: ack.event_id, partition: ack.partition, offset: ack.offset,
      replay_run_id: ack.replay_run_id }, outcome: classify(data.marks, ack) };
  } catch (e) {
    return { outcome: stage + "_" + e.name };
  } finally {
    await ctx.close();
  }
}

async function run() {
  const [base, count, products, output] = process.argv.slice(2);
  const ids = products?.split(",") || [];
  if (!base || !output || !/^[1-9]\d*$/.test(count) || ids.length !== 3 || new Set(ids).size !== 3 ||
      !ids.every(id => /^[1-9]\d*$/.test(id))) throw Error("Expected origin count id1,id2,id3 output.json");
  const fs = require("node:fs");
  const browser = await require("playwright").chromium.launch({channel: "chrome"});
  const rows = [];
  try {
    for (let i = 0; i < Number(count); i++) {
      rows.push(await visit(browser, new URL(base).origin, ids));
      const complete = rows.length === Number(count);
      const report = { ids, requested: Number(count), complete,
        local_js: process.env.HOME_PROBE_LOCAL_JS === "1", ...summarize(rows), rows };
      if (!complete) report.pass = false;
      fs.writeFileSync(output, JSON.stringify(report, null, 2));
    }
    console.log(summarize(rows));
    if (!summarize(rows).pass) process.exitCode = 1;
  } finally {
    await browser.close();
  }
}

module.exports = {classify, summarize, visit};
if (require.main === module) run().catch(e => { console.error(e.message); process.exitCode = 1; });
