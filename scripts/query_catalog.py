#!/usr/bin/env python3
"""Query and audit the AIXSILICON Catalog (search / list / doctor).

Zero third-party dependencies (Python 3.11+ stdlib only).

Usage:
    python scripts/query_catalog.py search axi4 --json
    python scripts/query_catalog.py list --repo xuanwu-crypto
    python scripts/query_catalog.py doctor --repos-root ..
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from catalog_lib import (
    DEFAULT_CATALOG_DIR,
    DEFAULT_INDEX_JSON,
    DEFAULT_REPOS_YAML,
    default_repos_roots,
    git_repo_state,
    load_index_json,
    load_published_assets,
    load_repos_registry,
    scan_repo_cores,
)


def _cmd_search_or_list(args: argparse.Namespace) -> int:
    index_data = load_index_json(Path(args.index_json))
    if index_data is None:
        print(
            f"ERROR: catalog index not found at {args.index_json}. Run build_index.py first.",
            file=sys.stderr,
        )
        return 2

    published = load_published_assets(DEFAULT_CATALOG_DIR)
    keyword = (getattr(args, "keyword", None) or "").strip().lower()
    repo_filter = (args.repo or "").strip().lower()
    lib_filter = (args.lib or "").strip().lower()

    matched: list[dict[str, Any]] = []
    for core in index_data.get("cores", []):
        vlnv = str(core.get("vlnv", ""))
        repo_id = str(core.get("repo_id", ""))
        repo_name = str(core.get("repo", ""))
        desc = str(core.get("description", ""))
        parts = vlnv.split(":")
        lib_name = parts[1].lower() if len(parts) >= 2 else ""

        if repo_filter and repo_filter not in {repo_id.lower(), repo_name.lower()}:
            continue
        if lib_filter and lib_name != lib_filter:
            continue
        if keyword:
            haystack = " ".join([vlnv, repo_id, repo_name, desc, str(core.get("core_path", ""))]).lower()
            if keyword not in haystack:
                continue

        entry = dict(core)
        if vlnv in published:
            entry["catalog_asset"] = published[vlnv]
        matched.append(entry)

    if args.json:
        print(
            json.dumps(
                {
                    "generated_at": index_data.get("generated_at"),
                    "count": len(matched),
                    "cores": matched,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(f"Catalog index ({index_data.get('generated_at', 'unknown')}): {len(matched)} match(es)")
        for item in matched:
            maturity = ""
            if "catalog_asset" in item and item["catalog_asset"].get("maturity"):
                maturity = f" [{item['catalog_asset']['maturity']}]"
            desc = f" — {item['description']}" if item.get("description") else ""
            print(f"  {item['vlnv']}{maturity} ({item['repo']} :: {item['core_path']}){desc}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    registry = load_repos_registry(Path(args.repos_yaml))
    index_data = load_index_json(Path(args.index_json))
    roots = default_repos_roots(args.repos_root)
    primary_root = roots[0] if roots else Path.cwd().resolve()

    registered_names = {entry["repo"] for entry in registry.get("repositories", [])}
    indexed_by_repo = {
        r["repo"]: r for r in (index_data.get("repositories", []) if index_data else []) if isinstance(r, dict)
    }

    repo_reports: list[dict[str, Any]] = []
    stale_repos: list[str] = []
    dirty_repos: list[str] = []

    for entry in registry.get("repositories", []):
        repo_name = entry["repo"]
        local_dir = None
        for root in roots:
            cand = root / repo_name
            if cand.is_dir():
                local_dir = cand
                break
        if local_dir is None:
            repo_reports.append(
                {
                    "id": entry["id"],
                    "repo": repo_name,
                    "visibility": entry.get("visibility", "public"),
                    "status": entry.get("status", "active"),
                    "local_found": False,
                }
            )
            continue

        state = git_repo_state(local_dir)
        idx = indexed_by_repo.get(repo_name)
        idx_commit = idx.get("commit") if idx else None
        is_stale = (
            entry.get("visibility", "public") == "public"
            and entry.get("status", "active") != "archived"
            and (idx is None or not idx.get("local_found") or idx_commit != state["commit"])
        )
        if is_stale:
            stale_repos.append(repo_name)
        if state.get("dirty"):
            dirty_repos.append(repo_name)

        repo_reports.append(
            {
                "id": entry["id"],
                "repo": repo_name,
                "visibility": entry.get("visibility", "public"),
                "status": entry.get("status", "active"),
                "local_found": True,
                "branch": state["branch"],
                "commit": state["commit"],
                "dirty": state["dirty"],
                "indexed_commit": idx_commit,
                "index_stale": is_stale,
            }
        )

    # Detect unregistered local git repos that contain .core files
    unregistered_with_cores: list[dict[str, Any]] = []
    if primary_root.is_dir():
        for child in sorted(primary_root.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            if child.name in registered_names or child.name == "aixsilicon_catalog_repo":
                continue
            if not (child / ".git").exists():
                continue
            cores = scan_repo_cores(child)
            if cores:
                unregistered_with_cores.append(
                    {
                        "repo": child.name,
                        "cores_count": len(cores),
                        "sample_vlnv": cores[0]["vlnv"],
                    }
                )

    report = {
        "repos_root": str(primary_root),
        "index_present": index_data is not None,
        "index_generated_at": index_data.get("generated_at") if index_data else None,
        "indexed_cores_count": len(index_data.get("cores", [])) if index_data else 0,
        "stale_repos": stale_repos,
        "dirty_repos": dirty_repos,
        "unregistered_repos_with_cores": unregistered_with_cores,
        "repositories": repo_reports,
    }

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"Workspace root: {report['repos_root']}")
        print(
            f"Catalog index:  {'present' if report['index_present'] else 'MISSING'} "
            f"({report['indexed_cores_count']} cores, generated {report['index_generated_at']})"
        )
        print(f"Stale in index: {len(stale_repos)} {stale_repos if stale_repos else ''}")
        print(f"Dirty repos:    {len(dirty_repos)} {dirty_repos if dirty_repos else ''}")
        if unregistered_with_cores:
            print("Unregistered local repos with .core files:")
            for u in unregistered_with_cores:
                print(f"  - {u['repo']} ({u['cores_count']} cores, sample: {u['sample_vlnv']})")
        else:
            print("Unregistered local repos with .core files: 0")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Query and audit the AIXSILICON Catalog.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_search = sub.add_parser("search", help="Search VLNVs in catalog index.json")
    p_search.add_argument("keyword", help="Case-insensitive keyword to match VLNV/repo/description")
    p_search.add_argument("--repo", default=None, help="Filter by repo id or repo name")
    p_search.add_argument("--lib", default=None, help="Filter by VLNV library segment (e.g. vip, cbb, ip)")
    p_search.add_argument("--index-json", default=str(DEFAULT_INDEX_JSON))
    p_search.add_argument("--json", action="store_true")

    p_list = sub.add_parser("list", help="List VLNVs in catalog index.json")
    p_list.add_argument("--repo", default=None, help="Filter by repo id or repo name")
    p_list.add_argument("--lib", default=None, help="Filter by VLNV library segment (e.g. vip, cbb, ip)")
    p_list.add_argument("--index-json", default=str(DEFAULT_INDEX_JSON))
    p_list.add_argument("--json", action="store_true")

    p_doc = sub.add_parser("doctor", help="Audit workspace repos vs repos.yaml and index.json")
    p_doc.add_argument("--repos-yaml", default=str(DEFAULT_REPOS_YAML))
    p_doc.add_argument("--index-json", default=str(DEFAULT_INDEX_JSON))
    p_doc.add_argument("--repos-root", default=None)
    p_doc.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.command in {"search", "list"}:
        return _cmd_search_or_list(args)
    return _cmd_doctor(args)


if __name__ == "__main__":
    sys.exit(main())
