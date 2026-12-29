import json
import re
from pathlib import Path

import pytest

from whyline.release import cli as release_cli
from whyline.release import sbom, workflows
from whyline.release.config import ReleaseConfig
from whyline.release.targets import pypi


def test_sbom_matches_lockfile(tmp_path: Path):
    (tmp_path / "uv.lock").write_text(
        'version = 1\n'
        '[[package]]\nname = "demo"\nversion = "1.0.0"\nsource = { editable = "." }\n'
        '[[package]]\nname = "Requests"\nversion = "2.32.3"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        '[[package]]\nname = "urllib3"\nversion = "2.2.2"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        '[[package]]\nname = "requests"\nversion = "2.32.3"\n'
        'source = { registry = "https://pypi.org/simple" }\n',
        encoding="utf-8",
    )
    bom = sbom.build(tmp_path, "demo", "1.0.0")
    assert bom["bomFormat"] == "CycloneDX"
    assert bom["specVersion"] == "1.5"
    assert bom["metadata"]["component"] == {
        "type": "application",
        "name": "demo",
        "version": "1.0.0",
    }
    assert bom["components"] == [
        {
            "type": "library",
            "name": "requests",
            "version": "2.32.3",
            "purl": "pkg:pypi/requests@2.32.3",
        },
        {
            "type": "library",
            "name": "urllib3",
            "version": "2.2.2",
            "purl": "pkg:pypi/urllib3@2.2.2",
        },
    ]


def test_sbom_purl_forms_pypi_and_npm(tmp_path: Path):
    (tmp_path / "requirements.txt").write_text("click==8.1.7\n", encoding="utf-8")
    (tmp_path / "package-lock.json").write_text(
        json.dumps(
            {
                "packages": {
                    "": {"name": "demo", "version": "1.0.0"},
                    "node_modules/lodash": {
                        "version": "4.17.21",
                        "resolved": "https://registry.npmjs.org/lodash/-/lodash-4.17.21.tgz",
                    },
                    "node_modules/@types/node": {
                        "version": "22.0.0",
                        "resolved": "https://registry.npmjs.org/@types/node/-/node-22.0.0.tgz",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    bom = sbom.build(tmp_path, "demo", "1.0.0")
    purls = {c["purl"] for c in bom["components"]}
    assert purls == {
        "pkg:pypi/click@8.1.7",
        "pkg:npm/lodash@4.17.21",
        "pkg:npm/%40types/node@22.0.0",
    }


def test_sbom_no_lockfile_returns_top_component_only(tmp_path: Path):
    bom = sbom.build(tmp_path, "empty-proj", "0.1.0")
    assert bom["metadata"]["component"]["name"] == "empty-proj"
    assert bom["metadata"]["component"]["version"] == "0.1.0"
    assert bom["components"] == []


def test_sbom_write_creates_cdx_json(tmp_path: Path):
    (tmp_path / "requirements.txt").write_text("httpx==0.27.0\n", encoding="utf-8")
    out_dir = tmp_path / "dist-sbom"
    written = sbom.write(tmp_path, "demo", "1.2.3", out_dir)
    assert written == out_dir / "demo-1.2.3.cdx.json"
    data = json.loads(written.read_text(encoding="utf-8"))
    assert data["specVersion"] == "1.5"
    assert len(data["components"]) == 1
    assert data["components"][0]["purl"] == "pkg:pypi/httpx@0.27.0"


def test_cli_release_sbom(tmp_path: Path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "2.0.0"\n', encoding="utf-8"
    )
    (tmp_path / "requirements.txt").write_text("click==8.1.7\n", encoding="utf-8")
    monkeypatch.setattr(release_cli, "_root", lambda: tmp_path)
    out_dir = tmp_path / "out-sbom"
    rc = release_cli.main(["sbom", "--out", str(out_dir)])
    assert rc == 0
    written = out_dir / "demo-2.0.0.cdx.json"
    assert written.is_file()
    assert "demo-2.0.0.cdx.json" in capsys.readouterr().out


def test_pypi_template_has_three_additions():
    text = pypi.template_text()
    # 1. PyPI publish with attestations on, pinned by 40-hex sha
    assert re.search(r"pypa/gh-action-pypi-publish@[0-9a-f]{40}", text)
    assert "attestations: true" in text
    # 2. attestations: write + actions/attest-build-provenance pinned by sha for dist/*
    assert "attestations: write" in text
    assert re.search(r"actions/attest-build-provenance@[0-9a-f]{40}", text)
    assert "subject-path: dist/*" in text
    # 3. SBOM generation and attaching to GitHub release
    assert "whyline release sbom --out dist-sbom/" in text
    assert "gh release upload" in text
    assert not workflows.needs_attestation(text)


def test_plan_attestations_diff_against_customised_workflow(tmp_path: Path):
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "publish.yml"
    original = (
        "name: Custom Publish\n"
        "on:\n"
        "  push:\n"
        "    tags:\n"
        "      - 'v*'\n"
        "jobs:\n"
        "  release:\n"
        "    runs-on: ubuntu-latest\n"
        "    permissions:\n"
        "      id-token: write\n"
        "      contents: read\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - run: uv build\n"
        "      - uses: pypa/gh-action-pypi-publish@release/v1\n"
    )
    wf.write_text(original, encoding="utf-8")

    plan = workflows.plan_attestations(tmp_path)
    assert plan is not None
    assert plan.can_apply is True
    assert "+      attestations: write" in plan.diff
    assert "+          attestations: true" in plan.diff
    assert "actions/attest-build-provenance@" in plan.diff
    assert "whyline release sbom --out dist-sbom/" in plan.diff
    # File is untouched until apply_attestations is called
    assert wf.read_text(encoding="utf-8") == original

    workflows.apply_attestations(tmp_path, plan)
    updated = wf.read_text(encoding="utf-8")
    assert not workflows.needs_attestation(updated)
    assert workflows.plan_attestations(tmp_path) is None


def test_plan_attestations_unplaceable_when_publish_job_missing(tmp_path: Path):
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    wf = wf_dir / "release-pypi.yml"
    # No jobs: block with a publish step
    wf.write_text(
        "name: Odd Workflow\n"
        "on:\n"
        "  push:\n"
        "    tags: ['v*']\n"
        "# comment mentioning uv publish\n",
        encoding="utf-8",
    )
    plan = workflows.plan_attestations(tmp_path)
    assert plan is not None
    assert plan.can_apply is False
    assert plan.diff == ""
    assert "attestations: write" in plan.manual_lines
    assert "actions/attest-build-provenance@" in plan.manual_lines
    assert "whyline release sbom --out dist-sbom/" in plan.manual_lines
    with pytest.raises(ValueError):
        workflows.apply_attestations(tmp_path, plan)


def test_verify_warns_when_attestations_missing_never_fails(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "1.2.3"\n', encoding="utf-8"
    )
    release_json = {
        "urls": [
            {"filename": "demo-1.2.3-py3-none-any.whl"},
            {"filename": "demo-1.2.3.tar.gz"},
        ]
    }
    calls: list[str] = []

    def get_missing(url: str):
        calls.append(url)
        if url.endswith("/json"):
            return (200, release_json)
        if url.endswith("demo-1.2.3-py3-none-any.whl/provenance"):
            return 200
        return 404

    target = pypi.PyPITarget(get=get_missing, sleep=lambda _: None)
    ok, msg = target.verify(tmp_path, ReleaseConfig(), "1.2.3", run=None, fetch=None)
    assert ok is True
    assert "Warning:" in msg
    assert "demo-1.2.3.tar.gz" in msg
    assert "https://pypi.org/integrity/demo/1.2.3/demo-1.2.3.tar.gz/provenance" in calls

    def get_all_present(url: str):
        if url.endswith("/json"):
            return (200, release_json)
        return 200

    target_ok = pypi.PyPITarget(get=get_all_present, sleep=lambda _: None)
    assert target_ok.verify(tmp_path, ReleaseConfig(), "1.2.3", run=None, fetch=None) == (True, "")
