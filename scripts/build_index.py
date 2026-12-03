#!/usr/bin/env python3
"""Scan locally available AIXSILICON sibling repositories and build index.json.

Usage:
    python scripts/build_index.py
    python scripts/build_index.py --repos-root .. --output index.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from catalog_lib import (
    DEFAULT_INDEX_JSON,
    DEFAULT_REPOS_YAML,
    default_repos_roots,
    git_repo_state,
    load_repos_registry,
    scan_repo_cores,
)


def find_local_repo(repo_name: str, roots: list[Path]) -> Path | None:
    for root in roots:
        candidate = root / repo_name
        if candidate.is_dir():
            return candidate
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build VLNV index.json from local sibling repos.")
    parser.add_argument("--repos-yaml", default=str(DEFAULT_REPOS_YAML), help="Path to repos.yaml")
    parser.add_argument("--repos-root", default=None, help="Directory containing sibling repos")
    parser.add_argument("--output", default=str(DEFAULT_INDEX_JSON), help="Output index.json path")
    parser.add_argument(
        "--include-private",
        action="store_true",
        help="Also scan private repos (off by default to avoid leaking private paths into public index.json)",
    )
    args = parser.parse_args(argv)

    registry = load_repos_registry(Path(args.repos_yaml))
    roots = default_repos_roots(args.repos_root)

    scanned_repos: list[dict[str, object]] = []
    cores_index: list[dict[str, object]] = []

    for entry in registry.get("repositories", []):
        repo_id = entry["id"]
        repo_name = entry["repo"]
        visibility = entry.get("visibility", "public")
        if visibility != "public" and not args.include_private:
            continue
        local_dir = find_local_repo(repo_name, roots)
        if local_dir is None:
            scanned_repos.append(
                {
                    "id": repo_id,
                    "repo": repo_name,
                    "url": entry["url"],
                    "visibility": entry.get("visibility", "public"),
                    "local_found": False,
                    "cores_count": 0,
                }
            )
            continue

        state = git_repo_state(local_dir)
        cores = scan_repo_cores(local_dir)
        scanned_repos.append(
            {
                "id": repo_id,
                "repo": repo_name,
                "url": entry["url"],
                "visibility": entry.get("visibility", "public"),
                "local_found": True,
                "commit": state["commit"],
                "branch": state["branch"],
                "dirty": state["dirty"],
                "cores_count": len(cores),
            }
        )
        for core in cores:
            cores_index.append(
                {
                    "vlnv": core["vlnv"],
                    "repo_id": repo_id,
                    "repo": repo_name,
                    "url": entry["url"],
                    "core_path": core["core_path"],
                    "doc_entry": core.get("doc_entry") or entry.get("doc_entry", "README.md"),
                    "description": core.get("description", ""),
                    "depends": core.get("depends", []),
                    "targets": core.get("targets", []),
                    "commit": state["commit"],
                }
            )

    payload = {
        "schema_version": "aix.catalog-index/v1",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repositories": scanned_repos,
        "cores": cores_index,
    }
    out_path = Path(args.output)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    found_count = sum(1 for r in scanned_repos if r["local_found"])
    print(f"build_index: scanned {found_count}/{len(scanned_repos)} local repo(s), indexed {len(cores_index)} core(s) -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
