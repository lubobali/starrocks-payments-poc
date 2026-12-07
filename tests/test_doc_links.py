"""Every relative link in the go-live report and the pages it leads to points at a file that exists
(card 8.2). Files move; a broken link in the first page a reviewer reads looks careless."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGES = [
    "README.md",
    "docs/README.md",
    "docs/development.md",
    "docs/cost-estimate.md",
    "docs/product-feedback.md",
]
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def relative_links(page: Path) -> list[str]:
    text = re.sub(r"```.*?```", "", page.read_text(), flags=re.S)  # code blocks are not links
    return [u for u in LINK.findall(text) if not re.match(r"(https?:|mailto:|#)", u)]


@pytest.mark.parametrize("name", PAGES)
def test_every_relative_link_resolves(name):
    page = ROOT / name
    missing = [u for u in relative_links(page) if not (page.parent / u.split("#")[0]).exists()]
    assert not missing, f"{name}: {missing}"


def test_the_check_sees_a_broken_link(tmp_path):
    page = tmp_path / "x.md"
    page.write_text("[ok](x.md) [gone](nope.md#a) [web](https://a.b) ```[code](no.md)```")
    assert relative_links(page) == ["x.md", "nope.md#a"]
    assert [u for u in relative_links(page) if not (tmp_path / u.split("#")[0]).exists()] == [
        "nope.md#a"
    ]
