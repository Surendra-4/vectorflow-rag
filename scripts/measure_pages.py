"""Measure pages of the live site with Lighthouse, as a middling phone on a slow connection would load them.

    npm install --global lighthouse@13.9.1        and Chrome, or CHROME_PATH
    python scripts/measure_pages.py               the home page, one chapter of the course, the Privacy page
    python scripts/measure_pages.py --site http://localhost:3000

Each page is loaded three times, and the middle number counts. It ends with 1 if one is past its limit. How long scripts block
a page depends on the processor, whose speed Lighthouse measures beside it (`Machine`). So that time is told as it would be on a
machine of 1000. That evens it out in part only: on 26 December 2026, on a busy machine that came to between 268 and 515, the home
page, the Privacy page, two chapters and a finding took between 1.4 and 3.7 seconds of it. The score for performance is made of the
time as it was, and came to between 61 and 70 there. So both have wide limits, to be drawn closer by the numbers of the first runs
on GitHub. The other numbers hardly depend on the machine.
`.github/workflows/performance.yml` runs this every week.
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional

SITE = "https://ragobservatory.com"
PAGES = ("/", "/learn/what-is-rag", "/privacy")
RUNS = 3


class Measure(NamedTuple):
    name: str
    where: str  # in the report of Lighthouse: a category or an audit
    limit: float
    at_least: bool = False  # else at most
    form: str = "{:.0f}"


MEASURES = (
    Measure("Performance", "performance", 50, True),
    Measure("Accessibility", "accessibility", 95, True),
    Measure("Best practices", "best-practices", 95, True),
    Measure("Search engines", "seo", 95, True),
    Measure("Largest paint, ms", "largest-contentful-paint", 4000),
    Measure("Shift", "cumulative-layout-shift", 0.05, form="{:.3f}"),
    Measure("Blocked, ms", "total-blocking-time", 6000),
)


def numbers(report: Dict[str, Any]) -> Dict[str, float]:
    """What one report says of each measure. One that Lighthouse could not take is an error there, and here."""
    if report.get("runtimeError"):
        raise SystemExit(f"Lighthouse could not load {report.get('requestedUrl')}: {report['runtimeError'].get('message')}")
    found = {}
    for one in MEASURES:
        category = report["categories"].get(one.where)
        found[one.name] = category["score"] * 100 if category else report["audits"][one.where]["numericValue"]
    machine = report["environment"]["benchmarkIndex"]
    return {**found, "Blocked, ms": found["Blocked, ms"] * machine / 1000, "Machine": machine}


def middle(several: List[Dict[str, float]]) -> Dict[str, float]:
    return {name: statistics.median(one[name] for one in several) for name in several[0]}


def past(one: Measure, number: float) -> bool:
    return number < one.limit if one.at_least else number > one.limit


def measure(url: str) -> Dict[str, float]:
    several = []
    with tempfile.TemporaryDirectory() as folder:
        for n in range(RUNS):
            file = Path(folder, f"{n}.json")
            subprocess.run([
                "lighthouse", url, "--quiet", "--output=json", f"--output-path={file}", "--no-enable-error-reporting",
                "--only-categories=performance,accessibility,best-practices,seo", "--chrome-flags=--headless=new --no-sandbox",
            ], check=True, timeout=300)
            several.append(numbers(json.loads(file.read_text(encoding="utf-8"))))
    return middle(several)


def as_markdown(measured: Dict[str, Dict[str, float]]) -> str:
    head = "".join(f" {page} |" for page in measured)
    rows = [f"| {one.name} |" + "".join(f" {'**' if past(one, page[one.name]) else ''}{one.form.format(page[one.name])}{'**' if past(one, page[one.name]) else ''} |" for page in measured.values())
            + f" {'at least' if one.at_least else 'at most'} {one.limit:g} |" for one in MEASURES]
    rows.append("| Machine |" + "".join(f" {page['Machine']:.0f} |" for page in measured.values()) + " |")
    return f"| |{head} Limit |\n|---|{'---|' * len(measured)}---|\n" + "\n".join(rows) + "\n"


def main(args: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("pages", nargs="*", default=PAGES, help="(default: %(default)s)")
    parser.add_argument("--site", default=SITE, help="(default: %(default)s)")
    asked = parser.parse_args(args)
    measured = {page: measure(asked.site.rstrip("/") + page) for page in asked.pages}
    text = as_markdown(measured)
    print(text)
    file = os.environ.get("GITHUB_STEP_SUMMARY")
    if file:
        with open(file, "a", encoding="utf-8") as page:
            page.write(text)
    wrong = [f"{page}: {one.name} {one.form.format(got[one.name])}" for page, got in measured.items() for one in MEASURES if past(one, got[one.name])]
    if wrong:
        print("Past the limit: " + "; ".join(wrong))
    return int(bool(wrong))


if __name__ == "__main__":
    sys.exit(main())
