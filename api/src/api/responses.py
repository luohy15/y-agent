"""Shared API response classes."""

import json
from typing import Any

from fastapi.responses import JSONResponse


class UnicodeJSONResponse(JSONResponse):
    """JSONResponse that keeps non-ASCII text as UTF-8 instead of \\u escapes."""

    def render(self, content: Any) -> bytes:
        return json.dumps(content, ensure_ascii=False).encode("utf-8")
