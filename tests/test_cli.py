from __future__ import annotations

import io
import json

from docclean.cli import _configure_console_streams


def test_console_streams_escape_unencodable_json_instead_of_crashing():
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="gbk", errors="strict")
    try:
        _configure_console_streams([stream])
        payload = {"title": "\u0f40\u0f41", "text": "中文"}
        print(json.dumps(payload, ensure_ascii=False), file=stream)
        stream.flush()
        rendered = raw.getvalue().decode("gbk")
        assert "\\u0f40" in rendered
        assert json.loads(rendered) == payload
    finally:
        stream.close()
