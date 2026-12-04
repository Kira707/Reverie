"""Pure scoring rules and DOM probes for the desktop UI benchmark."""

from collections import Counter
from dataclasses import dataclass, field
from math import hypot
from statistics import median


WEIGHTS = dict(zip(
    (f"UI-{n:02}" for n in range(1, 19)),
    (4, 9, 5, 6, 6, 4, 6, 6, 5, 7, 6, 5, 5, 5, 5, 5, 5, 6),
    strict=True,
))
VIEWPORTS = {"A": (1440, 900), "B": (1280, 800), "C": (1024, 768)}
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]


@dataclass
class Case:
    case_id: str
    checks: dict = field(default_factory=dict)
    measurements: dict = field(default_factory=dict)
    screenshots: list = field(default_factory=list)
    gaps: list = field(default_factory=list)

    def check(self, name, passed):
        if passed is not None:
            passed = bool(passed)
        if name not in self.checks or self.checks[name] is True or passed is False:
            self.checks[name] = passed

    def result(self):
        failures = [name for name, state in self.checks.items() if state is False]
        complete = bool(self.checks) and not self.gaps and None not in self.checks.values()
        status = "fail" if failures else "pass" if complete else "untested"
        weight = WEIGHTS[self.case_id]
        return {
            "id": self.case_id, "weight": weight, "status": status,
            "score": weight if status == "pass" else 0, "checks": self.checks,
            "failures": failures, "gaps": self.gaps, "measurements": self.measurements,
            "screenshots": self.screenshots,
        }


def aggregate(results):
    rows = {row["id"]: row for row in results}
    counts = Counter(row["status"] for row in rows.values())
    return {
        "total_weight": sum(WEIGHTS.values()), "score": sum(row["score"] for row in rows.values()),
        "verified_weight": sum(WEIGHTS[cid] for cid, row in rows.items() if row["status"] != "untested"),
        "counts": {"pass": counts["pass"], "fail": counts["fail"], "untested": len(WEIGHTS) - counts["pass"] - counts["fail"]},
    }


def layout_passes(control):
    return (control is not None and control["center_hit"] and control["painted"]
            and control["width"] > 0 and control["height"] > 0
            and control["clip_x"] <= 1 and control["clip_y"] <= 1)


def table_passes(sample):
    return len(sample) == 16 and all(1 <= count <= 2 for count in sample)


def focus_passes(walk):
    return bool(walk) and all(step["inside"] for step in walk)


def overlaps_spacing(target, other):
    x, y = target["cx"], target["cy"]
    if other["effective_24"] or min(other["width"], other["height"]) >= 24:
        dx = max(other["x"] - x, 0, x - other["x"] - other["width"])
        dy = max(other["y"] - y, 0, y - other["y"] - other["height"])
        return hypot(dx, dy) < 12
    return hypot(x - other["cx"], y - other["cy"]) < 24


def hot_target(target, neighbors):
    size = target["effective_24"] or min(target["width"], target["height"]) >= 24
    spacing = not any(overlaps_spacing(target, other) for other in neighbors)
    return {
        "size": size, "spacing_exception": not size and spacing,
        "pass": bool(target["name"] and target["center_hit"] and (size or spacing)),
    }


def axe_summary(result):
    return {
        bucket: {rule["id"]: len(rule["nodes"]) for rule in result[bucket]}
        for bucket in ("violations", "incomplete")
    }


def reconcile_network(entries):
    """Match each browser resource error at most once with its observed response."""
    expected, unexpected, console, warnings, blocked, cancelled, reloaded = [], [], [], [], [], [], []
    for item in entries:
        kind = item["kind"]
        if kind == "console_error":
            console.append(item)
        elif kind == "warning":
            warnings.append(item)
        elif kind == "blocked_external":
            blocked.append(item)
        elif kind == "request_failed" and item.get("reason") in {"cancelled", "aborted", "ERR_ABORTED", "Frame load interrupted"}:
            if item.get("teardown"):
                cancelled.append(item)
            elif item.get("reload"):
                reloaded.append(item)
            else:
                unexpected.append(item)
        elif kind in {"http", "request_failed", "page_error"}:
            status, path = item.get("status"), item.get("path")
            if kind == "http" and (
                (status == 401 and path == "/api/auth/me" and item.get("method") == "GET" and item.get("anonymous"))
                or (status == 503 and path == "/api/projects" and item.get("method") == "POST" and item.get("injected"))
            ):
                expected.append(item)
            else:
                unexpected.append(item)
    matched = []
    available = [row for row in expected + unexpected + cancelled + reloaded
                 if row["kind"] in {"http", "request_failed"}]
    for item in console:
        match = next((row for row in available if item.get("resource_error") and (
            (item.get("path") and item["path"] == row.get("path")
             and (item.get("status") is None or item["status"] == row.get("status")))
            or (not item.get("path") and item.get("status") is not None and item["status"] == row.get("status"))
        ) and abs(item["ms"] - row["ms"]) <= 750), None)
        if match is None:
            unexpected.append(item)
        else:
            available.remove(match)
            matched.append({"console": item, "request": match})
    return {"expected": expected, "unexpected": unexpected, "matched_console": matched,
            "warnings": warnings, "blocked_external": blocked, "teardown_cancelled": cancelled,
            "reload_cancelled": reloaded}


def timing(samples):
    return {"samples_ms": samples, "median_ms": round(median(samples), 2) if samples else None,
            "max_ms": max(samples, default=None)}


CONTROL = """(el, paneSelector) => {
  const r = el.getBoundingClientRect();
  const pane = document.querySelector(paneSelector)?.getBoundingClientRect();
  const clipped = {left: 0, right: innerWidth, top: 0, bottom: innerHeight};
  function intersect(box, x = true, y = true) {
    if (x) { clipped.left = Math.max(clipped.left, box.left); clipped.right = Math.min(clipped.right, box.right); }
    if (y) { clipped.top = Math.max(clipped.top, box.top); clipped.bottom = Math.min(clipped.bottom, box.bottom); }
  }
  if (pane) intersect(pane);
  let painted = true;
  for (let node = el; node; node = node.parentElement) {
    const style = getComputedStyle(node);
    if (style.visibility !== 'visible' || Number(style.opacity) === 0) painted = false;
    if (node !== el && node !== document.body && node !== document.documentElement) {
      const box = node.getBoundingClientRect();
      const inner = {left: box.left + node.clientLeft, top: box.top + node.clientTop};
      inner.right = inner.left + node.clientWidth; inner.bottom = inner.top + node.clientHeight;
      intersect(inner, /auto|scroll|hidden|clip/.test(style.overflowX),
                       /auto|scroll|hidden|clip/.test(style.overflowY));
    }
  }
  const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  const round = n => Math.round(n * 100) / 100;
  return {x: round(r.x), y: round(r.y), width: round(r.width), height: round(r.height),
    pane_width: pane ? round(pane.width) : null, painted, center_hit: !!hit && el.contains(hit),
    hit: hit ? {tag: hit.tagName, test_id: hit.closest('[data-testid]')?.dataset.testid ?? null,
                label: hit.getAttribute('aria-label')} : null,
    clip_x: round(r.width - Math.max(0, Math.min(r.right, clipped.right) - Math.max(r.left, clipped.left))),
    clip_y: round(r.height - Math.max(0, Math.min(r.bottom, clipped.bottom) - Math.max(r.top, clipped.top)))};
}"""

OVERFLOW = """() => {
  const {scrollWidth, clientWidth} = document.scrollingElement;
  return {scroll_width: scrollWidth, client_width: clientWidth, overflow_px: scrollWidth - clientWidth};
}"""

TABLE = """table => {
  function lines(cell) {
    const range = document.createRange();
    range.selectNodeContents(cell);
    return new Set([...range.getClientRects()].filter(r => r.width && r.height).map(r => Math.round(r.top))).size;
  }
  const cells = [...table.querySelectorAll('tbody tr:first-child td')];
  return {headings: [...table.querySelectorAll('th')].map(el => el.textContent),
    cell_lines: cells.map(lines), values: cells.map(el => el.textContent)};
}"""

HOT_TARGETS = """(selectors) => {
  const candidates = [...document.querySelectorAll('button, a[href], [role=button], [role=switch], input, select, textarea, [tabindex="0"]')];
  const rows = [];
  for (const el of candidates) {
    const r = el.getBoundingClientRect(), cx = r.x + r.width/2, cy = r.y + r.height/2;
    if (!r.width || !r.height || cx < 0 || cy < 0 || cx >= innerWidth || cy >= innerHeight) continue;
    if (getComputedStyle(el).visibility !== 'visible' || el.matches(':disabled')) continue;
    const hits = (dx, dy) => {
      const hit = document.elementFromPoint(cx+dx, cy+dy);
      return !!hit && el.contains(hit);
    };
    const area = n => [-n, 0, n].every(dx => [-n, 0, n].every(dy => hits(dx,dy)));
    const target = selectors.some(selector => el.matches(selector));
    if (!target && !hits(0,0)) continue;
    rows.push({target, name: el.getAttribute('aria-label') || el.innerText?.trim() || el.title,
      test_id: el.dataset.testid ?? null, x:r.x,y:r.y,cx,cy,width:r.width,height:r.height,
      center_hit: hits(0,0), effective_24: area(11.9), effective_44: area(21)});
  }
  return rows;
}"""
