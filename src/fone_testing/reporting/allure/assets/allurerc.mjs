// All metric keys include the workload profile; shared launch history must not
// compare CPU 60/120/1200-second runs as equivalent measurements.
import { readFileSync } from "node:fs";
const metricDefinitions = JSON.parse(readFileSync(new URL("./metric-definitions.json", import.meta.url), "utf8"));

export function createConfig(audit, { output, history }) {
  if (audit.schema !== 1 || !/^[A-Za-z0-9_-]+$/.test(audit.profile_id ?? "")) {
    throw new Error("Unsupported export audit or invalid workload profile");
  }
  if (typeof audit.report_name !== "string" || !audit.report_name.trim() || audit.report_name.length > 512) {
    throw new Error("Export audit needs a report name");
  }
  if (!Array.isArray(audit.metrics)) throw new Error("Export audit needs a metrics array");
  const profiles = audit.profile_ids ?? [audit.profile_id];
  if (!Array.isArray(profiles) || !profiles.length ||
      !profiles.every((profile) => typeof profile === "string" && /^[A-Za-z0-9_-]+$/.test(profile))) {
    throw new Error("Unsupported export workload profiles");
  }
  const metrics = {};
  for (const metric of audit.metrics) {
    const profile = profiles.find((value) => typeof metric.key === "string" && metric.key.startsWith(value + "."));
    const prefix = `${profile}.`;
    const definition = profile
      ? metricDefinitions[metric.key.slice(prefix.length)]
      : undefined;
    if (!definition || typeof metric.id !== "string" || !metric.id ||
        ![metric.value, metric.start, metric.stop].every(Number.isFinite)) {
      throw new Error("Invalid, unsupported, or unscoped performance metric");
    }
    const [title, unit, better, group] = definition;
    metrics[metric.key] = { title, unit, better, group };
  }
  return {
    name: audit.report_name,
    output,
    historyPath: history,
    appendHistory: true,
    open: false,
    plugins: {
      awesome: {
        options: {
          singleFile: true,
          reportLanguage: "en",
          theme: "auto",
          sections: ["charts", "timeline", "metrics"],
        },
      },
      agent: { enabled: false },
    },
    performance: {
      groups: {
        cpu: { title: "CPU" },
        memory: { title: "Memory" },
        ufs: { title: "UFS" },
        network: { title: "Ethernet" },
        diagnostics: { title: "Diagnostic counters" },
      },
      metrics,
    },
    // Measurements remain diagnostics; no performance threshold changes verdicts.
  };
}
