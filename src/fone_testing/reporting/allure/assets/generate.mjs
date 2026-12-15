#!/usr/bin/env node
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, readdir, rename, rm, rmdir, writeFile } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { createConfig } from "./allurerc.mjs";

const maxHtmlBytes = 16 * 1024 * 1024;
const oversizedExit = 3;
const hash = (value) => createHash("sha256").update(value).digest("hex");

async function optionalFile(path) {
  try { return await readFile(path); }
  catch (error) { if (error.code === "ENOENT") return Buffer.alloc(0); throw error; }
}

function standaloneHtml(html, evidence, crashes) {
  // Awesome 3.20.1 hardcodes these two analytics scripts even in single-file
  // mode. Remove the pinned template block; do not modify the installed package.
  const analytics = /\s*<script async src="https:\/\/www\.googletagmanager\.com\/gtag\/js\?id=G-LNDJ3J7WT0"><\/script>\s*<script>\s*window\.dataLayer[\s\S]*?<\/script>/g;
  const blocks = html.match(analytics) ?? [];
  if (blocks.length !== 1) throw new Error("Unexpected Allure analytics template");
  html = html.replace(analytics, "");
  const optionsMatch = html.match(/window\.allureReportOptions = ([^\n]+)\s*<\/script>/);
  if (!optionsMatch || JSON.parse(optionsMatch[1]).reportLanguage !== "en") {
    throw new Error("Missing English Allure report options");
  }
  // Keep Allure's actual generation time in the footer. Source execution times
  // belong to the test records and the persistent history entry below.
  for (const match of html.matchAll(/<(script|link)\b[^>]*\b(?:src|href)\s*=\s*["']([^"']+)["'][^>]*>/gi)) {
    if (!match[2].startsWith("data:")) throw new Error("Report has an external asset dependency");
  }
  if (evidence) {
    if (evidence.delivery !== "external" || evidence.global_attachments !== 0 ||
        evidence.archive !== "evidence/run-evidence.zip" || evidence.manifest !== "evidence/evidence-index.json" ||
        !Number.isSafeInteger(evidence.zip_bytes) || evidence.zip_bytes <= 0) {
      throw new Error("Invalid external evidence inventory");
    }
    const size = (evidence.zip_bytes / 1048576).toFixed(1);
    const links = `<style>.fone-evidence{display:flex;flex-wrap:wrap;gap:16px;padding:8px 16px;border-bottom:1px solid #dce4e5;background:#f8fafc;color:#334155;font:13px system-ui}.fone-evidence a{color:#2563eb}</style>` +
      `<nav class="fone-evidence" aria-label="Run evidence"><a href="evidence/run-evidence.zip" download>Full diagnostics (ZIP, ${size} MiB)</a><a href="evidence/evidence-index.json" download>Evidence file index</a></nav>`;
    if (!html.includes("<body>")) throw new Error("Unexpected Allure body template");
    html = html.replace("<body>", "<body>" + links);
    if (crashes?.length) {
      const escape = (text) => String(text).replace(/[&<>"']/g, (char) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
      })[char]);
      const cards = crashes.map(({ version, stack }) => `<section class="fone-crash">` +
        `<h2>MCU crash</h2><p>MCU version: <strong>${escape(version)}</strong></p>` +
        `<pre>${escape(stack)}</pre><a href="evidence/run-evidence.zip" download>Artifacts and full diagnostics</a></section>`).join("");
      const panel = `<style>.fone-crash{margin:12px 16px;padding:12px 16px;border:1px solid #dce4e5;border-radius:6px;` +
        `background:#f8fafc;color:#334155;font:13px system-ui}.fone-crash h2{margin:0;font-size:16px}` +
        `.fone-crash pre{max-height:24em;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.5;` +
        `font-family:ui-monospace,Consolas,monospace}` +
        `.fone-crash a{color:#2563eb}</style>` + cards;
      html = html.replace(links, links + panel);
    }
  }
  if (Buffer.byteLength(html) > maxHtmlBytes) {
    // The caller retries with fewer earlier launches: history is the only growing part.
    throw Object.assign(new Error("Standalone report exceeds 16 MiB"), { exitCode: oversizedExit });
  }
  return html;
}

async function main() {
  const { values } = parseArgs({ options: {
    results: { type: "string" }, output: { type: "string" }, history: { type: "string" },
    "report-url": { type: "string" }, help: { type: "boolean" },
    diagnostics: { type: "string" },
  } });
  if (values.help) {
    console.log("node src/fone_testing/reporting/allure/assets/generate.mjs --results DIR --output DIR --history FILE [--report-url HTTPS_URL]");
    return;
  }
  if (!values.results || !values.output || !values.history) throw new Error("--results, --output and --history are required");
  const results = resolve(values.results);
  const output = resolve(values.output);
  const history = resolve(values.history);
  if (output === results || history === output || history.startsWith(output + "/")) {
    throw new Error("Input, output and history paths must be separate");
  }
  let reportUrl;
  if (values["report-url"]) {
    const url = new URL(values["report-url"]);
    if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash) {
      throw new Error("Report URL must be HTTPS without credentials, query or fragment");
    }
    reportUrl = url.toString();
  }
  const audit = JSON.parse(await readFile(join(results, "export-audit.json"), "utf8"));
  const sourceTime = audit.run?.finished_at ?? audit.run?.started_at;
  const sourceTimestamp = typeof sourceTime === "number" ? sourceTime : Date.parse(sourceTime);
  if (!Number.isFinite(sourceTimestamp)) throw new Error("Native report audit needs the source run timestamp");
  try {
    if ((await readdir(output)).length) throw new Error("Output directory must be absent or empty");
  } catch (error) { if (error.code !== "ENOENT") throw error; }
  await mkdir(dirname(output), { recursive: true });
  await mkdir(dirname(history), { recursive: true });
  const temporary = await mkdtemp(join(dirname(output), ".allure-report-"));
  const reportOutput = join(temporary, "report");
  const temporaryHistory = join(temporary, "history.jsonl");
  const originalHistory = await optionalFile(history);
  await writeFile(temporaryHistory, originalHistory);
  try {
    const config = createConfig(audit, { output: reportOutput, history: temporaryHistory });
    const diagnostics = audit.diagnostic_attachments ?? [];
    if (!Array.isArray(diagnostics) || !diagnostics.every((item) => /^[a-z0-9-]+\.(json|svg)$/.test(item.name))) {
      throw new Error("Invalid run diagnostics inventory");
    }
    if (values.diagnostics) {
      // Allure treats these as glob patterns, including on Windows.
      config.globalAttachments = diagnostics.map((item) => join(resolve(values.diagnostics), item.name).replaceAll("\\", "/"));
    }
    // Validated evidence supplies CI metadata. Do not let the rendering job's
    // identity, credentials or Allure environment settings reach the renderer.
    const keepEnvironment = new Set(["PATH", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL", "SYSTEMROOT"]);
    for (const key of Object.keys(process.env)) if (!keepEnvironment.has(key)) delete process.env[key];
    const { AllureReport, resolveConfig } = await import("@allurereport/core");
    const report = new AllureReport(await resolveConfig(config));
    report.reportUrl = reportUrl;
    await report.start();
    await report.readDirectory(results);
    const loadedMetrics = await report.store.allMetrics();
    const globalAttachments = await report.store.allGlobalAttachments();
    if (globalAttachments.length !== diagnostics.length) {
      throw new Error("Loaded global attachments differ from run diagnostics inventory");
    }
    const tests = await report.store.allTestResults({ includeRetries: true });
    if (!tests.length) throw new Error("No test results were loaded");
    if (audit.expected_results !== undefined && tests.length !== audit.expected_results) {
      throw new Error("Loaded test results differ from native result count");
    }
    const visible = await report.store.allTestResults();
    const failed = (test) => ["failed", "broken"].includes(test.status);
    if ((tests.some(failed) || !["success", "passed"].includes(audit.source_status)) && !visible.some(failed)) {
      throw new Error("Loaded test outcomes hide the source failure");
    }
    const metricIdentity = (metric) => JSON.stringify([metric.id, metric.key, metric.value, metric.start, metric.stop]);
    if (JSON.stringify(loadedMetrics.map(metricIdentity).sort()) !== JSON.stringify(audit.metrics.map(metricIdentity).sort())) {
      throw new Error("Loaded performance metrics differ from export audit");
    }
    await report.done();
    const htmlPath = join(reportOutput, "index.html");
    const html = standaloneHtml(await readFile(htmlPath, "utf8"), audit.evidence, audit.mcu_crashes);
    await writeFile(htmlPath, html);
    const historyRows = (await readFile(temporaryHistory, "utf8")).split("\n").filter(Boolean).map(JSON.parse);
    const added = historyRows.filter((row) => row.uuid === report.reportUuid);
    if (added.length !== 1) throw new Error("Allure did not append exactly one history entry");
    added[0].timestamp = sourceTimestamp;
    if (reportUrl && added[0].url !== reportUrl) throw new Error("History report URL differs from requested URL");
    await writeFile(temporaryHistory, historyRows.map((row) => JSON.stringify(row)).join("\n") + "\n");
    const manifest = {
      schema: 1, generator: "allure", version: "3.20.1", node_version: process.version,
      generated_at: new Date().toISOString(), source_run: audit.run, profile_id: audit.profile_id,
      report_name: audit.report_name, report_url: reportUrl ?? null,
      html: "index.html", html_bytes: Buffer.byteLength(html), html_sha256: hash(html),
      tests: tests.length, metrics: loadedMetrics.length, history_entries: historyRows.length,
      global_attachments: globalAttachments.length,
      standalone: true, analytics_removed: true, quality_gates_enabled: false,
      evidence: audit.evidence ?? null,
    };
    await writeFile(join(reportOutput, "generation-audit.json"), JSON.stringify(manifest, null, 2) + "\n");
    if (hash(await optionalFile(history)) !== hash(originalHistory)) throw new Error("History changed during generation; rerun sequentially");
    try { await rmdir(output); } catch (error) { if (error.code !== "ENOENT") throw error; }
    await rename(reportOutput, output);
    // Keep replacement on the destination filesystem for atomic history updates.
    const historyReplacement = `${history}.${report.reportUuid}.partial`;
    try {
      await writeFile(historyReplacement, await readFile(temporaryHistory), { flag: "wx" });
      await rename(historyReplacement, history);
    } finally { await rm(historyReplacement, { force: true }); }
    console.log(JSON.stringify(manifest));
  } finally { await rm(temporary, { recursive: true, force: true }); }
}

main().catch((error) => {
  // Never print untrusted JSON bodies or a renderer stack containing input data.
  console.error(`Allure generation failed: ${error.code ?? error.name ?? "Error"}`);
  if (error.message && /^(--|Input,|Report URL|Output directory|Export audit|Unsupported export|Invalid,|Invalid run diagnostics|No test|Loaded test|Loaded performance|Loaded global attachments|Allure did not|History |Unexpected Allure|Missing English|Report has|Standalone report)/.test(error.message)) {
    console.error(error.message);
  }
  process.exitCode = error.exitCode ?? 1;
});
