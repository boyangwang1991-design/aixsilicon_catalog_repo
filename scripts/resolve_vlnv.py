#!/usr/bin/env python3
"""Resolve AIXSILICON VLNV references across sibling repos or GitHub catalog.

Local-first resolution order:
  1. Explicit --repos-root / AIX_REPOS_ROOT / sibling directory (..)
  2. Central catalog repos.yaml (optional --fetch to shallow-clone on demand)

Usage:
    python scripts/resolve_vlnv.py aixsilicon:vip:axi4:1.0.0
    python scripts/resolve_vlnv.py aixsilicon:vip:axi4 --json
    python scripts/resolve_vlnv.py --from-core path/to/my_ip.core --emit-fusesoc-conf fusesoc.conf
    python scripts/resolve_vlnv.py aixsilicon:vip:axi4:1.0.0 --emit-lock deps.lock.yaml
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from catalog_lib import (
    DEFAULT_REPOS_YAML,
    default_repos_roots,
    git_repo_state,
    load_repos_registry,
    match_repo_entry,
    parse_core_file,
    scan_repo_cores,
    vlnv_matches,
)


def _find_local_repo(repo_name: str, roots: list[Path]) -> Path | None:
    for root in roots:
        candidate = root / repo_name
        if candidate.is_dir():
            return candidate
    return None


def _clone_repo(url: str, dest: Path, branch: str | None = None) -> tuple[bool, str]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["git", "clone", "--depth", "1"]
    if branch:
        cmd.extend(["--branch", branch])
    cmd.extend([url, str(dest)])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return False, (proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}")
    return True, ""


def resolve_one(
    query: str,
    registry: dict[str, Any],
    roots: list[Path],
    *,
    fetch: bool = False,
    fetch_dir: Path | None = None,
    use_ssh: bool = False,
) -> dict[str, Any]:
    entry = match_repo_entry(query, registry)
    if entry is None:
        return {
            "query": query,
            "status": "unknown_prefix",
            "access": "read-only",
            "detail": f"no repository prefix in repos.yaml matches {query!r}",
        }

    repo_name = entry["repo"]
    repo_url = entry["ssh_url"] if (use_ssh and entry.get("ssh_url")) else entry["url"]
    local_dir = _find_local_repo(repo_name, roots)

    if local_dir is None and fetch:
        target_parent = fetch_dir or (roots[0] if roots else Path.cwd().parent)
        target_dir = target_parent / repo_name
        ok, err = _clone_repo(repo_url, target_dir, entry.get("default_branch"))
        if not ok:
            return {
                "query": query,
                "status": "fetch_failed",
                "repo_id": entry["id"],
                "repo": repo_name,
                "url": repo_url,
                "access": "read-only",
                "detail": err,
            }
        local_dir = target_dir

    if local_dir is None:
        return {
            "query": query,
            "status": "remote_only",
            "repo_id": entry["id"],
            "repo": repo_name,
            "url": repo_url,
            "default_branch": entry.get("default_branch", "main"),
            "visibility": entry.get("visibility", "public"),
            "doc_entry": entry.get("doc_entry", "README.md"),
            "access": "read-only",
            "hint": f"git clone --depth 1 {repo_url} ../{repo_name}",
        }

    state = git_repo_state(local_dir)
    cores = scan_repo_cores(local_dir)
    matched = [c for c in cores if vlnv_matches(query, c["vlnv"])]

    if not matched:
        return {
            "query": query,
            "status": "core_not_found_in_local_repo",
            "repo_id": entry["id"],
            "repo": repo_name,
            "url": repo_url,
            "local_path": str(local_dir),
            "commit": state["commit"],
            "branch": state["branch"],
            "dirty": state["dirty"],
            "available_vlnvs": [c["vlnv"] for c in cores],
            "access": "read-only",
        }

    chosen = matched[-1]
    core_abs = local_dir / chosen["core_path"]
    doc_rel = chosen.get("doc_entry") or entry.get("doc_entry", "README.md")
    doc_abs = local_dir / doc_rel
    return {
        "query": query,
        "status": "resolved_local",
        "vlnv": chosen["vlnv"],
        "repo_id": entry["id"],
        "repo": repo_name,
        "url": repo_url,
        "local_path": str(local_dir),
        "core_path": chosen["core_path"],
        "core_abs_path": str(core_abs),
        "core_dir": str(core_abs.parent),
        "doc_path": str(doc_abs) if doc_abs.is_file() else None,
        "description": chosen.get("description", ""),
        "depends": chosen.get("depends", []),
        "targets": chosen.get("targets", []),
        "commit": state["commit"],
        "branch": state["branch"],
        "dirty": state["dirty"],
        "access": "read-only",
    }


def emit_fusesoc_conf(results: list[dict[str, Any]], out_path: Path) -> None:
    """Generate a local fusesoc.conf referencing resolved sibling or remote repos."""
    lines = [
        "# Generated by aixsilicon_catalog_repo/scripts/resolve_vlnv.py",
        "# Do not commit local absolute paths to version control.",
        "",
    ]
    seen_ids: set[str] = set()
    for item in results:
        repo_id = item.get("repo_id")
        if not repo_id or repo_id in seen_ids:
            continue
        seen_ids.add(repo_id)
        lib_name = f"aixsilicon-{repo_id}" if not repo_id.startswith("aixsilicon") else repo_id
        if item.get("local_path"):
            lines.extend(
                [
                    f"[library.{lib_name}]",
                    f"location = {Path(item['local_path']).as_posix()}",
                    "sync-type = local",
                    "auto-sync = false",
                    "",
                ]
            )
        elif item.get("url"):
            lines.extend(
                [
                    f"[library.{lib_name}]",
                    f"location = fusesoc_libraries/{item['repo']}",
                    f"sync-uri = {item['url']}",
                    "sync-type = git",
                    f"sync-branch = {item.get('default_branch', 'main')}",
                    "auto-sync = false",
                    "",
                ]
            )
    out_path.write_text("\n".join(lines), encoding="utf-8")


def emit_lockfile(results: list[dict[str, Any]], out_path: Path) -> None:
    """Write a lightweight per-project dependency lock recording upstream SHAs."""
    lines = [
        "# Lightweight upstream VLNV lockfile (generated by resolve_vlnv.py)",
        "schema_version: aix.deps-lock/v1",
        f"generated_at: '{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}'",
        "dependencies:",
    ]
    for item in results:
        vlnv = item.get("vlnv") or item.get("query")
        lines.append(f"  - vlnv: {vlnv}")
        lines.append(f"    status: {item.get('status')}")
        if item.get("repo_id"):
            lines.append(f"    repo_id: {item['repo_id']}")
        if item.get("url"):
            lines.append(f"    url: {item['url']}")
        if item.get("core_path"):
            lines.append(f"    core_path: {item['core_path']}")
        if item.get("commit"):
            lines.append(f"    commit: {item['commit']}")
        if item.get("dirty") is not None:
            lines.append(f"    dirty: {'true' if item['dirty'] else 'false'}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve AIXSILICON VLNVs (local-first + catalog fallback).")
    parser.add_argument("vlnvs", nargs="*", help="VLNV(s) to resolve, e.g. aixsilicon:vip:axi4:1.0.0")
    parser.add_argument("--from-core", default=None, help="Extract depend VLNVs from a CAPI=2 .core file")
    parser.add_argument("--repos-yaml", default=str(DEFAULT_REPOS_YAML), help="Path to repos.yaml")
    parser.add_argument("--repos-root", default=None, help="Directory containing sibling repos")
    parser.add_argument("--fetch", action="store_true", help="Shallow-clone missing repos from GitHub")
    parser.add_argument("--fetch-dir", default=None, help="Target parent dir for --fetch (default: first repos root)")
    parser.add_argument("--ssh", action="store_true", help="Use SSH URLs instead of HTTPS when cloning")
    parser.add_argument("--emit-fusesoc-conf", default=None, help="Write local fusesoc.conf to this path")
    parser.add_argument("--emit-lock", default=None, help="Write lightweight deps.lock.yaml to this path")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    args = parser.parse_args(argv)

    queries = list(args.vlnvs)
    if args.from_core:
        core_info = parse_core_file(Path(args.from_core))
        if core_info is None:
            print(f"error: failed to parse CAPI=2 core file: {args.from_core}", file=sys.stderr)
            return 2
        queries.extend(core_info.get("depends", []))

    if not queries:
        parser.error("provide at least one VLNV or --from-core <file>")

    registry = load_repos_registry(Path(args.repos_yaml))
    roots = default_repos_roots(args.repos_root)
    fetch_dir = Path(args.fetch_dir).expanduser().resolve() if args.fetch_dir else None

    results = [
        resolve_one(q, registry, roots, fetch=args.fetch, fetch_dir=fetch_dir, use_ssh=args.ssh)
        for q in dict.fromkeys(queries)
    ]

    if args.emit_fusesoc_conf:
        emit_fusesoc_conf(results, Path(args.emit_fusesoc_conf))
    if args.emit_lock:
        emit_lockfile(results, Path(args.emit_lock))

    if args.json:
        print(json.dumps({"results": results}, indent=2, ensure_ascii=False))
    else:
        for item in results:
            status = item["status"]
            if status == "resolved_local":
                sha = (item["commit"] or "no-git")[:10]
                dirty = " [dirty]" if item.get("dirty") else ""
                print(f"OK      {item['vlnv']} -> {item['core_dir']} ({sha}{dirty}, read-only)")
            elif status == "remote_only":
                print(f"REMOTE  {item['query']} -> {item['url']} (not local; hint: {item['hint']})")
            else:
                print(f"FAIL    {item['query']} -> {status}: {item.get('detail', item.get('available_vlnvs', ''))}")

    unresolved = [r for r in results if r["status"] not in {"resolved_local", "remote_only"}]
    return 1 if unresolved else 0


if __name__ == "__main__":
    sys.exit(main())
