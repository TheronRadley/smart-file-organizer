"""The checklist record must never report more than what was actually checked."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("windows_checklist", ROOT / "scripts" / "windows_checklist.py")
assert _SPEC is not None and _SPEC.loader is not None
windows_checklist = importlib.util.module_from_spec(_SPEC)
sys.modules["windows_checklist"] = windows_checklist
_SPEC.loader.exec_module(windows_checklist)

REPORT = """<testsuites><testsuite>
<testcase name="a[one]"><properties><property name="checklist_section" value="6"/>
<property name="checklist_check" value="Volumes"/></properties></testcase>
<testcase name="a[two]"><properties><property name="checklist_section" value="6"/>
<property name="checklist_check" value="Volumes"/></properties><skipped message="no volume"/></testcase>
<testcase name="b"><properties><property name="checklist_section" value="3"/>
<property name="checklist_check" value="Locks"/></properties><failure message="it broke">trace</failure></testcase>
<testcase name="c"><properties><property name="checklist_section" value="1"/>
<property name="checklist_check" value="Stop"/></properties></testcase>
</testsuite></testsuites>"""


def test_skipped_and_failed_variants_are_not_reported_as_passed(tmp_path: Path) -> None:
    report = tmp_path / "report.xml"
    report.write_text(REPORT, encoding="utf-8")
    record = windows_checklist.render(windows_checklist.read_outcomes(report), {"Windows": "test"})
    assert "| 1. Stop during a scan | Stop | Passed |" in record
    assert "| 3. Occupied destinations | Locks | FAILED |" in record
    assert "| 6. Removable and network volumes | Volumes | incomplete (1 of 2) |" in record
    assert "it broke" in record and "no volume" in record
