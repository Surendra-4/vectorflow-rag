"""Look for known vulnerabilities in what the project is built from. It takes pip-audit and npm, and needs the network.

    pip install pip-audit
    python scripts/audit.py

Of the Python packages it looks at the versions that an install would take today, without installing them: the files give ranges.
For each finding it says where it is, how severe, in which version it is fixed, and whether somebody has looked at it.

It ends with 1 if something that **the live site is made of** (`requirements.txt`, and the packages of `frontend/` that are not only
for building and testing it) has a vulnerability that is high or critical, or that nobody has rated yet. All else is only told.
`.github/workflows/audit.yml` runs it every week, and for a pull request that changes what is installed.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, NamedTuple, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
#: What the live site installs, and what only a server of one's own, a test or an exported pipeline does.
SHIPPED, OTHERS = "requirements.txt", ("requirements-local.txt", "requirements-dev.txt", "requirements-export.txt")
OSV = "https://api.osv.dev/v1/vulns/"
STOPS = {"high", "critical", "not rated"}

#: What was looked at and is not reached by this project, each with the reason. It is told, and does not stop anything. Take a
#: line out when its package goes, and look again when the code begins to use more of it.
NOT_REACHED: Dict[str, str] = {
    **dict.fromkeys(
        ("GHSA-36p7-vc44-83pf", "GHSA-xph7-9rjv-w5fr", "GHSA-2wm9-hf6c-p5cr"),
        "in Chroma’s own HTTP server, which is never started (src/vector_store.py opens the files itself)",
    ),
    **dict.fromkeys(
        ("GHSA-x24x-6cph-g679", "GHSA-gxwc-9pfr-x84p", "GHSA-8w9h-qcf8-jg86", "GHSA-xx49-6mph-j9xm"),
        "orjson comes with chromadb, for its HTTP server and client; no code here has it read or write anything",
    ),
    "GHSA-p9cj-vqc4-6qf6": "in the command “transformers serve”, which nothing here runs",
    "GHSA-rr9w-vmjp-9cg9": "in Pillow’s ImageMath, which nothing here calls",
}


class Found(NamedTuple):
    where: str
    package: str
    version: str
    advisory: str
    severity: str
    fixed_in: str

    @property
    def why_not(self) -> str:
        return NOT_REACHED.get(self.advisory, "")


def _run(*command: str, cwd: Path = ROOT) -> str:
    """What it writes. Both tools end with 1 when they find something, so an error is an answer that is none."""
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    if done.returncode not in (0, 1) or not done.stdout.strip():
        raise SystemExit(f"{' '.join(command[:3])} did not work:\n{done.stderr[-2000:]}")
    return done.stdout


def _versions(report: Dict[str, Any]) -> List[str]:
    """Without what follows a "+": "2.9.1+cpu" is 2.9.1 to whoever lists vulnerabilities."""
    return sorted(f"{one['metadata']['name']}=={one['metadata']['version'].split('+')[0]}" for one in report["install"])


def _asked(url: str) -> Dict[str, Any]:
    for wait_s in (2, 10, 0):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return json.load(response)
        except OSError as error:
            if getattr(error, "code", None) == 404:
                return {}
            if not wait_s:
                raise
            time.sleep(wait_s)
    return {}


def rated(names: Iterable[str]) -> Tuple[str, str]:
    """The advisory of GitHub among the names of a vulnerability, or its first name, and how severe GitHub says it is.
    pip-audit does not say that."""
    names = sorted(names, key=lambda name: not name.startswith("GHSA-"))
    severity = str((_asked(OSV + names[0]).get("database_specific") or {}).get("severity") or "not rated").lower()
    return names[0], severity


def in_python(requirements: str) -> List[Found]:
    with tempfile.TemporaryDirectory() as folder:
        report, pins = Path(folder, "report.json"), Path(folder, "pins.txt")
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--dry-run", "--ignore-installed", "--report", str(report),
                        "-r", requirements], cwd=ROOT, check=True)
        pins.write_text("\n".join(_versions(json.loads(report.read_text()))))
        said = json.loads(_run(sys.executable, "-m", "pip_audit", "--no-deps", "--disable-pip", "-r", str(pins), "-f", "json", "--aliases", "on"))
    found: List[Found] = []
    seen: Set[Tuple[str, str]] = set()
    for package in said["dependencies"]:
        for one in package.get("vulns", ()):
            if (package["name"], one["id"]) in seen:  # two databases can both have it
                continue
            seen.add((package["name"], one["id"]))
            advisory, severity = rated([one["id"], *one["aliases"]])
            found.append(Found(requirements, package["name"], package["version"], advisory, severity, ", ".join(one["fix_versions"])))
    return found


def in_the_site(said: Dict[str, Any], where: str) -> List[Found]:
    """What `npm audit --json` says. A package that only has another one in it names that, and is no finding of its own."""
    found = {}
    for name, package in said["vulnerabilities"].items():
        for one in package["via"]:
            if isinstance(one, dict):
                fix = package["fixAvailable"]
                fixed_in = f"{fix['name']} {fix['version']}" if isinstance(fix, dict) else "npm audit fix" if fix else ""
                advisory = one["url"].rsplit("/", 1)[-1]
                found[name, advisory] = Found(where, name, one["range"], advisory, one["severity"], fixed_in)
    return list(found.values())


def as_markdown(shipped: List[Found], others: List[Found]) -> str:
    def table(found: List[Found]) -> str:
        if not found:
            return "No known vulnerability.\n"
        rows = "".join(
            f"| {re.sub('[|]', ' ', f'{one.package} {one.version}')} | {one.advisory} | {one.severity} | {one.fixed_in or 'no version yet'} "
            f"| {one.why_not or '**nobody has looked yet**'} | {one.where} |\n" for one in found
        )
        return f"| Package | Advisory | Severity | Fixed in | Not reached, because | Where |\n|---|---|---|---|---|---|\n{rows}"

    return f"### What the live site is made of\n\n{table(shipped)}\n### The rest\n\n{table(others)}"


def main() -> int:
    npm = ("npm", "audit", "--package-lock-only", "--json")
    shipped = in_python(SHIPPED) + in_the_site(json.loads(_run(*npm, "--omit=dev", cwd=ROOT / "frontend")), "frontend")
    names = {(one.package, one.advisory) for one in shipped}
    others: List[Found] = []
    for found in (*(in_python(name) for name in OTHERS), in_the_site(json.loads(_run(*npm, cwd=ROOT / "frontend")), "frontend, for building and testing")):
        for one in found:
            if (one.package, one.advisory) not in names:  # each once, under the first file that has it
                names.add((one.package, one.advisory))
                others.append(one)
    text = as_markdown(shipped, others)
    print(text)
    file = os.environ.get("GITHUB_STEP_SUMMARY")
    if file:
        with open(file, "a", encoding="utf-8") as page:
            page.write(text)
    stops = [one for one in shipped if one.severity in STOPS and not one.why_not]
    if stops:
        print("\nThe live site has: " + ", ".join(f"{one.package} {one.advisory} ({one.severity})" for one in stops))
    return int(bool(stops))


if __name__ == "__main__":
    sys.exit(main())
