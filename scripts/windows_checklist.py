"""Run the automated Windows safety checklist and write a dated record of the outcomes."""

from __future__ import annotations

import argparse
import os
import platform
import subprocess
import sys
import sysconfig
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smart_file_organizer import __version__  # noqa: E402

SECTIONS = {
    "1": "Stop during a scan",
    "2": "Shutdown during a move",
    "3": "Occupied destinations",
    "4": "Junctions and symbolic links",
    "5": "Unusual file names",
    "6": "Removable and network volumes",
    "7": "Recovery from History",
    "8": "Interface and lifecycle",
}


@dataclass(frozen=True)
class Outcome:
    section: str
    check: str
    test: str
    status: str
    detail: str = ""


def read_outcomes(report: Path) -> list[Outcome]:
    outcomes = []
    for case in ET.parse(report).getroot().iter("testcase"):
        properties = {item.get("name"): item.get("value") or "" for item in case.iter("property")}
        status, detail = "passed", ""
        for tag, name in (("failure", "FAILED"), ("error", "FAILED"), ("skipped", "skipped")):
            if (element := case.find(tag)) is not None:
                status, detail = name, element.get("message") or ""
        outcomes.append(
            Outcome(
                properties.get("checklist_section", ""),
                properties.get("checklist_check", ""),
                case.get("name") or "",
                status,
                detail,
            )
        )
    return outcomes


def render(outcomes: Iterable[Outcome], environment: dict[str, str], extra: Iterable[Outcome] = ()) -> str:
    """Markdown record: the environment, then one row per check with all its variants counted together."""
    lines = ["| | |", "|---|---|", *(f"| {key} | {value} |" for key, value in environment.items()), ""]
    grouped: dict[tuple[str, str], list[Outcome]] = {}
    for outcome in (*outcomes, *extra):
        grouped.setdefault((outcome.section, outcome.check), []).append(outcome)
    lines += ["| Section | Check | Result |", "|---|---|---|"]
    problems: list[str] = []
    for (section, check), items in sorted(grouped.items(), key=lambda entry: entry[0][0]):
        bad = [item for item in items if item.status != "passed"]
        result = f"{'FAILED' if any(item.status == 'FAILED' for item in bad) else 'incomplete'}" if bad else "Passed"
        count = f" ({len(items) - len(bad)} of {len(items)})" if len(items) > 1 else ""
        lines.append(f"| {section}. {SECTIONS.get(section, '')} | {check} | {result}{count} |")
        problems += [f"- `{item.test}` {item.status}: {item.detail[:1500]}" for item in bad]
    return "\n".join([*lines, *(["", "Problems:", "", *problems] if problems else [])]) + "\n"


def environment() -> dict[str, str]:
    commit = os.environ.get("SFO_COMMIT") or os.environ.get("GITHUB_SHA") or _git_commit()
    return {
        "Date": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "Windows": _windows_version(),
        "Processor": f"{os.environ.get('RUNNER_ARCH') or platform.machine()} (Python build: {sysconfig.get_platform()})",
        "Application": f"{__version__}, commit {commit[:12]}",
    }


def _windows_version() -> str:
    if sys.platform != "win32":
        return f"not Windows ({platform.platform()})"
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:

        def value(name: str) -> str:
            try:
                return str(winreg.QueryValueEx(key, name)[0])
            except OSError:
                return "?"

        # ProductName still says "Windows 10" on Windows 11, whose builds start at 22000.
        product, build = value("ProductName"), value("CurrentBuild")
        if build.isdigit() and int(build) >= 22000 and "Server" not in product:
            product = product.replace("Windows 10", "Windows 11")
        return f"{product} {value('DisplayVersion')}, build {build}.{value('UBR')}"


def _git_commit() -> str:
    result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False)
    return result.stdout.strip() or "unknown"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "checklist-record.md")
    parser.add_argument("--packaged", type=Path, help="Also run scripts/smoke_windows.py against this executable")
    options = parser.parse_args()
    if sys.platform != "win32":
        parser.error("The checklist describes Windows behavior, so it must run on Windows.")

    extra: list[Outcome] = []
    if options.packaged:
        smoke = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "smoke_windows.py"), str(options.packaged)],
            capture_output=True,
            text=True,
            check=False,
        )
        print(smoke.stdout, smoke.stderr, sep="\n")
        extra.append(
            Outcome(
                "8",
                "Installed app: cancel, resume, verify, undo; closes with no process left; restarts after being killed",
                "smoke_windows.py",
                "passed" if smoke.returncode == 0 else "FAILED",
                (smoke.stderr or smoke.stdout).strip()[-1500:].replace("\n", " "),
            )
        )
    with TemporaryDirectory(prefix="sfo-checklist-") as scratch:
        report = Path(scratch) / "report.xml"
        command = [sys.executable, "-m", "pytest", "-m", "checklist", "-v", "-rs", f"--junitxml={report}"]
        code = subprocess.run([*command, "-o", "junit_family=xunit1"], cwd=ROOT, check=False).returncode
        outcomes = read_outcomes(report) if report.is_file() else []
    record = render(outcomes, environment(), extra)
    options.output.write_text(record, encoding="utf-8", newline="\n")
    print(record)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(record)
    return code or int(any(item.status == "FAILED" for item in extra))


if __name__ == "__main__":
    raise SystemExit(main())
