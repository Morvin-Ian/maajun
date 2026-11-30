import subprocess

import pytest

from maajun.agent.tools import (
    EDIT_FILE,
    GIT_STATUS,
    GLOB,
    GREP,
    LIST_DIR,
    MAX_TOOL_RESULT_CHARS,
    READ_FILE,
    WRITE_FILE,
    cap_result,
    default_registry,
)

# ---------------------------------------------------------------------------
# read_file
# ---------------------------------------------------------------------------


@pytest.fixture
def tmp_source(tmp_path):
    """Create a temporary source file."""
    f = tmp_path / "hello.py"
    f.write_text("line 1\nline 2\nline 3\n")
    return f


async def test_read_file_returns_numbered_lines(tmp_source):
    executor = READ_FILE.executor
    result = await executor(path=str(tmp_source))
    assert "1: line 1" in result
    assert "2: line 2" in result
    assert "3: line 3" in result


async def test_read_file_with_offset_and_limit(tmp_source):
    executor = READ_FILE.executor
    result = await executor(path=str(tmp_source), offset=1, limit=1)
    assert "2: line 2" in result
    assert "line 1" not in result
    assert "line 3" not in result


async def test_read_file_missing_file():
    executor = READ_FILE.executor
    result = await executor(path="/nonexistent/file.txt")
    assert "Error" in result


async def test_read_file_directory(tmp_path):
    executor = READ_FILE.executor
    result = await executor(path=str(tmp_path))
    assert "Error" in result
    assert "directory" in result


# ---------------------------------------------------------------------------
# edit_file
# ---------------------------------------------------------------------------


async def test_edit_file_replaces_string(tmp_source):
    executor = EDIT_FILE.executor
    result = await executor(
        path=str(tmp_source),
        old_string="line 2",
        new_string="LINE 2",
    )
    assert "Edited" in result
    assert tmp_source.read_text() == "line 1\nLINE 2\nline 3\n"


async def test_edit_file_not_found(tmp_source):
    executor = EDIT_FILE.executor
    result = await executor(
        path=str(tmp_source),
        old_string="nonexistent",
        new_string="x",
    )
    assert "not found" in result


async def test_edit_file_multiple_matches(tmp_source):
    tmp_source.write_text("foo\nfoo\nfoo\n")
    executor = EDIT_FILE.executor
    result = await executor(
        path=str(tmp_source),
        old_string="foo",
        new_string="bar",
    )
    assert "found 3 times" in result


async def test_edit_file_missing_file():
    executor = EDIT_FILE.executor
    result = await executor(
        path="/nonexistent/file.txt",
        old_string="x",
        new_string="y",
    )
    assert "Error" in result


async def test_an_edit_changes_only_the_line_it_edits(tmp_path):
    """LF stays LF on every platform. Text mode on Windows wrote every line
    back as CRLF, so a one-line fix rewrote the whole file in the PR."""
    f = tmp_path / "app.py"
    f.write_bytes(b"a = 1\nb = 2\n")

    await EDIT_FILE.executor(path=str(f), old_string="b = 2", new_string="b = 3")

    assert f.read_bytes() == b"a = 1\nb = 3\n"


async def test_a_crlf_file_is_edited_with_lf_text_and_stays_crlf(tmp_path):
    """The model writes LF; a CRLF checkout would otherwise never match."""
    f = tmp_path / "app.py"
    f.write_bytes(b"def f():\r\n    return 1\r\n")

    result = await EDIT_FILE.executor(
        path=str(f),
        old_string="def f():\n    return 1",
        new_string="def f():\n    return 2",
    )

    assert "Edited" in result
    assert f.read_bytes() == b"def f():\r\n    return 2\r\n"


async def test_an_edit_keeps_utf8_and_bytes_it_does_not_touch(tmp_path):
    """Read in the locale's code page, the é came back as two characters, and
    a byte that was not UTF-8 came back as U+FFFD."""
    f = tmp_path / "app.py"
    f.write_bytes("name = 'café'\nraw = '".encode() + b"\xff" + b"'\nx = 1\n")

    await EDIT_FILE.executor(path=str(f), old_string="x = 1", new_string="x = 2")

    assert f.read_bytes() == "name = 'café'\nraw = '".encode() + b"\xff" + b"'\nx = 2\n"


async def test_overwriting_a_crlf_file_keeps_its_line_endings(tmp_path):
    f = tmp_path / "app.py"
    f.write_bytes(b"old\r\n")

    await WRITE_FILE.executor(path=str(f), content="new\nlines\n")

    assert f.read_bytes() == b"new\r\nlines\r\n"


async def test_a_new_file_is_written_as_given(tmp_path):
    f = tmp_path / "new.py"

    await WRITE_FILE.executor(path=str(f), content="é = 1\n")

    assert f.read_bytes() == "é = 1\n".encode()


# ---------------------------------------------------------------------------
# write_file
# ---------------------------------------------------------------------------


async def test_write_file_creates_file(tmp_path):
    executor = WRITE_FILE.executor
    target = tmp_path / "new.py"
    result = await executor(path=str(target), content="hello\n")
    assert "Wrote" in result
    assert target.read_text() == "hello\n"


async def test_write_file_creates_parent_dirs(tmp_path):
    executor = WRITE_FILE.executor
    target = tmp_path / "a" / "b" / "c.txt"
    await executor(path=str(target), content="nested")
    assert target.read_text() == "nested"


async def test_write_file_overwrites(tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("old")
    executor = WRITE_FILE.executor
    await executor(path=str(f), content="new")
    assert f.read_text() == "new"


# ---------------------------------------------------------------------------
# glob
# ---------------------------------------------------------------------------


async def test_glob_finds_files(tmp_path):
    (tmp_path / "a.py").write_text("")
    (tmp_path / "b.py").write_text("")
    (tmp_path / "c.txt").write_text("")
    executor = GLOB.executor
    result = await executor(pattern="*.py", path=str(tmp_path))
    assert "a.py" in result
    assert "b.py" in result
    assert "c.txt" not in result


async def test_glob_no_matches(tmp_path):
    executor = GLOB.executor
    result = await executor(pattern="*.xyz", path=str(tmp_path))
    assert "No files matched" in result


async def test_glob_missing_path():
    executor = GLOB.executor
    result = await executor(pattern="*", path="/nonexistent")
    assert "Error" in result


async def test_glob_does_not_descend_into_vendored_dirs(tmp_path, monkeypatch):
    """Path.glob has no prune hook, so **/*.py walked all of node_modules
    and then discarded the matches."""
    from maajun.agent.tools import search

    visited: list[str] = []
    real_walk = search.os.walk

    def recording_walk(top, *args, **kwargs):
        for dirpath, dirnames, filenames in real_walk(top, *args, **kwargs):
            visited.append(dirpath)
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(search.os, "walk", recording_walk)

    root = tmp_path
    (root / "src").mkdir()
    (root / "src" / "keep.py").write_text("")
    (root / "node_modules" / "pkg" / "deep").mkdir(parents=True)
    (root / "node_modules" / "pkg" / "deep" / "skip.py").write_text("")

    result = await GLOB.executor(pattern="**/*.py", path=str(root))

    assert "keep.py" in result
    assert "skip.py" not in result
    assert not any("node_modules" in seen for seen in visited)


@pytest.mark.parametrize(
    "pattern,expected",
    [
        ("*.py", ["a.py"]),
        ("**/*.py", ["a.py", "src/deep/mod.py", "src/keep.py"]),
        ("src/*.py", ["src/keep.py"]),
        ("src/**/*.py", ["src/deep/mod.py", "src/keep.py"]),
        ("?.py", ["a.py"]),
        ("src/**", ["src/", "src/deep/"]),
        ("**/deep/*", ["src/deep/mod.py"]),
    ],
)
async def test_glob_pattern_forms(tmp_path, pattern, expected):
    """The walk matches patterns itself now, so hold the forms."""
    root = tmp_path
    (root / "src" / "deep").mkdir(parents=True)
    (root / "a.py").write_text("")
    (root / "b.txt").write_text("")
    (root / "src" / "keep.py").write_text("")
    (root / "src" / "deep" / "mod.py").write_text("")

    result = await GLOB.executor(pattern=pattern, path=str(root))
    assert sorted(result.splitlines()) == expected


# ---------------------------------------------------------------------------
# grep
# ---------------------------------------------------------------------------


async def test_grep_finds_matches(tmp_path):
    (tmp_path / "a.py").write_text("def foo():\n    pass\n")
    (tmp_path / "b.py").write_text("def bar():\n    pass\n")
    executor = GREP.executor
    result = await executor(pattern="def foo", path=str(tmp_path))
    assert "a.py:1:" in result
    assert "def foo" in result


async def test_grep_no_matches(tmp_path):
    (tmp_path / "a.py").write_text("hello\n")
    executor = GREP.executor
    result = await executor(pattern="nonexistent", path=str(tmp_path))
    assert "No matches" in result


async def test_grep_with_include_filter(tmp_path):
    (tmp_path / "a.py").write_text("target\n")
    (tmp_path / "b.txt").write_text("target\n")
    executor = GREP.executor
    result = await executor(
        pattern="target", path=str(tmp_path), include="*.py"
    )
    assert "a.py" in result
    assert "b.txt" not in result


async def test_grep_invalid_regex(tmp_path):
    executor = GREP.executor
    result = await executor(pattern="[invalid", path=str(tmp_path))
    assert "invalid regex" in result


async def test_grep_skips_binary_files(tmp_path):
    (tmp_path / "code.py").write_text("target here\n")
    (tmp_path / "blob.bin").write_bytes(b"target\x00\x00more target\n")
    executor = GREP.executor
    result = await executor(pattern="target", path=str(tmp_path))
    assert "code.py" in result
    assert "blob.bin" not in result
    assert "1 files searched" in result  # only the text file was scanned


async def test_grep_skips_oversized_files(tmp_path, monkeypatch):
    from maajun.agent.tools import search

    monkeypatch.setattr(search, "MAX_FILE_SIZE", 16)
    (tmp_path / "small.py").write_text("target\n")
    (tmp_path / "big.py").write_text("target " * 100 + "\n")
    result = await search.grep(pattern="target", path=str(tmp_path))
    assert "small.py" in result
    assert "big.py" not in result


async def test_grep_skips_vendored_dirs(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("target\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.py").write_text("target\n")
    result = await GREP.executor(pattern="target", path=str(tmp_path))
    assert "a.py" in result
    assert "node_modules" not in result


async def test_glob_skips_vendored_dirs(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "keep.py").write_text("")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "skip.py").write_text("")
    result = await GLOB.executor(pattern="**/*.py", path=str(tmp_path))
    assert "keep.py" in result
    assert "node_modules" not in result


# ---------------------------------------------------------------------------
# list_dir
# ---------------------------------------------------------------------------


async def test_list_dir(tmp_path):
    (tmp_path / "file.txt").write_text("")
    (tmp_path / "subdir").mkdir()
    executor = LIST_DIR.executor
    result = await executor(path=str(tmp_path))
    assert "file.txt" in result
    assert "subdir/" in result


async def test_list_dir_empty(tmp_path):
    executor = LIST_DIR.executor
    result = await executor(path=str(tmp_path))
    assert "empty" in result


async def test_list_dir_missing():
    executor = LIST_DIR.executor
    result = await executor(path="/nonexistent")
    assert "Error" in result


# ---------------------------------------------------------------------------
# git_status
# ---------------------------------------------------------------------------


async def test_git_status(tmp_path):
    executor = GIT_STATUS.executor
    result = await executor(path=str(tmp_path))
    assert "Not a git repository" in result or "Error" in result


async def test_git_status_in_repo(tmp_path):
    # cwd rather than `cd x && git init`: cmd.exe's cd does not change drive,
    # and on a Windows runner the checkout and the temp folder are on two.
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    executor = GIT_STATUS.executor
    result = await executor(path=str(tmp_path))
    assert "Branch:" in result


# ---------------------------------------------------------------------------
# ToolRegistry
# ---------------------------------------------------------------------------


def test_default_registry_has_all_tools():
    reg = default_registry()
    names = {d.name for d in reg.definitions()}
    expected = {
        "read_file", "edit_file", "write_file", "glob",
        "grep", "list_dir", "git_status",
    }
    assert names == expected


async def test_registry_execute_known_tool(tmp_path):
    (tmp_path / "hello.txt").write_text("registry_works")
    reg = default_registry()
    result = await reg.execute("read_file", {"path": str(tmp_path / "hello.txt")})
    assert "registry_works" in result


async def test_registry_execute_unknown_tool():
    reg = default_registry()
    result = await reg.execute("nonexistent_tool", {})
    assert "unknown tool" in result


def test_dangerous_tools_require_permission():
    reg = default_registry()
    for name in ("edit_file", "write_file"):
        assert reg.requires_permission(name)
    for name in ("read_file", "glob", "grep", "list_dir", "git_status"):
        assert not reg.requires_permission(name)
    assert not reg.requires_permission("unknown_tool")


# ---------------------------------------------------------------------------
# tool result size cap
# ---------------------------------------------------------------------------


def test_cap_result_leaves_small_results_alone():
    assert cap_result("short") == "short"


def test_cap_result_truncates_and_reports_the_shortfall():
    capped = cap_result("x" * (MAX_TOOL_RESULT_CHARS + 500))
    assert len(capped) < MAX_TOOL_RESULT_CHARS + 500
    assert capped.startswith("x" * 100)
    assert "truncated: 500 more characters" in capped


async def test_registry_caps_an_oversized_tool_result(tmp_path):
    big = tmp_path / "big.txt"
    big.write_text("y" * (MAX_TOOL_RESULT_CHARS * 2))
    reg = default_registry()
    result = await reg.execute("read_file", {"path": str(big)})
    assert "truncated" in result
    assert len(result) < MAX_TOOL_RESULT_CHARS + 500
