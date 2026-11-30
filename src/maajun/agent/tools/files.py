from __future__ import annotations

import asyncio
from pathlib import Path

from maajun.agent.tools.base import Tool, json_schema, resolve_path
from maajun.providers.base import ToolDefinition

# Lines returned when the call does not say. A result is resent every round
# of the tool loop, so a whole large file is paid for dozens of times.
DEFAULT_READ_LIMIT = 400

# Source files are UTF-8. Bytes that are not survive an edit untouched rather
# than being replaced: the edit is to one string, not to the file's encoding.
ENCODING = "utf-8"


def read_source(p: Path) -> str:
    """A file's text exactly as stored, line endings included.

    newline="" keeps CRLF as CRLF. The default would turn it into LF on the
    way in and, on Windows, every LF back into CRLF on the way out, so one
    edit would rewrite every line of the file.
    """
    with open(p, encoding=ENCODING, errors="surrogateescape", newline="") as f:
        return f.read()


def write_source(p: Path, text: str) -> None:
    with open(p, "w", encoding=ENCODING, errors="surrogateescape", newline="") as f:
        f.write(text)


def uses_crlf(text: str) -> bool:
    return "\r\n" in text


def to_crlf(text: str) -> str:
    """LF line endings as CRLF, leaving any CRLF already there alone."""
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


async def read_file(path: str, offset: int = 0, limit: int = DEFAULT_READ_LIMIT) -> str:
    p = resolve_path(path)
    if not p.exists():
        return f"Error: {p} does not exist"
    if p.is_dir():
        return f"Error: {p} is a directory, not a file"
    try:
        text = await asyncio.to_thread(p.read_text, encoding=ENCODING, errors="replace")
    except Exception as e:
        return f"Error reading {p}: {e}"
    lines = text.splitlines()
    total = len(lines)
    if offset >= total > 0:
        return f"Error: offset {offset} is past the end of {p} ({total} lines)"
    window = lines[offset : offset + limit]
    numbered = [f"{i + offset + 1}: {line}" for i, line in enumerate(window)]
    header = f"File: {p} ({total} lines total, showing {offset + 1}-{min(offset + limit, total)})"
    return header + "\n" + "\n".join(numbered)


READ_FILE: Tool = Tool(
    ToolDefinition(
        name="read_file",
        description=(
            "Read a file's contents. Returns numbered lines, "
            f"{DEFAULT_READ_LIMIT} of them unless limit says otherwise. "
            "When you know the line you want — a traceback frame, a grep hit "
            "— pass offset to read around it instead of reading the file "
            "whole; the header says how many lines it has either way."
        ),
        parameters=json_schema(
            {
                "path": {"type": "string", "description": "Absolute file path"},
                "offset": {
                    "type": "integer",
                    "description": "Line number to start from (0-indexed, default 0)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max lines to return (default 400)",
                },
            },
            required=["path"],
        ),
    ),
    read_file,
)


async def edit_file(path: str, old_string: str, new_string: str) -> str:
    p = resolve_path(path)
    if not p.exists():
        return f"Error: {p} does not exist"
    try:
        text = await asyncio.to_thread(read_source, p)
    except Exception as e:
        return f"Error reading {p}: {e}"
    if uses_crlf(text) and "\r\n" not in old_string:
        # The model writes LF; a CRLF file would never match, and the new
        # text would land with mixed endings if it did.
        old_string, new_string = to_crlf(old_string), to_crlf(new_string)
    count = text.count(old_string)
    if count == 0:
        return f"Error: old_string not found in {p}"
    if count > 1:
        return (
            f"Error: old_string found {count} times in {p}. "
            "Provide more surrounding context to make it unique."
        )
    await asyncio.to_thread(write_source, p, text.replace(old_string, new_string, 1))
    return f"Edited {p}"


EDIT_FILE: Tool = Tool(
    ToolDefinition(
        name="edit_file",
        description=(
            "Perform an exact string replacement in a file. "
            "The old_string must match exactly once. "
            "Use read_file first to see the file's contents."
        ),
        parameters=json_schema(
            {
                "path": {"type": "string", "description": "Absolute file path"},
                "old_string": {
                    "type": "string",
                    "description": "Exact text to replace (must appear exactly once)",
                },
                "new_string": {
                    "type": "string",
                    "description": "Replacement text",
                },
            },
            required=["path", "old_string", "new_string"],
        ),
    ),
    edit_file,
    requires_permission=True,
)


def write_file_sync(p: Path, content: str) -> None:
    """Write `content`, keeping the line endings a file being replaced had."""
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        if uses_crlf(read_source(p)) and "\r\n" not in content:
            content = to_crlf(content)
    except OSError:
        pass  # a new file: written as given
    write_source(p, content)


async def write_file(path: str, content: str) -> str:
    p = resolve_path(path)
    await asyncio.to_thread(write_file_sync, p, content)
    return f"Wrote {len(content)} bytes to {p}"


WRITE_FILE: Tool = Tool(
    ToolDefinition(
        name="write_file",
        description=(
            "Write content to a file. Creates parent directories "
            "if needed. Overwrites existing files."
        ),
        parameters=json_schema(
            {
                "path": {"type": "string", "description": "Absolute file path"},
                "content": {"type": "string", "description": "Full file content to write"},
            },
            required=["path", "content"],
        ),
    ),
    write_file,
    requires_permission=True,
)
