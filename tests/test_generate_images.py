import asyncio
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict

import pytest

from generate_images import (
    _parse_bool_env,
    aggregate_languages,
    estimate_languages_height,
    generate_languages,
    generate_overview,
)


class StubStats:
    def __init__(
        self,
        name_val: str = "4nti",
        langs_val: Dict[str, Dict[str, Any]] = None,  # type: ignore[assignment]
    ):
        self._name_val = name_val
        self._langs_val = langs_val if langs_val is not None else {}

    @property
    async def name(self) -> str:
        return self._name_val

    @property
    async def stargazers(self) -> int:
        return 136

    @property
    async def forks(self) -> int:
        return 14

    @property
    async def total_contributions(self) -> int:
        return 630

    @property
    async def lines_changed(self) -> tuple:
        return (500000, 211190)

    @property
    async def views(self) -> int:
        return 17241

    @property
    async def repos(self) -> set:
        return {f"4anti/r{i}" for i in range(27)}

    @property
    async def languages(self) -> Dict[str, Dict[str, Any]]:
        return self._langs_val


def test_parse_bool_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_BOOL", raising=False)
    assert _parse_bool_env("TEST_BOOL", default=False) is False
    assert _parse_bool_env("TEST_BOOL", default=True) is True

    for val in ("true", "TRUE", "1", "yes", "on"):
        monkeypatch.setenv("TEST_BOOL", val)
        assert _parse_bool_env("TEST_BOOL") is True

    for val in ("false", "FALSE", "0", "no", "off"):
        monkeypatch.setenv("TEST_BOOL", val)
        assert _parse_bool_env("TEST_BOOL", default=True) is False


def test_aggregate_languages_folds_tail_into_other() -> None:
    langs = [
        ("HTML", {"size": 8400, "prop": 84.0, "color": "#e34c26"}),
        ("C++", {"size": 1300, "prop": 13.0, "color": "#f34b7d"}),
        ("Python", {"size": 250, "prop": 2.5, "color": "#3572A5"}),
        ("Rust", {"size": 30, "prop": 0.3, "color": "#dea584"}),
        ("Shell", {"size": 15, "prop": 0.15, "color": "#89e051"}),
        ("Makefile", {"size": 5, "prop": 0.05, "color": "#427819"}),
    ]
    grouped = aggregate_languages(langs, top_langs=4, min_percent=0.1)
    names = [name for name, _ in grouped]
    assert names == ["HTML", "C++", "Python", "Rust", "Other"]
    other = dict(grouped)["Other"]
    assert other["size"] == 20
    assert other["prop"] == pytest.approx(0.20)


def test_aggregate_languages_merges_existing_other() -> None:
    langs = [
        ("Python", {"size": 9000, "prop": 90.0, "color": "#3572A5"}),
        ("Other", {"size": 900, "prop": 9.0, "color": "#cccccc"}),
        ("A", {"size": 40, "prop": 0.4, "color": "#111111"}),
        ("B", {"size": 40, "prop": 0.4, "color": "#222222"}),
        ("C", {"size": 20, "prop": 0.2, "color": "#333333"}),
    ]
    grouped = aggregate_languages(langs, top_langs=2, min_percent=0.5)
    assert len(grouped) == 2
    assert grouped[1][0] == "Other"
    assert grouped[1][1]["size"] == 1000
    assert grouped[1][1]["prop"] == pytest.approx(10.0)


def test_estimate_languages_height_expands_for_many_items() -> None:
    small = [(f"Lang{i}", {"prop": 10.0}) for i in range(6)]
    h_small, fo_small = estimate_languages_height(small)
    assert h_small == 210
    assert fo_small == 176

    many = [(f"LanguageName{i}", {"prop": 3.0}) for i in range(30)]
    h_many, fo_many = estimate_languages_height(many)
    assert h_many > 210
    assert fo_many == h_many - 34


def test_generate_svgs_xml_safe_with_special_chars_and_backslashes(
    tmp_path: Path,
) -> None:
    langs = {
        "C & C++": {"size": 700, "prop": 70.0, "color": "#f34b7d"},
        "Python\\3": {"size": 299, "prop": 29.9, "color": "#3572A5"},
        "Tiny1": {"size": 1, "prop": 0.01, "color": "#111111"},
        "Tiny2": {"size": 1, "prop": 0.01, "color": "#222222"},
    }
    stats = StubStats(name_val="O'Brien & Bob <1> \\1 \\g<0>", langs_val=langs)

    async def run() -> None:
        await asyncio.gather(
            generate_overview(stats, output_dir=str(tmp_path)),  # type: ignore[arg-type]
            generate_languages(stats, output_dir=str(tmp_path)),  # type: ignore[arg-type]
        )

    asyncio.run(run())

    overview_svg = (tmp_path / "overview.svg").read_text(encoding="utf-8")
    languages_svg = (tmp_path / "languages.svg").read_text(encoding="utf-8")

    # Both SVGs must parse cleanly as strict XML
    overview_root = ET.fromstring(overview_svg)
    languages_root = ET.fromstring(languages_svg)
    assert overview_root.attrib["id"] == "gh-dark-mode-only"
    assert languages_root.attrib["id"] == "gh-dark-mode-only"

    assert (
        "O&#x27;Brien &amp; Bob &lt;1&gt; \\1 \\g&lt;0&gt;'s GitHub Statistics"
        in overview_svg
    )
    assert "stroke: #30363d;" in overview_svg
    assert "prefers-reduced-motion: reduce" in overview_svg

    assert "C &amp; C++" in languages_svg
    assert "Python\\3" in languages_svg
    assert "Other" in languages_svg
    assert "stroke: #30363d;" in languages_svg
    assert "prefers-reduced-motion: reduce" in languages_svg


def test_generate_languages_empty_data_produces_valid_svg(tmp_path: Path) -> None:
    stats = StubStats(langs_val={})

    async def run() -> None:
        await generate_languages(stats, output_dir=str(tmp_path))  # type: ignore[arg-type]

    asyncio.run(run())
    languages_svg = (tmp_path / "languages.svg").read_text(encoding="utf-8")
    ET.fromstring(languages_svg)
    assert "No language data available" in languages_svg
