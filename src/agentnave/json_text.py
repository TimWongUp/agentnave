"""Write JSON holding provider text, which may be cut inside an emoji."""

from __future__ import annotations

import json
import re

_SURROGATE = re.compile("[\ud800-\udfff]")


def json_text(value: object) -> str:
    r"""Unescaped JSON that always encodes as UTF-8.

    JSON allows half an emoji (a lone `\ud83d`), which Python cannot encode: storing or sending
    it raises and loses the whole result. The halves of a split pair are joined; a lone one
    becomes U+FFFD.
    """
    text = json.dumps(value, ensure_ascii=False)
    if _SURROGATE.search(text) is None:
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
