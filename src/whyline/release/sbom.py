"""Build and write a CycloneDX 1.5 JSON SBOM from project lockfiles."""

from __future__ import annotations

import json
from pathlib import Path

from whyline.security import lockfiles


def _purl(ecosystem: str, name: str, version: str) -> str:
    if ecosystem == lockfiles.PYPI:
        return f"pkg:pypi/{name}@{version}"
    if ecosystem == lockfiles.NPM:
        encoded = f"%40{name[1:]}" if name.startswith("@") else name
        return f"pkg:npm/{encoded}@{version}"
    return f"pkg:{ecosystem.lower()}/{name}@{version}"


def build(root: str | Path, name: str, version: str) -> dict:
    """Return a CycloneDX 1.5 JSON dict for `name`@`version` and its lockfile deps."""
    components: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for dep in lockfiles.read_all(root):
        key = (dep.ecosystem, dep.name, dep.version)
        if key in seen:
            continue
        seen.add(key)
        components.append(
            {
                "type": "library",
                "name": dep.name,
                "version": dep.version,
                "purl": _purl(dep.ecosystem, dep.name, dep.version),
            }
        )
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "name": name,
                "version": version,
            }
        },
        "components": components,
    }


def write(root: str | Path, name: str, version: str, out_dir: str | Path) -> Path:
    """Write `<name>-<version>.cdx.json` into `out_dir` and return its path."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{name}-{version}.cdx.json"
    bom = build(root, name, version)
    path.write_text(json.dumps(bom, indent=2) + "\n", encoding="utf-8")
    return path
