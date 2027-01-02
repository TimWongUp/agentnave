"""Distribution metadata and release workflow contract tests (PyPI + MCP Registry)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parent.parent


def _pyproject_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return cast(str, data["project"]["version"])


def test_server_json_matches_mcp_registry_schema_and_version() -> None:
    manifest = cast(dict[str, Any], json.loads((ROOT / "server.json").read_text(encoding="utf-8")))
    version = _pyproject_version()

    assert (
        manifest["$schema"]
        == "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
    )
    assert manifest["name"] == "io.github.timwongup/agentnave"
    assert manifest["name"] == manifest["name"].lower()
    assert manifest["title"] == "AgentNave"

    description = manifest["description"]
    assert isinstance(description, str) and 1 <= len(description) <= 100
    assert manifest["version"] == version
    assert manifest["repository"] == {
        "url": "https://github.com/TimWongUp/agentnave",
        "source": "github",
    }
    assert manifest["websiteUrl"] == "https://github.com/TimWongUp/agentnave"

    packages = cast(list[dict[str, Any]], manifest["packages"])
    assert isinstance(packages, list) and len(packages) == 1
    pkg = packages[0]
    assert pkg["registryType"] == "pypi"
    assert pkg["registryBaseUrl"] == "https://pypi.org"
    assert pkg["identifier"] == "agentnave"
    assert pkg["version"] == version
    assert pkg["runtimeHint"] == "uvx"
    assert pkg["runtimeArguments"] == [{"type": "positional", "value": "--from"}]
    assert pkg["packageArguments"] == [{"type": "positional", "value": "agentnave-mcp"}]
    assert pkg["transport"] == {"type": "stdio"}

    env_vars = cast(list[dict[str, Any]], pkg["environmentVariables"])
    assert [item["name"] for item in env_vars] == [
        "AGENTNAVE_DATA_DIR",
        "AGENTNAVE_HOST",
        "AGENTNAVE_EXCLUDED_PROVIDERS",
    ]
    for item in env_vars:
        assert item["isRequired"] is False
        assert item["isSecret"] is False
        assert isinstance(item["description"], str) and item["description"]


def test_readme_contains_mcp_registry_ownership_marker() -> None:
    manifest = cast(dict[str, Any], json.loads((ROOT / "server.json").read_text(encoding="utf-8")))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    marker = f"<!-- mcp-name: {manifest['name']} -->"
    assert marker in readme


def test_python_workflow_validates_server_json_and_defines_gated_publish_pypi() -> None:
    workflow = (ROOT / ".github" / "workflows" / "python.yml").read_text(encoding="utf-8")

    # release-metadata checks server.json version, PyPI package version, and README marker.
    assert 'Path("server.json")' in workflow
    assert "server.json PyPI package version must match" in workflow
    assert "<!-- mcp-name:" in workflow

    # verify uploads the already-verified distributions for PyPI without OIDC permissions,
    # gated by PUBLISH_PYPI and continue-on-error so artifact issues never block desktop releases.
    upload_match = re.search(
        r"name: Upload verified distributions for PyPI\n(.*?)\n      - name:",
        workflow,
        re.S,
    )
    assert upload_match is not None, "Missing PyPI artifact upload step in verify"
    upload_block = upload_match.group(1)
    assert "vars.PUBLISH_PYPI == 'true'" in upload_block
    assert "continue-on-error: true" in upload_block
    assert "uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9" in upload_block
    assert "name: pypi-dist" in upload_block

    # publish-pypi job contract.
    match = re.search(r"(?m)^  publish-pypi:\n(.*)\Z", workflow, re.S)
    assert match is not None, "Missing publish-pypi job in .github/workflows/python.yml"
    block = match.group(1)

    assert "needs: [release-metadata, lint, verify, publish-release]" in block
    assert "!cancelled()" in block
    assert "needs.release-metadata.outputs.changed == 'true'" in block
    assert "needs.release-metadata.result == 'success'" in block
    assert "needs.lint.result == 'success'" in block
    assert "needs.verify.result == 'success'" in block
    assert "needs.publish-release.result == 'success'" in block
    assert "vars.PUBLISH_PYPI == 'true'" in block
    assert "name: pypi" in block
    assert "url: https://pypi.org/p/agentnave" in block
    assert "id-token: write" in block
    assert "contents: read" not in block
    assert "uv build" not in block
    assert "uses: actions/download-artifact@37930b1c2abaa49bbe596cd826c3c89aef350131" in block
    assert "uses: pypa/gh-action-pypi-publish@7245906fb61fa33a13554f9d5fb856fe61758086" in block
    assert "skip-existing: true" in block
