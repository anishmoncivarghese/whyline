from __future__ import annotations

from whyline.agents import convert
from whyline.raaid import export as raaid_export, store as raaid_store


def _stub_docx(monkeypatch, *, ok: bool = True):
    seen = {}

    def to_docx(md, out):
        seen["md"] = md
        seen["out"] = out
        if not ok:
            return None
        out.write_bytes(b"docx-bytes")
        return out

    monkeypatch.setattr(convert, "to_docx", to_docx)
    return seen


def test_to_markdown_tables_open_then_closed_and_closed_status():
    items = [
        raaid_store.Item(
            id="RSK-1",
            kind=raaid_store.Kind.RISK,
            title="Closed risk",
            severity="high",
            status="closed",
            outcome="Mitigated",
            reason="Added circuit breaker",
            raised_by="alice",
            raised_at="2026-12-20T10:00:00+00:00",
            source={"type": "docs"},
        ),
        raaid_store.Item(
            id="RSK-2",
            kind=raaid_store.Kind.RISK,
            title="Open risk | with pipe",
            severity="medium",
            status="open",
            raised_by="bob",
            raised_at="2026-12-21T10:00:00+00:00",
            source={"type": "you"},
        ),
        raaid_store.Item(
            id="ISS-1",
            kind=raaid_store.Kind.ISSUE,
            title="Broken login",
            severity="blocker",
            status="open",
            fix_status="to_fix",
            raised_by="agent",
            raised_at="2026-12-22T10:00:00+00:00",
            source={"type": "github"},
        ),
    ]

    md = raaid_export.to_markdown(items, title="Project RAAID")
    assert md.startswith("# Project RAAID\n")
    headings = ["## Risks", "## Assumptions", "## Actions", "## Issues", "## Dependencies"]
    positions = [md.index(h) for h in headings]
    assert positions == sorted(positions)
    assert "| Id | Severity | Title | Source | Raised | Status |" in md

    # Open risk appears before closed risk
    assert md.index("| RSK-2 |") < md.index("| RSK-1 |")
    assert "Open risk \\| with pipe" in md
    assert "| RSK-1 | high | Closed risk | Docs | 2026-12-20 (alice) | Mitigated: Added circuit breaker |" in md
    assert "| ISS-1 | blocker | Broken login | GitHub | 2026-12-22 (agent) | To fix |" in md


def test_export_writes_markdown_and_docx(tmp_path, monkeypatch):
    raaid_store.add(tmp_path, "risk", "Vendor outage", severity="high", by="you")
    seen = _stub_docx(monkeypatch, ok=True)
    out_dir = tmp_path / "out"

    result = raaid_export.export(tmp_path, out_dir)
    md_path = out_dir / "raaid-log.md"
    docx_path = out_dir / "raaid-log.docx"
    assert result.files == [md_path, docx_path]
    assert result.notes == []
    assert md_path.is_file()
    assert docx_path.is_file()
    assert seen["md"] == md_path
    assert seen["out"] == docx_path
    assert "Vendor outage" in md_path.read_text(encoding="utf-8")


def test_export_default_out_dir_and_docx_failure_note(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    raaid_store.add(tmp_path, "action", "Rotate keys", by="you")
    _stub_docx(monkeypatch, ok=False)

    result = raaid_export.export(tmp_path)
    expected_md = tmp_path / "home" / "Downloads" / "raaid-log.md"
    assert result.files == [expected_md]
    assert expected_md.is_file()
    assert any("Word could not be written" in note for note in result.notes)
