// All metric keys include the workload profile; shared launch history must not
// compare CPU 60/120/1200-second runs as equivalent measurements.
const metricDefinitions = {
  "cpu.bogo_ops_per_second": ["CPU stress throughput (bogo)", "ops/s", "higher", "cpu"],
  "cpu.peak_temperature_c": ["Peak CPU temperature", "°C", "lower", "cpu"],
  "memory.duration_seconds": ["Memory check duration", "s", "lower", "memory"],
  "ufs.write_mib_s": ["UFS write throughput", "MiB/s", "higher", "ufs"],
  "ufs.read_mib_s": ["UFS verified read throughput", "MiB/s", "higher", "ufs"],
  "ethernet.forward_mbit_s": ["Ethernet forward throughput", "Mbit/s", "higher", "network"],
  "ethernet.reverse_mbit_s": ["Ethernet reverse throughput", "Mbit/s", "higher", "network"],
  "diagnostics.i2c_recoveries": ["I²C recoveries", "count", "lower", "diagnostics"],
  "diagnostics.battery_errors": ["Battery errors", "count", "lower", "diagnostics"],
  "diagnostics.rx_drops": ["RX drops", "count", "lower", "diagnostics"],
  "diagnostics.tcp_retransmits_forward": ["TCP retransmits, forward", "count", "lower", "diagnostics"],
  "diagnostics.tcp_retransmits_reverse": ["TCP retransmits, reverse", "count", "lower", "diagnostics"],
};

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
