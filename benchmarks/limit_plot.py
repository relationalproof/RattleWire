"""Render the archived completion sweep as a dependency-free SVG."""
import json
from pathlib import Path
from statistics import median

from benchmarks.saturation import LIMITS, groups

SERIES = (("HTTP", "limits", 0, "#3448a1"),
          ("WS 64 B", "limits", 64, "#00705e"),
          ("WS 1 KiB", "limits", 1024, "#a33978"),
          ("WS 4 KiB", "limits", 4096, "#ae4811"),
          ("WS 64 B · 128 peers", "limits128", 64, "#374151"))


def render(root):
    data = {stage: groups(json.loads((root / f"{stage}.json").read_text()))
            for stage in ("limits", "limits128")}
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 816 368" role="img">',
        '<title>Median verified replies per second by io_uring completion limit</title>',
        '<desc>At 32 peers all four curves flatten by 32 completions. The dashed 128-peer control also levels off.</desc>',
        '<rect width="816" height="368" fill="white" rx="8"/>',
        '<g font-family="sans-serif" font-size="14" fill="#273145">',
        '<text x="22" y="27" font-size="17" font-weight="bold">Verified replies/s · 32 peers unless marked</text>',
    ]
    for rate in range(160, 231, 10):
        y = 310 - (rate - 160) * 3
        lines.append(f'<path d="M68 {y}H770" stroke="#dce3ea"/>')
        lines.append(f'<text x="54" y="{y+5}" text-anchor="end">{rate}k</text>')
    for i, limit in enumerate(LIMITS):
        lines.append(f'<text x="{68+100*i}" y="332" text-anchor="middle">{limit}</text>')
    lines.append('<text x="418" y="355" text-anchor="middle">Completions per iteration (maximum)</text>')
    for index, (label, stage, size, color) in enumerate(SERIES):
        x = 23 + index * 145
        dash = ' stroke-dasharray="6 4"' if stage == "limits128" else ""
        lines.append(f'<path d="M{x} 59h25" stroke="{color}" stroke-width="3"{dash}/>')
        lines.append(f'<text x="{x+32}" y="64">{label}</text>')
        points = []
        for i, limit in enumerate(LIMITS):
            rows = data[stage][size, f"ring{limit}", 4]
            rate = median(r["rps"] for r in rows) / 1000
            points.append((68 + 100 * i, 310 - (rate - 160) * 3))
        coords = " ".join(f"{x},{y:.2f}" for x, y in points)
        lines.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="2"{dash}/>')
        lines.extend(f'<circle cx="{x}" cy="{y:.2f}" r="3" fill="{color}"/>' for x, y in points)
    return "\n".join([*lines, "</g></svg>", ""])


if __name__ == "__main__":
    print(render(Path("results/saturation")), end="")
