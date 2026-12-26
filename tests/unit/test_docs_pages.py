"""Unit tests verifying GitHub Pages site links, vendored viewer assets, and command parity."""

from __future__ import annotations

import re
from pathlib import Path

from ai_audio_pipeline.models import CommandName

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DOCS_DIR = _REPO_ROOT / "docs"
_INDEX_HTML = _DOCS_DIR / "index.html"


def test_github_pages_required_assets_exist() -> None:
    assert (_DOCS_DIR / ".nojekyll").is_file()
    assert _INDEX_HTML.is_file()
    assert (_DOCS_DIR / "assets" / "js" / "md-viewer.js").is_file()
    assert (_DOCS_DIR / "assets" / "css" / "github-markdown-dark.css").is_file()
    assert (_DOCS_DIR / "assets" / "css" / "hljs.css").is_file()
    assert (_DOCS_DIR / "assets" / "css" / "katex.min.css").is_file()
    assert (_DOCS_DIR / "assets" / "css" / "fonts").is_dir()


def test_github_pages_relative_links_and_data_md_resolve() -> None:
    html = _INDEX_HTML.read_text(encoding="utf-8")

    for attr in re.findall(r'(?:src|href)="([^"]+)"', html):
        if attr in ("./",) or attr.startswith(
            ("http://", "https://", "mailto:", "javascript:", "#", "?doc=")
        ):
            continue
        clean = attr.split("#", 1)[0].split("?", 1)[0]
        if not clean:
            continue
        target = (_DOCS_DIR / clean).resolve()
        assert target.exists(), f"Broken link in docs/index.html: {attr} -> {target}"
        assert target.is_relative_to(_DOCS_DIR.resolve()), f"Link escapes docs/: {attr}"

    for doc_ref in re.findall(r'data-md="([^"]+)"', html):
        target = (_DOCS_DIR / doc_ref).resolve()
        assert target.is_file(), f"Broken data-md target in docs/index.html: {doc_ref}"
        assert target.is_relative_to(_DOCS_DIR.resolve()), f"data-md escapes docs/: {doc_ref}"


def test_github_pages_lists_all_commands() -> None:
    html = _INDEX_HTML.read_text(encoding="utf-8")
    for cmd in CommandName:
        assert cmd.value in html, f"Command {cmd.value} missing from docs/index.html"
