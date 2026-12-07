#!/usr/bin/env python3
"""Resolve AIXSILICON VLNV references with Catalog-first lookup.

Catalog-first resolution order:
  1. Central catalog index.json (+ catalog/index.yaml asset metadata) to locate
     the authoritative repo & core_path (handles shared prefixes such as
     aixsilicon:ip:* across multiple suite repos).
  2. Map the resolved repo to a local sibling checkout (--repos-root /
     AIX_REPOS_ROOT / catalog parent) as read-only, or return remote_only
     (optional --fetch to shallow-clone on demand).
  3. Fallback only when the VLNV is not yet in index.json: check repos.yaml
     prefix-matched repo and then other locally checked-out registered repos.

Usage:
    python scripts/resolve_vlnv.py aixsilicon:vip:axi4:1.0.0
    python scripts/resolve_vlnv.py aixsilicon:ip:crypto_aes --json
    python scripts/resolve_vlnv.py --from-core path/to/my_ip.core --recursive --emit-fusesoc-conf fusesoc.local.conf
    python scripts/resolve_vlnv.py aixsilicon:vip:axi4:1.0.0 --emit-lock deps.lock.yaml
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from catalog_lib import (
    DEFAULT_CATALOG_DIR,
    DEFAULT_INDEX_JSON,
    DEFAULT_REPOS_YAML,
    default_repos_roots,
    find_repo_entry_by_id,
    git_repo_state,
    load_index_json,
    load_published_assets,
    load_repos_registry,
    match_repo_entry,
    parse_core_file,
    scan_repo_cores,
    vlnv_matches,
    vlnv_version_key,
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


def _pick_latest(matches: list[dict[str, Any]]) -> dict[str, Any]:
    return sorted(
        matches,
        key=lambda c: (vlnv_version_key(c.get("vlnv", "")), c.get("core_path", "")),
    )[-1]


def _attach_published_asset(
    result: dict[str, Any],
    published_assets: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    vlnv = result.get("vlnv") or result.get("query")
    if vlnv and vlnv in published_assets:
        result["catalog_asset"] = published_assets[vlnv]
    return result


def _git_subpath_dirty(repo_dir: Path, rel_subpath: str) -> bool | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "status", "--porcelain", "--", rel_subpath],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return bool(proc.stdout.strip())
    except OSError:
        return None


def _build_local_result(
    query: str,
    chosen: dict[str, Any],
    entry: dict[str, Any],
    repo_url: str,
    local_dir: Path,
    *,
    source: str,
    published_assets: dict[str, dict[str, Any]],
    stale_index_hint: str | None = None,
) -> dict[str, Any]:
    state = git_repo_state(local_dir)
    core_abs = local_dir / chosen["core_path"]
    asset_rel_dir = Path(chosen["core_path"]).parent.as_posix()
    asset_dirty = _git_subpath_dirty(local_dir, asset_rel_dir) if state["commit"] else None
    doc_rel = chosen.get("doc_entry") or entry.get("doc_entry", "README.md")
    doc_abs = local_dir / doc_rel
    result: dict[str, Any] = {
        "query": query,
        "status": "resolved_local",
        "source": source,
        "vlnv": chosen["vlnv"],
        "repo_id": entry["id"],
        "repo": entry["repo"],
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
        "repo_dirty": state["dirty"],
        "asset_path_dirty": asset_dirty,
        "access": "read-only",
    }
    if stale_index_hint:
        result["hint"] = stale_index_hint
    return _attach_published_asset(result, published_assets)


def _resolve_via_index(
    query: str,
    index_data: dict[str, Any],
    registry: dict[str, Any],
    roots: list[Path],
    published_assets: dict[str, dict[str, Any]],
    *,
    fetch: bool,
    fetch_dir: Path | None,
    use_ssh: bool,
) -> dict[str, Any] | None:
    cores = index_data.get("cores") or []
    matched = [c for c in cores if isinstance(c, dict) and c.get("vlnv") and vlnv_matches(query, c["vlnv"])]
    if not matched:
        return None

    chosen = _pick_latest(matched)
    entry = find_repo_entry_by_id(chosen.get("repo_id", ""), registry) or {
        "id": chosen.get("repo_id", chosen.get("repo", "unknown")),
        "repo": chosen["repo"],
        "url": chosen.get("url", ""),
        "default_branch": "main",
        "visibility": "public",
        "doc_entry": "README.md",
    }
    repo_name = entry["repo"]
    repo_url = entry["ssh_url"] if (use_ssh and entry.get("ssh_url")) else (entry.get("url") or chosen.get("url", ""))
    local_dir = _find_local_repo(repo_name, roots)

    if local_dir is None and fetch and repo_url:
        target_parent = fetch_dir or (roots[0] if roots else Path.cwd().parent)
        target_dir = target_parent / repo_name
        ok, err = _clone_repo(repo_url, target_dir, entry.get("default_branch"))
        if not ok:
            return _attach_published_asset(
                {
                    "query": query,
                    "status": "fetch_failed",
                    "source": "catalog_index",
                    "vlnv": chosen["vlnv"],
                    "repo_id": entry["id"],
                    "repo": repo_name,
                    "url": repo_url,
                    "access": "read-only",
                    "detail": err,
                },
                published_assets,
            )
        local_dir = target_dir

    if local_dir is None:
        return _attach_published_asset(
            {
                "query": query,
                "status": "remote_only",
                "source": "catalog_index",
                "vlnv": chosen["vlnv"],
                "repo_id": entry["id"],
                "repo": repo_name,
                "url": repo_url,
                "core_path": chosen.get("core_path"),
                "doc_entry": chosen.get("doc_entry") or entry.get("doc_entry", "README.md"),
                "description": chosen.get("description", ""),
                "depends": chosen.get("depends", []),
                "targets": chosen.get("targets", []),
                "catalog_commit": chosen.get("commit"),
                "default_branch": entry.get("default_branch", "main"),
                "visibility": entry.get("visibility", "public"),
                "access": "read-only",
                "hint": f"git clone --depth 1 {repo_url} ../{repo_name}",
            },
            published_assets,
        )

    # Verify the indexed core_path exists locally; if moved/updated locally, rescan that repo.
    core_abs = local_dir / chosen["core_path"]
    if core_abs.is_file():
        live_info = parse_core_file(core_abs)
        merged = dict(chosen)
        if live_info:
            merged["description"] = live_info.get("description", merged.get("description", ""))
            merged["depends"] = live_info.get("depends", merged.get("depends", []))
            merged["targets"] = live_info.get("targets", merged.get("targets", []))
        return _build_local_result(
            query,
            merged,
            entry,
            repo_url,
            local_dir,
            source="catalog_index",
            published_assets=published_assets,
        )

    # Core path moved locally; rescan the indexed repo once.
    local_cores = scan_repo_cores(local_dir)
    live_matches = [c for c in local_cores if vlnv_matches(query, c["vlnv"])]
    if live_matches:
        return _build_local_result(
            query,
            _pick_latest(live_matches),
            entry,
            repo_url,
            local_dir,
            source="catalog_index_rescanned",
            published_assets=published_assets,
            stale_index_hint="Local core path changed; run build-index to refresh catalog index.json.",
        )

    return None


def resolve_one(
    query: str,
    registry: dict[str, Any],
    roots: list[Path],
    *,
    index_data: dict[str, Any] | None = None,
    published_assets: dict[str, dict[str, Any]] | None = None,
    fetch: bool = False,
    fetch_dir: Path | None = None,
    use_ssh: bool = False,
) -> dict[str, Any]:
    assets = published_assets or {}

    # 1. Catalog-first: query index.json before scanning local filesystem.
    if index_data is not None:
        indexed_result = _resolve_via_index(
            query,
            index_data,
            registry,
            roots,
            assets,
            fetch=fetch,
            fetch_dir=fetch_dir,
            use_ssh=use_ssh,
        )
        if indexed_result is not None:
            return indexed_result

    # 2. Fallback: prefix-matched repo in repos.yaml.
    entry = match_repo_entry(query, registry)
    checked_repo_ids: set[str] = set()
    if entry is not None:
        checked_repo_ids.add(entry["id"])
        repo_name = entry["repo"]
        repo_url = entry["ssh_url"] if (use_ssh and entry.get("ssh_url")) else entry["url"]
        local_dir = _find_local_repo(repo_name, roots)
        if local_dir is not None:
            cores = scan_repo_cores(local_dir)
            matched = [c for c in cores if vlnv_matches(query, c["vlnv"])]
            if matched:
                return _build_local_result(
                    query,
                    _pick_latest(matched),
                    entry,
                    repo_url,
                    local_dir,
                    source="local_fallback",
                    published_assets=assets,
                    stale_index_hint="Not in catalog index.json; run build-index to refresh.",
                )

    # 3. Fallback: scan remaining locally checked-out registered repos (handles shared prefixes).
    for cand_entry in registry.get("repositories", []):
        if cand_entry["id"] in checked_repo_ids:
            continue
        cand_dir = _find_local_repo(cand_entry["repo"], roots)
        if cand_dir is None:
            continue
        cores = scan_repo_cores(cand_dir)
        matched = [c for c in cores if vlnv_matches(query, c["vlnv"])]
        if matched:
            cand_url = cand_entry["ssh_url"] if (use_ssh and cand_entry.get("ssh_url")) else cand_entry["url"]
            return _build_local_result(
                query,
                _pick_latest(matched),
                cand_entry,
                cand_url,
                cand_dir,
                source="local_scan_fallback",
                published_assets=assets,
                stale_index_hint="Not in catalog index.json; run build-index to refresh.",
            )

    # 4. If prefix matched a repo that isn't local yet, offer remote_only or --fetch.
    if entry is not None:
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
                    "source": "repos_yaml_fallback",
                    "repo_id": entry["id"],
                    "repo": repo_name,
                    "url": repo_url,
                    "access": "read-only",
                    "detail": err,
                }
            local_dir = target_dir
            cores = scan_repo_cores(local_dir)
            matched = [c for c in cores if vlnv_matches(query, c["vlnv"])]
            if matched:
                return _build_local_result(
                    query,
                    _pick_latest(matched),
                    entry,
                    repo_url,
                    local_dir,
                    source="fetched_fallback",
                    published_assets=assets,
                )
        if local_dir is None:
            return _attach_published_asset(
                {
                    "query": query,
                    "status": "remote_only",
                    "source": "repos_yaml_fallback",
                    "repo_id": entry["id"],
                    "repo": repo_name,
                    "url": repo_url,
                    "default_branch": entry.get("default_branch", "main"),
                    "visibility": entry.get("visibility", "public"),
                    "doc_entry": entry.get("doc_entry", "README.md"),
                    "access": "read-only",
                    "hint": f"git clone --depth 1 {repo_url} ../{repo_name}",
                },
                assets,
            )

        state = git_repo_state(local_dir)
        return {
            "query": query,
            "status": "core_not_found_in_local_repo",
            "source": "repos_yaml_fallback",
            "repo_id": entry["id"],
            "repo": repo_name,
            "url": repo_url,
            "local_path": str(local_dir),
            "commit": state["commit"],
            "branch": state["branch"],
            "dirty": state["dirty"],
            "access": "read-only",
            "detail": f"VLNV {query!r} not found in catalog index.json or any local registered repository.",
        }

    return {
        "query": query,
        "status": "unknown_prefix",
        "source": "none",
        "access": "read-only",
        "detail": f"VLNV {query!r} not found in catalog index.json and no prefix in repos.yaml matches.",
    }


def resolve_all(
    queries: list[str],
    registry: dict[str, Any],
    roots: list[Path],
    *,
    index_data: dict[str, Any] | None,
    published_assets: dict[str, dict[str, Any]],
    fetch: bool,
    fetch_dir: Path | None,
    use_ssh: bool,
    recursive: bool,
) -> list[dict[str, Any]]:
    queue: deque[str] = deque(dict.fromkeys(queries))
    seen: set[str] = set()
    results: list[dict[str, Any]] = []

    while queue:
        q = queue.popleft()
        if q in seen:
            continue
        seen.add(q)
        item = resolve_one(
            q,
            registry,
            roots,
            index_data=index_data,
            published_assets=published_assets,
            fetch=fetch,
            fetch_dir=fetch_dir,
            use_ssh=use_ssh,
        )
        results.append(item)
        if item.get("vlnv"):
            seen.add(item["vlnv"])
        if recursive:
            for dep in item.get("depends") or []:
                if dep not in seen:
                    queue.append(dep)
    return results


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
        if item.get("source"):
            lines.append(f"    source: {item['source']}")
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
        if item.get("repo_dirty") is not None:
            lines.append(f"    repo_dirty: {'true' if item['repo_dirty'] else 'false'}")
        if item.get("asset_path_dirty") is not None:
            lines.append(f"    asset_path_dirty: {'true' if item['asset_path_dirty'] else 'false'}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve AIXSILICON VLNVs (Catalog-first + local read-only mapping).")
    parser.add_argument("vlnvs", nargs="*", help="VLNV(s) to resolve, e.g. aixsilicon:vip:axi4:1.0.0")
    parser.add_argument("--from-core", default=None, help="Extract depend VLNVs from a CAPI=2 .core file")
    parser.add_argument("--recursive", action="store_true", help="Recursively resolve transitive depends")
    parser.add_argument("--repos-yaml", default=str(DEFAULT_REPOS_YAML), help="Path to repos.yaml")
    parser.add_argument("--index-json", default=str(DEFAULT_INDEX_JSON), help="Path to catalog index.json")
    parser.add_argument("--no-index", action="store_true", help="Skip index.json and scan local repos directly")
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
    index_data = None if args.no_index else load_index_json(Path(args.index_json))
    published_assets = load_published_assets(DEFAULT_CATALOG_DIR)
    roots = default_repos_roots(args.repos_root)
    fetch_dir = Path(args.fetch_dir).expanduser().resolve() if args.fetch_dir else None

    results = resolve_all(
        queries,
        registry,
        roots,
        index_data=index_data,
        published_assets=published_assets,
        fetch=args.fetch,
        fetch_dir=fetch_dir,
        use_ssh=args.ssh,
        recursive=args.recursive,
    )

    if args.emit_fusesoc_conf:
        emit_fusesoc_conf(results, Path(args.emit_fusesoc_conf))
    if args.emit_lock:
        emit_lockfile(results, Path(args.emit_lock))

    if args.json:
        print(json.dumps({"results": results}, indent=2, ensure_ascii=False))
    else:
        for item in results:
            status = item["status"]
            src = item.get("source", "")
            if status == "resolved_local":
                sha = (item["commit"] or "no-git")[:10]
                dirty = " [dirty]" if item.get("dirty") else ""
                print(f"OK      {item['vlnv']} -> {item['core_dir']} ({sha}{dirty}, {src}, read-only)")
            elif status == "remote_only":
                print(f"REMOTE  {item.get('vlnv', item['query'])} -> {item['url']} ({src}; hint: {item['hint']})")
            else:
                print(f"FAIL    {item['query']} -> {status}: {item.get('detail', '')}")

    unresolved = [r for r in results if r["status"] not in {"resolved_local", "remote_only"}]
    return 1 if unresolved else 0


if __name__ == "__main__":
    sys.exit(main())
