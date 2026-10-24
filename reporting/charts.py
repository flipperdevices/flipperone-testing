"""Temperature SVG attachments for native Allure reports."""
import math


def temperature_svg(rows):
    rows = [r for r in rows if r['kind'] == 'temperature' and r['unit'] == 'mC']
    if not rows:
        return ''
    names = sorted({r['sensor'] for r in rows})
    selected = [next((n for n in names if key in n), None) for key in ('bigcore', 'littlecore', 'package')]
    selected = list(dict.fromkeys(n for n in selected if n)) or names[:3]
    plotted = [r for r in rows if r['sensor'] in selected]
    start, end = min(r['time'] for r in plotted), max(r['time'] for r in plotted)
    low = math.floor(min(r['value'] for r in plotted) / 10_000) * 10
    high = math.ceil(max(r['value'] for r in plotted) / 10_000) * 10
    if high <= low:
        high = low + 10
    colors = ('#e36b45', '#a74478', '#237f9d')
    x = lambda stamp: 58 + (stamp - start) / max(1, end - start) * 854
    y = lambda value: 225 - (value / 1000 - low) / (high - low) * 185
    parts = ['<svg class="chart" viewBox="0 0 960 270" role="img" aria-label="Temperature over time">',
             '<title>Sensor temperature over time, °C. Gaps longer than 30 s are not connected.</title>']
    for index in range(5):
        temp = low + (high - low) * index / 4
        yy = y(temp * 1000)
        parts.append(f'<path d="M58 {yy:.1f}H912" class="grid"/><text x="44" y="{yy + 4:.1f}" text-anchor="end">{temp:g}°</text>')
        seconds = (end - start) * index / 4
        parts.append(f'<text x="{58 + 854 * index / 4:.1f}" y="252" text-anchor="middle">{seconds / 60:.1f} min</text>')
    for name, color in zip(selected, colors):
        values = sorted((r for r in plotted if r['sensor'] == name), key=lambda r: r['time'])
        # A long report remains bounded without dropping local temperature peaks.
        if len(values) > 3000:
            size = math.ceil(len(values) / 1500)
            buckets = [values[i:i + size] for i in range(0, len(values), size)]
            values = sorted([v for b in buckets for v in (min(b, key=lambda r: r['value']), max(b, key=lambda r: r['value']))], key=lambda r: r['time'])
        segments, current = [], []
        for row in values:
            if current and row['time'] - current[-1]['time'] > 30:
                segments.append(current)
                current = []
            current.append(row)
        segments.append(current)
        for segment in segments:
            points = ' '.join(f'{x(r["time"]):.1f},{y(r["value"]):.1f}' for r in segment)
            parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="2.2" points="{points}"/>')
    return ''.join(parts) + '</svg>'
