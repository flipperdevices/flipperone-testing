"""Measured metrics: the one Python table of keys, titles and units.

assets/allurerc.mjs holds the renderer's table, which also needs each metric's
direction and chart group; a framework test keeps the two in step.
"""

METRICS = {
    'cpu.bogo_ops_per_second': ('CPU stress throughput (bogo)', 'ops/s'),
    'cpu.peak_temperature_c': ('Peak CPU temperature', '°C'),
    'memory.duration_seconds': ('Memory check duration', 's'),
    'ufs.write_mib_s': ('UFS write throughput', 'MiB/s'),
    'ufs.read_mib_s': ('UFS verified read throughput', 'MiB/s'),
    'ethernet.forward_mbit_s': ('Ethernet forward throughput', 'Mbit/s'),
    'ethernet.reverse_mbit_s': ('Ethernet reverse throughput', 'Mbit/s'),
    'diagnostics.i2c_recoveries': ('I²C recoveries', 'count'),
    'diagnostics.battery_errors': ('Battery errors', 'count'),
    'diagnostics.rx_drops': ('RX drops', 'count'),
    'diagnostics.tcp_retransmits_forward': ('TCP retransmits, forward', 'count'),
    'diagnostics.tcp_retransmits_reverse': ('TCP retransmits, reverse', 'count'),
}
