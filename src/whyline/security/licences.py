"""Read and normalise dependency licences, and detect new dependencies since a git ref."""

from __future__ import annotations

import importlib.metadata
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from whyline.security.findings import Finding, make_fingerprint
from whyline.security.lockfiles import NPM, PYPI, Dependency, LockfileReport, _find_files, _parse, normalize_pypi

UNKNOWN = "unknown"
DEFAULT_FLAG_LICENCES = ("GPL", "AGPL", "LGPL", "SSPL", "unknown")

_EXACT_MAP: dict[str, str] = {
    "mit": "MIT",
    "mit license": "MIT",
    "the mit license": "MIT",
    "the mit license (mit)": "MIT",
    "expat": "MIT",
    "expat license": "MIT",
    "apache-2.0": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "apache 2": "Apache-2.0",
    "apache-2": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "apache software license 2.0": "Apache-2.0",
    "asl 2.0": "Apache-2.0",
    "bsd-3-clause": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "bsd 3-clause license": "BSD-3-Clause",
    "3-clause bsd": "BSD-3-Clause",
    "3-clause bsd license": "BSD-3-Clause",
    "new bsd": "BSD-3-Clause",
    "new bsd license": "BSD-3-Clause",
    "modified bsd": "BSD-3-Clause",
    "modified bsd license": "BSD-3-Clause",
    "bsd-2-clause": "BSD-2-Clause",
    "bsd 2-clause": "BSD-2-Clause",
    "bsd 2-clause license": "BSD-2-Clause",
    "2-clause bsd": "BSD-2-Clause",
    "simplified bsd": "BSD-2-Clause",
    "simplified bsd license": "BSD-2-Clause",
    "freebsd": "BSD-2-Clause",
    "bsd": "BSD",
    "bsd license": "BSD",
    "isc": "ISC",
    "isc license": "ISC",
    "isc license (iscl)": "ISC",
    "mpl-2.0": "MPL-2.0",
    "mpl 2.0": "MPL-2.0",
    "mozilla public license 2.0": "MPL-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "psf": "PSF-2.0",
    "psf-2.0": "PSF-2.0",
    "python software foundation": "PSF-2.0",
    "python software foundation license": "PSF-2.0",
    "unlicense": "Unlicense",
    "the unlicense": "Unlicense",
    "cc0": "CC0-1.0",
    "cc0-1.0": "CC0-1.0",
    "public domain": "CC0-1.0",
    "zlib": "Zlib",
    "zlib license": "Zlib",
    "0bsd": "0BSD",
    "gpl-3.0-or-later": "GPL-3.0-or-later",
    "gplv3+": "GPL-3.0-or-later",
    "gpl 3+": "GPL-3.0-or-later",
    "gpl-3.0+": "GPL-3.0-or-later",
    "gnu general public license v3 or later (gplv3+)": "GPL-3.0-or-later",
    "gnu general public license v3 or later": "GPL-3.0-or-later",
    "gpl-3.0": "GPL-3.0",
    "gpl-3.0-only": "GPL-3.0",
    "gplv3": "GPL-3.0",
    "gpl 3": "GPL-3.0",
    "gpl 3.0": "GPL-3.0",
    "gnu general public license v3 (gplv3)": "GPL-3.0",
    "gnu general public license v3": "GPL-3.0",
    "gpl-2.0-or-later": "GPL-2.0-or-later",
    "gplv2+": "GPL-2.0-or-later",
    "gpl 2+": "GPL-2.0-or-later",
    "gpl-2.0+": "GPL-2.0-or-later",
    "gnu general public license v2 or later (gplv2+)": "GPL-2.0-or-later",
    "gnu general public license v2 or later": "GPL-2.0-or-later",
    "gpl-2.0": "GPL-2.0",
    "gpl-2.0-only": "GPL-2.0",
    "gplv2": "GPL-2.0",
    "gpl 2": "GPL-2.0",
    "gpl 2.0": "GPL-2.0",
    "gnu general public license v2 (gplv2)": "GPL-2.0",
    "gnu general public license v2": "GPL-2.0",
    "gpl": "GPL",
    "gnu general public license": "GPL",
    "agpl-3.0-or-later": "AGPL-3.0-or-later",
    "agplv3+": "AGPL-3.0-or-later",
    "agpl-3.0+": "AGPL-3.0-or-later",
    "gnu affero general public license v3 or later": "AGPL-3.0-or-later",
    "gnu affero general public license v3 or later (agplv3+)": "AGPL-3.0-or-later",
    "agpl-3.0": "AGPL-3.0",
    "agpl-3.0-only": "AGPL-3.0",
    "agplv3": "AGPL-3.0",
    "agpl 3": "AGPL-3.0",
    "agpl 3.0": "AGPL-3.0",
    "gnu affero general public license v3": "AGPL-3.0",
    "gnu affero general public license v3 (agplv3)": "AGPL-3.0",
    "agpl": "AGPL",
    "gnu affero general public license": "AGPL",
    "lgpl-3.0-or-later": "LGPL-3.0-or-later",
    "lgplv3+": "LGPL-3.0-or-later",
    "lgpl-3.0+": "LGPL-3.0-or-later",
    "gnu lesser general public license v3 or later (lgplv3+)": "LGPL-3.0-or-later",
    "gnu lesser general public license v3 or later": "LGPL-3.0-or-later",
    "lgpl-3.0": "LGPL-3.0",
    "lgpl-3.0-only": "LGPL-3.0",
    "lgplv3": "LGPL-3.0",
    "lgpl 3": "LGPL-3.0",
    "lgpl 3.0": "LGPL-3.0",
    "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0",
    "gnu lesser general public license v3": "LGPL-3.0",
    "lgpl-2.1-or-later": "LGPL-2.1-or-later",
    "lgplv2.1+": "LGPL-2.1-or-later",
    "lgpl-2.1+": "LGPL-2.1-or-later",
    "gnu lesser general public license v2.1 or later": "LGPL-2.1-or-later",
    "lgpl-2.1": "LGPL-2.1",
    "lgpl-2.1-only": "LGPL-2.1",
    "lgplv2.1": "LGPL-2.1",
    "gnu lesser general public license v2.1": "LGPL-2.1",
    "gnu lesser general public license v2 (lgplv2)": "LGPL-2.1",
    "lgpl": "LGPL",
    "gnu lesser general public license": "LGPL",
    "sspl": "SSPL-1.0",
    "sspl-1.0": "SSPL-1.0",
    "sspl 1.0": "SSPL-1.0",
    "server side public license": "SSPL-1.0",
}

_UNKNOWN_VALUES = frozenset({"", "unknown", "none", "n/a", "unspecified", "other", "other/proprietary license"})
_SPDX_SPLIT = re.compile(r"\s+(?:AND|OR)\s+", re.IGNORECASE)


def normalise(raw: str | None) -> str:
    """Normalise a licence string to a short SPDX-style id where possible."""
    if not raw or not isinstance(raw, str):
        return UNKNOWN
    text = raw.strip()
    if not text:
        return UNKNOWN
    low = re.sub(r"\s+", " ", text).lower()
    if low in _UNKNOWN_VALUES:
        return UNKNOWN
    if low in _EXACT_MAP:
        return _EXACT_MAP[low]
    if "\n" in text:
        first = text.splitlines()[0].strip()
        first_low = re.sub(r"\s+", " ", first).lower()
        if first_low in _EXACT_MAP:
            return _EXACT_MAP[first_low]
        return UNKNOWN
    if len(text) > 80:
        return UNKNOWN
    return text


def is_flagged(licence: str, flag_licences: Iterable[str] = DEFAULT_FLAG_LICENCES) -> bool:
    """True when `licence` matches any prefix in `flag_licences` (case-insensitive)."""
    prefixes = tuple(p.strip().upper() for p in flag_licences if p and p.strip())
    if not prefixes:
        return False
    value = (licence or UNKNOWN).strip()
    if not value:
        value = UNKNOWN
    parts = [p.strip().upper() for p in _SPDX_SPLIT.split(value) if p.strip()]
    return any(part.startswith(prefix) for part in parts for prefix in prefixes)


def _from_classifiers(classifiers: Iterable[str]) -> str:
    for item in classifiers:
        if not isinstance(item, str):
            continue
        parts = [p.strip() for p in item.split("::")]
        if len(parts) < 2 or parts[0].lower() != "license":
            continue
        # Walk from the most specific segment backwards.
        for segment in reversed(parts[1:]):
            if segment.lower() == "osi approved":
                continue
            norm = normalise(segment)
            if norm != UNKNOWN:
                return norm
    return UNKNOWN


def _meta_get(meta: Any, key: str) -> str | None:
    if meta is None:
        return None
    if isinstance(meta, Mapping):
        for k, v in meta.items():
            if isinstance(k, str) and k.lower() == key.lower():
                return v if isinstance(v, str) else None
        return None
    get = getattr(meta, "get", None)
    if callable(get):
        val = get(key)
        return val if isinstance(val, str) else None
    return None


def _meta_classifiers(meta: Any) -> list[str]:
    if meta is None:
        return []
    if isinstance(meta, Mapping):
        for k, v in meta.items():
            if isinstance(k, str) and k.lower() in ("classifier", "classifiers"):
                if isinstance(v, str):
                    return [v]
                if isinstance(v, (list, tuple)):
                    return [x for x in v if isinstance(x, str)]
        return []
    get_all = getattr(meta, "get_all", None)
    if callable(get_all):
        vals = get_all("Classifier")
        if vals:
            return [x for x in vals if isinstance(x, str)]
    return []


def extract_pypi_licence(meta: Any) -> str:
    """Extract and normalise a PyPI package licence from its metadata.

    Order: `License-Expression`, else `License`, else `License ::` classifiers.
    """
    if meta is None:
        return UNKNOWN
    expr = normalise(_meta_get(meta, "License-Expression"))
    if expr != UNKNOWN:
        return expr
    lic = normalise(_meta_get(meta, "License"))
    if lic != UNKNOWN:
        return lic
    return _from_classifiers(_meta_classifiers(meta))


def _venv_site_packages(root: Path) -> list[str]:
    paths: list[str] = []
    for venv_name in (".venv", "venv"):
        venv = root / venv_name
        if not venv.is_dir():
            continue
        for candidate in sorted(venv.glob("lib/python*/site-packages")):
            if candidate.is_dir():
                paths.append(str(candidate))
        win_sp = venv / "Lib" / "site-packages"
        if win_sp.is_dir():
            paths.append(str(win_sp))
    return paths


def _default_metadata_lookup(root: Path) -> Callable[[str], Any]:
    search_paths = _venv_site_packages(root)
    dists: dict[str, Any] = {}
    if search_paths:
        for dist in importlib.metadata.distributions(path=search_paths):
            name = dist.metadata.get("Name")
            if name:
                dists[normalize_pypi(name)] = dist.metadata

    def lookup(name: str) -> Any:
        norm = normalize_pypi(name)
        if norm in dists:
            return dists[norm]
        try:
            return importlib.metadata.metadata(name)
        except importlib.metadata.PackageNotFoundError:
            return None

    return lookup


def _read_npm_licences(root: Path, source_file: str) -> dict[str, str]:
    path = root / source_file
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}
    out: dict[str, str] = {}
    for key, entry in (data.get("packages") or {}).items():
        if key == "" or not isinstance(entry, dict) or "node_modules/" not in key:
            continue
        name = entry.get("name") or key.rsplit("node_modules/", 1)[1]
        raw_lic = entry.get("license")
        if isinstance(raw_lic, dict):
            raw_lic = raw_lic.get("type")
        norm = normalise(raw_lic if isinstance(raw_lic, str) else None)
        if name not in out or out[name] == UNKNOWN:
            out[name] = norm
    return out


def read(
    root: Path | str,
    deps: list[Dependency],
    *,
    metadata: Callable[[str], Any] | Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Return `{dep.name: normalised_licence}` for each dependency in `deps`."""
    root_path = Path(root)
    if metadata is None:
        lookup: Callable[[str], Any] = _default_metadata_lookup(root_path)
    elif isinstance(metadata, Mapping):
        norm_map = {normalize_pypi(k): v for k, v in metadata.items()}

        def lookup(name: str) -> Any:
            return metadata.get(name) if name in metadata else norm_map.get(normalize_pypi(name))
    else:
        lookup = metadata

    npm_cache: dict[str, dict[str, str]] = {}
    result: dict[str, str] = {}
    for dep in deps:
        if dep.ecosystem == PYPI:
            try:
                meta = lookup(dep.name)
            except Exception:  # noqa: BLE001
                meta = None
            result[dep.name] = extract_pypi_licence(meta)
        elif dep.ecosystem == NPM:
            src = dep.source_file or "package-lock.json"
            if src not in npm_cache:
                npm_cache[src] = (
                    _read_npm_licences(root_path, src)
                    if Path(src).name == "package-lock.json"
                    else {}
                )
            result[dep.name] = npm_cache[src].get(dep.name, UNKNOWN)
        else:
            result[dep.name] = UNKNOWN
    return result


def check(
    root: Path | str,
    deps: list[Dependency],
    flag_licences: tuple[str, ...] = DEFAULT_FLAG_LICENCES,
    *,
    metadata: Callable[[str], Any] | Mapping[str, Any] | None = None,
) -> list[Finding]:
    """Return a low-severity Finding for each dependency whose licence is flagged."""
    lic_map = read(root, deps, metadata=metadata)
    findings: list[Finding] = []
    seen: set[tuple[str, str]] = set()
    for dep in deps:
        key = (dep.ecosystem, dep.name)
        if key in seen:
            continue
        seen.add(key)
        lic = lic_map.get(dep.name, UNKNOWN)
        if not is_flagged(lic, flag_licences):
            continue
        findings.append(
            Finding(
                kind="dependency",
                rule="licence",
                title=f"{dep.name} {dep.version}: licence {lic}",
                severity="low",
                path=dep.source_file,
                preview=f"{dep.name}=={dep.version} ({lic})",
                fingerprint=make_fingerprint("dependency", "licence", f"{dep.ecosystem}:{dep.name}", lic),
                fix_hint=f"review {dep.name}'s licence ({lic})",
            )
        )
    return findings


def new_since(
    root: Path | str,
    ref: str,
    *,
    run: Callable = subprocess.run,
) -> list[Dependency]:
    """Dependencies in the lockfiles now that were not in them at `ref`."""
    if not ref:
        return []
    root_path = Path(root)
    current_files = _find_files(root_path)
    if not current_files:
        return []

    current_report = LockfileReport()
    old_report = LockfileReport()
    for path in current_files:
        rel = path.relative_to(root_path).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            _parse(path.name, text, rel, current_report)
        except (ValueError, OSError):
            continue
        try:
            res = run(
                ["git", "show", f"{ref}:{rel}"],
                cwd=str(root_path),
                capture_output=True,
                text=True,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if getattr(res, "returncode", 1) == 0:
            old_text = getattr(res, "stdout", "") or ""
            try:
                _parse(path.name, old_text, rel, old_report)
            except ValueError:
                pass

    old_keys = {(d.ecosystem, d.name) for d in old_report.dependencies}
    added: list[Dependency] = []
    seen: set[tuple[str, str]] = set()
    for dep in current_report.dependencies:
        key = (dep.ecosystem, dep.name)
        if key not in old_keys and key not in seen:
            seen.add(key)
            added.append(dep)
    return added
