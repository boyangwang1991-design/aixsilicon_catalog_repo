"""Minimal stdlib-only helpers for AIXSILICON decentralized VLNV catalog.

Zero third-party dependencies required: uses PyYAML when installed and falls
back to lightweight stdlib parsing for repos.yaml, catalog/index.yaml, and
CAPI2 .core files.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

CATALOG_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPOS_YAML = CATALOG_ROOT / "repos.yaml"
DEFAULT_INDEX_JSON = CATALOG_ROOT / "index.json"
DEFAULT_CATALOG_DIR = CATALOG_ROOT / "catalog"

_IGNORED_DIRS = {".git", ".venv", "build", "cache", "fusesoc_libraries", "__pycache__", "node_modules"}
_CORE_SUBDIRS = {"fusesoc", "core", "cores"}
_VLNV_NAME_RE = re.compile(r"^\s*name\s*:\s*['\"]?([A-Za-z0-9._-]+:[A-Za-z0-9._-]*:[A-Za-z0-9._-]+(?::[A-Za-z0-9._-]+)?)['\"]?")
_DEPEND_LINE_RE = re.compile(r"^\s*-\s*['\"]?([~^>=<!]*\s*[A-Za-z0-9._-]+:[A-Za-z0-9._-]*:[A-Za-z0-9._-]+(?::[A-Za-z0-9._-]+)?)['\"]?")


def _try_yaml_load(text: str) -> Any | None:
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        return yaml.safe_load(text)
    except Exception:
        return None


def _parse_inline_list(raw: str) -> list[str]:
    inner = raw.strip()[1:-1].strip()
    if not inner:
        return []
    return [item.strip().strip("'\"") for item in inner.split(",") if item.strip()]


def _parse_repos_yaml_stdlib(text: str) -> dict[str, Any]:
    """Minimal parser for the flat schema of repos.yaml when PyYAML is absent."""
    result: dict[str, Any] = {"repositories": []}
    current: dict[str, Any] | None = None
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if indent == 0 and ":" in stripped and stripped != "repositories:":
            key, val = stripped.split(":", 1)
            result[key.strip()] = val.strip().strip("'\"")
        elif stripped.startswith("- ") and indent >= 2:
            if current is not None:
                result["repositories"].append(current)
            current = {}
            rest = stripped[2:].strip()
            if ":" in rest:
                key, val = rest.split(":", 1)
                val_s = val.strip()
                current[key.strip()] = (
                    _parse_inline_list(val_s) if val_s.startswith("[") and val_s.endswith("]") else val_s.strip("'\"")
                )
        elif current is not None and indent >= 4 and ":" in stripped:
            key, val = stripped.split(":", 1)
            val_s = val.strip()
            current[key.strip()] = (
                _parse_inline_list(val_s) if val_s.startswith("[") and val_s.endswith("]") else val_s.strip("'\"")
            )
    if current is not None:
        result["repositories"].append(current)
    return result


def load_repos_registry(path: Path = DEFAULT_REPOS_YAML) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    parsed = _try_yaml_load(text)
    if isinstance(parsed, dict) and "repositories" in parsed:
        return parsed
    return _parse_repos_yaml_stdlib(text)


def load_index_json(path: Path = DEFAULT_INDEX_JSON) -> dict[str, Any] | None:
    """Load catalog index.json if present and valid."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _parse_simple_list_yaml_stdlib(text: str, list_key: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_list = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if indent == 0 and stripped == f"{list_key}:":
            in_list = True
            continue
        if not in_list:
            continue
        if indent == 0 and not stripped.startswith("- "):
            break
        if stripped.startswith("- "):
            if current is not None:
                items.append(current)
            current = {}
            rest = stripped[2:].strip()
            if ":" in rest:
                key, val = rest.split(":", 1)
                current[key.strip()] = val.strip().strip("'\"")
        elif current is not None and ":" in stripped:
            key, val = stripped.split(":", 1)
            current[key.strip()] = val.strip().strip("'\"")
    if current is not None:
        items.append(current)
    return items


def load_published_assets(catalog_dir: Path = DEFAULT_CATALOG_DIR) -> dict[str, dict[str, Any]]:
    """Load published asset metadata from catalog/index.yaml keyed by VLNV."""
    index_yaml = catalog_dir / "index.yaml"
    if not index_yaml.is_file():
        return {}
    try:
        raw = index_yaml.read_text(encoding="utf-8")
    except OSError:
        return {}
    parsed = _try_yaml_load(raw)
    if isinstance(parsed, dict) and isinstance(parsed.get("assets"), list):
        entries = [e for e in parsed["assets"] if isinstance(e, dict)]
    else:
        entries = _parse_simple_list_yaml_stdlib(raw, "assets")

    result: dict[str, dict[str, Any]] = {}
    for entry in entries:
        vlnv = str(entry.get("vlnv", "")).strip()
        if not vlnv:
            continue
        record: dict[str, Any] = {
            "vlnv": vlnv,
            "maturity": entry.get("maturity"),
            "catalog_asset_path": entry.get("path"),
        }
        rel_path = entry.get("path")
        if rel_path:
            asset_file = catalog_dir / str(rel_path)
            if asset_file.is_file():
                try:
                    asset_parsed = _try_yaml_load(asset_file.read_text(encoding="utf-8"))
                except OSError:
                    asset_parsed = None
                if isinstance(asset_parsed, dict):
                    for key in ("id", "asset_type", "repository", "owner", "license", "compatibility", "evidence"):
                        if key in asset_parsed:
                            record[key] = asset_parsed[key]
        result[vlnv] = record
    return result


def strip_vlnv_constraint(dep: str) -> str:
    """Strip leading FuseSoC version operators like >=, ^, ~ from a depend entry."""
    cleaned = dep.strip()
    if "?" in cleaned:
        cleaned = cleaned.split("?", 1)[1].strip()
    return re.sub(r"^[~^>=<!\s]+", "", cleaned).strip("() ")


def split_vlnv(vlnv: str) -> tuple[str, str, str, str]:
    parts = strip_vlnv_constraint(vlnv).split(":")
    if len(parts) == 4:
        return parts[0], parts[1], parts[2], parts[3]
    if len(parts) == 3:
        return parts[0], parts[1], parts[2], ""
    raise ValueError(f"invalid VLNV (expected vendor:library:name[:version]): {vlnv!r}")


def vlnv_version_key(vlnv: str) -> tuple[tuple[int, int, str], ...]:
    """Numeric-aware SemVer sort key for VLNV version segment."""
    try:
        _, _, _, ver = split_vlnv(vlnv)
    except ValueError:
        return ()
    if not ver:
        return ()
    tokens = re.split(r"[.\-+]", ver)
    key: list[tuple[int, int, str]] = []
    for tok in tokens:
        if tok.isdigit():
            key.append((1, int(tok), ""))
        else:
            key.append((0, 0, tok))
    return tuple(key)


def vlnv_matches(query: str, candidate: str) -> bool:
    """Return True if candidate VLNV satisfies query (exact or wildcard/unversioned)."""
    qv, ql, qn, qver = split_vlnv(query)
    cv, cl, cn, cver = split_vlnv(candidate)
    if (qv, ql, qn) != (cv, cl, cn):
        return False
    if not qver or qver == "*":
        return True
    return qver == cver


def parse_core_file(path: Path) -> dict[str, Any] | None:
    """Parse a CAPI=2 .core file and extract VLNV, description, depends, targets."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    lines = raw.splitlines()
    if not lines or not lines[0].strip().startswith("CAPI=2"):
        return None
    body = "\n".join(lines[1:])

    parsed = _try_yaml_load(body)
    if isinstance(parsed, dict) and parsed.get("name"):
        depends: list[str] = []
        filesets = parsed.get("filesets") or {}
        if isinstance(filesets, dict):
            for fs in filesets.values():
                if isinstance(fs, dict):
                    for dep in fs.get("depend") or []:
                        if isinstance(dep, str):
                            depends.append(strip_vlnv_constraint(dep))
        targets = sorted(parsed["targets"].keys()) if isinstance(parsed.get("targets"), dict) else []
        desc = parsed.get("description", "")
        return {
            "vlnv": str(parsed["name"]).strip(),
            "description": " ".join(str(desc).split()),
            "depends": sorted(set(depends)),
            "targets": targets,
        }

    # Stdlib fallback when PyYAML is not installed.
    vlnv = None
    depends = []
    in_depend = False
    depend_indent = 0
    for line in lines[1:]:
        if vlnv is None:
            m = _VLNV_NAME_RE.match(line)
            if m:
                vlnv = m.group(1)
                continue
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if stripped.startswith("depend:"):
            inline = stripped[len("depend:"):].strip()
            if inline.startswith("[") and inline.endswith("]"):
                for item in _parse_inline_list(inline):
                    depends.append(strip_vlnv_constraint(item))
                in_depend = False
            else:
                in_depend = True
                depend_indent = indent
            continue
        if in_depend:
            if stripped and not stripped.startswith("#") and indent <= depend_indent:
                in_depend = False
            else:
                dm = _DEPEND_LINE_RE.match(line)
                if dm:
                    depends.append(strip_vlnv_constraint(dm.group(1)))
    if not vlnv:
        return None
    return {
        "vlnv": vlnv,
        "description": "",
        "depends": sorted(set(depends)),
        "targets": [],
    }


def _find_core_doc_entry(core_file: Path, repo_dir: Path) -> str | None:
    """Locate the closest component README.md for a .core file."""
    candidates = [core_file.parent / "README.md"]
    if core_file.parent.name.lower() in _CORE_SUBDIRS and core_file.parent.parent != repo_dir.parent:
        candidates.append(core_file.parent.parent / "README.md")
    for cand in candidates:
        if cand.is_file():
            try:
                return cand.relative_to(repo_dir).as_posix()
            except ValueError:
                continue
    return None


def scan_repo_cores(repo_dir: Path) -> list[dict[str, Any]]:
    """Walk a local repo directory and return metadata for all CAPI=2 .core files."""
    cores: list[dict[str, Any]] = []
    for root, dirs, files in os.walk(repo_dir):
        dirs[:] = sorted(d for d in dirs if d not in _IGNORED_DIRS)
        for fname in sorted(files):
            if not fname.endswith(".core"):
                continue
            full = Path(root) / fname
            info = parse_core_file(full)
            if info is None:
                continue
            rel_core = full.relative_to(repo_dir).as_posix()
            info["core_path"] = rel_core
            doc_rel = _find_core_doc_entry(full, repo_dir)
            if doc_rel:
                info["doc_entry"] = doc_rel
            cores.append(info)
    cores.sort(key=lambda item: (split_vlnv(item["vlnv"])[:3], vlnv_version_key(item["vlnv"]), item["core_path"]))
    return cores


def git_repo_state(repo_dir: Path) -> dict[str, Any]:
    """Return commit SHA, branch, and dirty flag for a local git checkout."""
    try:
        has_git = (repo_dir / ".git").exists()
    except OSError:
        return {"commit": None, "branch": None, "dirty": None}
    if not has_git:
        return {"commit": None, "branch": None, "dirty": None}

    def _git(*args: str) -> str | None:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else None

    commit = _git("rev-parse", "HEAD")
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    status = _git("status", "--porcelain")
    return {
        "commit": commit,
        "branch": branch,
        "dirty": bool(status) if status is not None else None,
    }


def find_repo_entry_by_id(repo_id: str, registry: dict[str, Any]) -> dict[str, Any] | None:
    for entry in registry.get("repositories", []):
        if entry.get("id") == repo_id:
            return entry
    return None


def match_repo_entry(vlnv: str, registry: dict[str, Any]) -> dict[str, Any] | None:
    """Find the repository entry in repos.yaml whose prefix matches the given VLNV."""
    cleaned = strip_vlnv_constraint(vlnv)
    best: tuple[int, dict[str, Any]] | None = None
    for entry in registry.get("repositories", []):
        for prefix in entry.get("prefixes", []):
            if cleaned.startswith(prefix):
                if best is None or len(prefix) > best[0]:
                    best = (len(prefix), entry)
    return best[1] if best is not None else None


def default_repos_roots(explicit: str | None = None) -> list[Path]:
    """Ordered candidate directories where sibling repos may live."""
    roots: list[Path] = []
    if explicit:
        candidate = Path(explicit).expanduser().resolve()
        return [candidate] if candidate.is_dir() else []
    env_root = os.environ.get("AIX_REPOS_ROOT")
    if env_root:
        for chunk in env_root.split(os.pathsep):
            if chunk.strip():
                roots.append(Path(chunk.strip()).expanduser().resolve())
    roots.append(CATALOG_ROOT.parent)
    cwd = Path.cwd().resolve()
    roots.append(cwd)
    roots.append(cwd.parent)
    # Deduplicate preserving order
    seen: set[Path] = set()
    unique: list[Path] = []
    for r in roots:
        try:
            is_dir = r.is_dir()
        except OSError:
            continue
        if r not in seen and is_dir:
            seen.add(r)
            unique.append(r)
    return unique
