"""Static checks that the page and its script agree, so a stray rename can't blank the site.

A renamed id (view-compare -> view-compare2) once made every page load crash in showView.
"""

from __future__ import annotations

import re
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
HTML = (FRONTEND / "index.html").read_text()
JS = (FRONTEND / "app.js").read_text()
IDS = set(re.findall(r'\bid="([^"]+)"', HTML))


def test_every_view_has_a_section_and_a_tab():
    views = re.search(r"const VIEWS = \[([^\]]+)\]", JS).group(1)
    for view in re.findall(r"'([a-z]+)'", views):
        assert f"view-{view}" in IDS, f"index.html is missing <section id=\"view-{view}\">"
        assert f'data-view="{view}"' in HTML, f"index.html is missing the {view} tab button"


def test_every_id_the_script_looks_up_exists():
    looked_up = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", JS))
    missing = sorted(looked_up - IDS)
    assert not missing, f"app.js looks up ids that index.html doesn't have: {missing}"


def test_asset_versions_match():
    versions = set(re.findall(r'(?:styles\.css|app\.js)\?v=([0-9A-Za-z-]+)"', HTML))
    assert len(versions) == 1, f"styles.css and app.js should share one version tag, found {versions}"
