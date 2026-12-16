#!/usr/bin/env bash
# A retried platform job may be running after the release was published.
set -euo pipefail

draft=$(gh release view "$RELEASE_TAG" --json isDraft --jq .isDraft)
if [[ "$draft" != true ]]; then
  echo "Refusing to replace assets outside a draft: $RELEASE_TAG" >&2
  exit 1
fi
gh release upload "$RELEASE_TAG" "$@" --clobber
