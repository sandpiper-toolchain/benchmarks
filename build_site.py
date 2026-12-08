#!/usr/bin/env python
"""
Build the sandpiper benchmarks website.

Discovers all benchmarks via benchmark.yaml files, reads their results_table.json,
and renders Jinja2 templates to produce per-benchmark index pages and the root
index.html.

Usage
-----
    python build_site.py               # rebuild all benchmark pages + root index.html
    python build_site.py shoreline     # rebuild one benchmark page + root index.html
    python build_site.py --no-index    # rebuild benchmark pages without touching index.html
    python build_site.py --output-dir _site  # build a self-contained deployable site
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

try:
    import jinja2
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    import markdown
    import markupsafe
except ImportError:
    print(
        "ERROR: a required site-building dependency is not installed.\n"
        "  Install them with:  pip install jinja2 markdown",
        file=sys.stderr,
    )
    sys.exit(1)

from scoring.benchmark import load_config, BenchmarkConfig


# ---------------------------------------------------------------------------
# Jinja2 environment
# ---------------------------------------------------------------------------

def make_env() -> Environment:
    templates_dir = HERE / "templates"
    if not templates_dir.is_dir():
        print(
            f"ERROR: templates directory not found: {templates_dir}",
            file=sys.stderr,
        )
        sys.exit(1)

    env = Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )

    def tojson_filter(value, indent=None):
        dumped = json.dumps(value, indent=indent).replace("</", "<\\/")
        return markupsafe.Markup(dumped)

    env.filters["tojson"] = tojson_filter
    return env


# ---------------------------------------------------------------------------
# Config → plain dict (JSON-serialisable)
# ---------------------------------------------------------------------------

def config_to_dict(cfg: BenchmarkConfig) -> dict:
    """Convert a BenchmarkConfig to a plain dict safe for json.dumps."""
    
    # Convert references to datasets format for value benchmarks
    datasets = None
    if cfg.data_type == "value" and cfg.references:
        datasets = {}
        for key, ref_entry in cfg.references.items():
            dataset = {
                "label": ref_entry.label,
            }
            if ref_entry.data_file:
                dataset["data_file"] = ref_entry.data_file
            
            # For validation benchmarks, fields is a dict of field_name: reference_value
            # For intercomparison benchmarks, fields is a list of field names
            if isinstance(ref_entry.fields, dict):
                # Validation: convert to reference_values and scored_fields
                dataset["reference_values"] = ref_entry.fields
                dataset["scored_fields"] = list(ref_entry.fields.keys())
            elif isinstance(ref_entry.fields, list):
                # Intercomparison: convert to reported_fields
                dataset["reported_fields"] = ref_entry.fields
            
            datasets[key] = dataset
    
    result = {
        "name": cfg.name,
        "slug": cfg.slug,
        "tagline": cfg.tagline,
        "domain": cfg.domain,
        "status": cfg.status,
        "reference_type": cfg.reference_type,
        "data_type": cfg.data_type,
        "submission_file_pattern": cfg.submission_file_pattern,
        "scoring": cfg.scoring,
        "website": cfg.website,
    }
    
    if datasets:
        result["datasets"] = datasets
    
    return result


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def load_results(benchmark_dir: Path) -> list:
    results_path = benchmark_dir / "results_table.json"
    if not results_path.exists():
        return []
    try:
        with open(results_path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as exc:
        print(f"  WARNING: could not read {results_path}: {exc}", file=sys.stderr)
        return []


def load_readme_html(benchmark_dir: Path) -> str:
    """Render the benchmark README as HTML for its generated page."""
    readme_path = benchmark_dir / "README.md"
    readme = readme_path.read_text(encoding="utf-8")
    return markdown.markdown(readme, extensions=["fenced_code", "tables"])


def load_contributing_html() -> str:
    """Render the repository contribution guide as HTML for the website."""
    contributing = (HERE / "CONTRIBUTING.md").read_text(encoding="utf-8")
    return markdown.markdown(contributing, extensions=["fenced_code", "tables"])


def display_image_for(benchmark_dir: Path, data_type: str) -> str | None:
    """Return the benchmark-relative preview image path for non-map benchmarks."""
    if data_type != "map" and (benchmark_dir / "display.png").is_file():
        return "display.png"
    return None


def discover_benchmarks() -> list[Path]:
    """Return sorted list of benchmark directories that have a benchmark.yaml."""
    return sorted(
        p.parent for p in (HERE / "benchmarks").glob("*/benchmark.yaml")
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Build the sandpiper benchmarks website from templates."
    )
    p.add_argument(
        "slug",
        nargs="?",
        default=None,
        help="Benchmark slug to (re)build (e.g. 'shoreline'). "
             "Omit to rebuild all benchmark pages.",
    )
    p.add_argument(
        "--no-index",
        action="store_true",
        help="Skip regenerating the root index.html.",
    )
    p.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Write a deployable site tree here instead of the source tree.",
    )
    return p.parse_args()


def copy_site_asset(
    benchmark_dir: Path,
    output_benchmark_dir: Path,
    relative_path: str,
    *,
    optional: bool = False,
) -> None:
    """Copy a benchmark-relative file needed by the published site."""
    relative = Path(relative_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"site asset path must stay within its benchmark: {relative_path}")

    source = benchmark_dir / relative
    if not source.is_file():
        if optional:
            print(f"  WARNING: optional site asset not found: {source}", file=sys.stderr)
            return
        raise FileNotFoundError(f"site asset not found: {source}")

    destination = output_benchmark_dir / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def export_site_assets(
    benchmark_dir: Path,
    output_benchmark_dir: Path,
    results: list,
    website: dict,
) -> None:
    """Copy the data files referenced by a generated benchmark page."""
    output_benchmark_dir.mkdir(parents=True, exist_ok=True)
    (output_benchmark_dir / "results_table.json").write_text(
        json.dumps(results, indent=2) + "\n", encoding="utf-8"
    )

    if (benchmark_dir / "display.png").is_file():
        copy_site_asset(benchmark_dir, output_benchmark_dir, "display.png")

    for result in results:
        paths = result.get("geojson_files") or []
        if not isinstance(paths, list):
            raise TypeError("geojson_files in results_table.json must be a list")
        for path in paths:
            copy_site_asset(benchmark_dir, output_benchmark_dir, path)

    map_panel = website.get("map_panel", {})
    reference = map_panel.get("reference", {})
    if reference.get("path"):
        copy_site_asset(benchmark_dir, output_benchmark_dir, reference["path"])
    if map_panel.get("raster"):
        copy_site_asset(
            benchmark_dir,
            output_benchmark_dir,
            map_panel["raster"],
            optional=True,
        )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    args = parse_args()
    env = make_env()
    output_root = args.output_dir.resolve() if args.output_dir else HERE

    all_benchmark_dirs = discover_benchmarks()
    if not all_benchmark_dirs:
        print("ERROR: no benchmarks/*/benchmark.yaml files found.", file=sys.stderr)
        sys.exit(1)

    # Load config + results for every benchmark (needed for the index even when
    # only one slug is targeted for page rebuild).
    all_benchmarks: list[dict] = []
    for bdir in all_benchmark_dirs:
        try:
            cfg = load_config(bdir)
        except Exception as exc:
            print(f"ERROR: could not load config for {bdir.name}: {exc}", file=sys.stderr)
            sys.exit(1)
        results = load_results(bdir)
        all_benchmarks.append({
            "config": config_to_dict(cfg),
            "submission_count": len(results),
            "benchmark_dir": bdir,
            "results": results,
            "_cfg": cfg,  # keep original for page rendering
        })

    # Accept the public slug and the source directory name for targeted builds.
    if args.slug is not None:
        target_dirs = [
            entry["benchmark_dir"]
            for entry in all_benchmarks
            if args.slug in (entry["config"]["slug"], entry["benchmark_dir"].name)
        ]
        if not target_dirs:
            available = [entry["config"]["slug"] for entry in all_benchmarks]
            print(
                f"ERROR: no benchmark found for slug '{args.slug}'.\n"
                f"  Available slugs: {available}",
                file=sys.stderr,
            )
            sys.exit(1)
    else:
        target_dirs = all_benchmark_dirs

    output_root.mkdir(parents=True, exist_ok=True)
    contributing_tmpl = env.get_template("contributing.html")
    contributing_html = contributing_tmpl.render(
        content=load_contributing_html(),
        root_path="./",
    )
    contributing_path = output_root / "CONTRIBUTING.html"
    contributing_path.write_text(contributing_html, encoding="utf-8")
    print(f"  wrote {contributing_path.relative_to(output_root)}")

    # Render per-benchmark pages.
    page_tmpl = env.get_template("benchmark_page.html")
    for entry in all_benchmarks:
        if entry["benchmark_dir"] not in target_dirs:
            continue
        cfg_dict = entry["config"]
        submission_count = entry["submission_count"]
        benchmark_config_json = json.dumps(cfg_dict).replace("</", "<\\/")
        display_image_path = display_image_for(
            entry["benchmark_dir"], cfg_dict["data_type"]
        )
        readme_html = load_readme_html(entry["benchmark_dir"])

        html = page_tmpl.render(
            config=cfg_dict,
            submission_count=submission_count,
            benchmark_config_json=benchmark_config_json,
            has_display_image=display_image_path is not None,
            display_image_path=display_image_path,
            readme_html=readme_html,
            results=entry["results"],
            root_path="../../",
        )
        out_benchmark_dir = output_root / "benchmarks" / cfg_dict["slug"]
        out_benchmark_dir.mkdir(parents=True, exist_ok=True)
        if args.output_dir:
            export_site_assets(
                entry["benchmark_dir"],
                out_benchmark_dir,
                entry["results"],
                cfg_dict["website"],
            )
        out_path = out_benchmark_dir / "index.html"
        out_path.write_text(html, encoding="utf-8")
        print(f"  wrote {out_path.relative_to(output_root)}")

    if args.output_dir:
        output_root.mkdir(parents=True, exist_ok=True)
        shutil.copytree(HERE / "assets", output_root / "assets", dirs_exist_ok=True)
        shutil.copy2(HERE / "CONTRIBUTING.md", output_root / "CONTRIBUTING.md")

    # Render root index.html.
    if not args.no_index:
        active_benchmarks = [
            b for b in all_benchmarks if b["config"].get("status") == "active"
        ]
        benchmark_count = len(active_benchmarks)
        method_count = sum(b["submission_count"] for b in all_benchmarks)

        index_tmpl = env.get_template("index.html")
        index_html = index_tmpl.render(
            benchmarks=[
                {"config": b["config"], "submission_count": b["submission_count"]}
                for b in all_benchmarks
            ],
            benchmark_count=benchmark_count,
            method_count=method_count,
            root_path="./",
        )
        output_root.mkdir(parents=True, exist_ok=True)
        out_path = output_root / "index.html"
        out_path.write_text(index_html, encoding="utf-8")
        print(f"  wrote {out_path.relative_to(output_root)}")

    print("Done.")


if __name__ == "__main__":
    main()
