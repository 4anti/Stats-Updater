#!/usr/bin/python3

import asyncio
import html
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from github_stats import Stats

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


################################################################################
# Helper Functions
################################################################################


def generate_output_folder(output_dir: str = "generated") -> None:
    """
    Create the output folder if it does not already exist.
    """
    os.makedirs(output_dir, exist_ok=True)


def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in ("1", "true", "yes", "on"):
        return True
    if normalized in ("0", "false", "no", "off"):
        return False
    return default


def _parse_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _parse_float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _sanitize_color(color: Optional[str], fallback: str = "#000000") -> str:
    if color and _HEX_COLOR_RE.match(color.strip()):
        return color.strip()
    return fallback


def aggregate_languages(
    sorted_languages: List[Tuple[str, Dict[str, Any]]],
    top_langs: int = 12,
    min_percent: float = 0.05,
) -> List[Tuple[str, Dict[str, Any]]]:
    """
    Keep prominent languages and fold tiny tail languages into 'Other' so the
    languages card remains legible without micro-sliver artifacts.
    """
    if not sorted_languages:
        return []

    kept: List[Tuple[str, Dict[str, Any]]] = []
    tail: List[Tuple[str, Dict[str, Any]]] = []

    for idx, item in enumerate(sorted_languages):
        _, data = item
        prop = float(data.get("prop", 0.0) or 0.0)
        within_limit = top_langs <= 0 or idx < top_langs
        above_threshold = min_percent <= 0 or prop >= min_percent
        if within_limit and above_threshold:
            kept.append((item[0], dict(data)))
        else:
            tail.append((item[0], dict(data)))

    if not tail:
        return kept

    # Avoid wrapping a single meaningful language into 'Other' when room allows
    if (
        len(tail) == 1
        and float(tail[0][1].get("prop", 0.0) or 0.0) >= 0.01
        and (top_langs <= 0 or len(kept) < top_langs)
    ):
        kept.append(tail[0])
        return kept

    other_size = sum(int(d.get("size", 0) or 0) for _, d in tail)
    other_prop = sum(float(d.get("prop", 0.0) or 0.0) for _, d in tail)
    other_occurrences = sum(int(d.get("occurrences", 1) or 1) for _, d in tail)

    # If the aggregated bucket still rounds to 0.00% and we already have items, omit it
    if other_prop < 0.005 and kept:
        return kept

    for lang_name, data in kept:
        if lang_name == "Other":
            data["size"] = int(data.get("size", 0) or 0) + other_size
            data["prop"] = float(data.get("prop", 0.0) or 0.0) + other_prop
            data["occurrences"] = int(data.get("occurrences", 0) or 0) + other_occurrences
            return kept

    kept.append(
        (
            "Other",
            {
                "size": other_size,
                "prop": other_prop,
                "occurrences": other_occurrences,
                "color": "#8b949e",
            },
        )
    )
    return kept


def estimate_languages_height(items: List[Tuple[str, Dict[str, Any]]]) -> Tuple[int, int]:
    """
    Estimate the SVG and foreignObject heights needed to display all language
    items without vertical clipping while preserving 210px minimum height.
    """
    if not items:
        return (210, 176)

    max_width = 318.0
    rows = 1
    cur_width = 0.0

    for lang, data in items:
        prop = float(data.get("prop", 0.0) or 0.0)
        percent_str = f"{prop:0.2f}%"
        item_width = 24.0 + len(lang) * 6.8 + len(percent_str) * 6.5 + 13.0
        if cur_width > 0.0 and cur_width + item_width > max_width:
            rows += 1
            cur_width = item_width
        else:
            cur_width += item_width

    # 17px top offset + 36px heading + 22px progress bar + 21px bottom safety
    needed_height = 96 + rows * 21
    height = max(210, needed_height)
    fo_height = height - 34
    return (height, fo_height)


################################################################################
# Individual Image Generation Functions
################################################################################


async def generate_overview(s: Stats, output_dir: str = "generated") -> None:
    """
    Generate an SVG badge with summary statistics.
    :param s: Represents user's GitHub statistics
    :param output_dir: Target directory for the generated SVG
    """
    with open("templates/overview.svg", "r", encoding="utf-8") as f:
        output = f.read()

    (
        name,
        stars,
        forks,
        contributions,
        lines_changed,
        views,
        repos,
    ) = await asyncio.gather(
        s.name,
        s.stargazers,
        s.forks,
        s.total_contributions,
        s.lines_changed,
        s.views,
        s.repos,
    )
    changed = lines_changed[0] + lines_changed[1]

    output = output.replace("{{ name }}", html.escape(name, quote=True))
    output = output.replace("{{ stars }}", f"{stars:,}")
    output = output.replace("{{ forks }}", f"{forks:,}")
    output = output.replace("{{ contributions }}", f"{contributions:,}")
    output = output.replace("{{ lines_changed }}", f"{changed:,}")
    output = output.replace("{{ views }}", f"{views:,}")
    output = output.replace("{{ repos }}", f"{len(repos):,}")

    generate_output_folder(output_dir)
    out_path = os.path.join(output_dir, "overview.svg")
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(output)


async def generate_languages(
    s: Stats,
    output_dir: str = "generated",
    top_langs: Optional[int] = None,
    min_lang_percent: Optional[float] = None,
) -> None:
    """
    Generate an SVG badge with summary languages used.
    :param s: Represents user's GitHub statistics
    :param output_dir: Target directory for the generated SVG
    :param top_langs: Optional max number of languages before folding into Other
    :param min_lang_percent: Optional minimum share (%) before folding into Other
    """
    with open("templates/languages.svg", "r", encoding="utf-8") as f:
        output = f.read()

    effective_top = (
        _parse_int_env("TOP_LANGS", 12) if top_langs is None else top_langs
    )
    effective_min = (
        _parse_float_env("MIN_LANG_PERCENT", 0.05)
        if min_lang_percent is None
        else min_lang_percent
    )

    sorted_languages = sorted(
        (await s.languages).items(),
        reverse=True,
        key=lambda t: t[1].get("size", 0),
    )
    display_languages = aggregate_languages(
        sorted_languages,
        top_langs=effective_top,
        min_percent=effective_min,
    )

    progress_parts: List[str] = []
    list_parts: List[str] = []
    delay_between = 150

    has_visible_bar = any(
        float(d.get("prop", 0.0) or 0.0) >= 0.05 for _, d in display_languages
    )

    for i, (lang, data) in enumerate(display_languages):
        color = _sanitize_color(data.get("color"))
        prop = float(data.get("prop", 0.0) or 0.0)
        escaped_lang = html.escape(lang, quote=True)

        if prop >= 0.05 or (not has_visible_bar and prop > 0):
            progress_parts.append(
                f'<span style="background-color: {color};'
                f'width: {prop:0.3f}%;" '
                f'class="progress-item"></span>'
            )

        list_parts.append(
            f"""
<li style="animation-delay: {i * delay_between}ms;">
<svg xmlns="http://www.w3.org/2000/svg" class="octicon" style="fill:{color};"
viewBox="0 0 16 16" version="1.1" width="16" height="16"><path
fill-rule="evenodd" d="M8 4a4 4 0 100 8 4 4 0 000-8z"></path></svg>
<span class="lang">{escaped_lang}</span>
<span class="percent">{prop:0.2f}%</span>
</li>
"""
        )

    if not display_languages:
        list_parts.append(
            '<li style="animation-delay: 0ms;">'
            '<span class="percent">No language data available</span>'
            "</li>"
        )

    height, fo_height = estimate_languages_height(display_languages)

    output = output.replace("{{ height }}", str(height))
    output = output.replace("{{ fo_height }}", str(fo_height))
    output = output.replace("{{ progress }}", "".join(progress_parts))
    output = output.replace("{{ lang_list }}", "\n".join(list_parts))

    generate_output_folder(output_dir)
    out_path = os.path.join(output_dir, "languages.svg")
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(output)


################################################################################
# Main Function
################################################################################


async def main() -> None:
    """
    Generate all badges.
    """
    access_token = os.getenv("ACCESS_TOKEN")
    if not access_token:
        raise RuntimeError("A personal access token (ACCESS_TOKEN) is required to proceed!")

    user = os.getenv("GITHUB_USERNAME") or ""
    exclude_repos = os.getenv("EXCLUDED")
    excluded_repos = (
        {x.strip() for x in exclude_repos.split(",") if x.strip()}
        if exclude_repos
        else None
    )
    exclude_langs = os.getenv("EXCLUDED_LANGS")
    excluded_langs = (
        {x.strip() for x in exclude_langs.split(",") if x.strip()}
        if exclude_langs
        else None
    )
    ignore_forked_repos = _parse_bool_env("EXCLUDE_FORKED_REPOS", default=False)
    raw_affiliations = os.getenv("OWNER_AFFILIATIONS")
    owner_affiliations = (
        [x.strip().upper() for x in raw_affiliations.split(",") if x.strip()]
        if raw_affiliations
        else None
    )

    async with aiohttp.ClientSession() as session:
        s = Stats(
            user,
            access_token,
            session,
            exclude_repos=excluded_repos,
            exclude_langs=excluded_langs,
            ignore_forked_repos=ignore_forked_repos,
            owner_affiliations=owner_affiliations,
        )
        await s.get_stats()
        await asyncio.gather(generate_languages(s), generate_overview(s))


if __name__ == "__main__":
    asyncio.run(main())
