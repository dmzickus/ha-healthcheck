"""The add-on page's JavaScript must parse: one bad quote kills every button."""
import re
import shutil
import subprocess
import tempfile

import pytest

import healthcheck.web as web


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_page_scripts_parse():
    pages = [v for v in vars(web).values() if isinstance(v, str) and "<script>" in v]
    assert pages
    for page in pages:
        for js in re.findall(r"<script>(.*?)</script>", page, re.S):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                f.write(js)
            r = subprocess.run(["node", "--check", f.name], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
