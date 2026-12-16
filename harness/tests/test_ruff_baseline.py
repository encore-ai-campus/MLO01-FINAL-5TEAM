import subprocess
from pathlib import Path

import pytest

from harness.ruff_baseline import (
    baseline_name, compare, function_at, has_layer_rule, parse_errors, summarize, tracked_python_files,
)

ROOT = Path("pkg")
SOURCE = """\
def top():
    pass

class Box:
    def method(self):
        def inner():
            pass
"""


def _v(file, code, measured, row):
    return {"filename": str(ROOT / file), "code": code, "location": {"row": row},
            "message": f"Too many branches ({measured} > 8)"}


def test_function_at_finds_innermost_function_with_class():
    assert function_at(SOURCE, 1) == "top"
    assert function_at(SOURCE, 5) == "Box.method"
    assert function_at(SOURCE, 7) == "Box.method.inner"
    assert function_at(SOURCE, 4) == "<module>"


def test_summarize_keys_by_file_rule_function_and_ignores_other_rules():
    rows = [_v("a.py", "PLR0912", 9, 1), _v("a.py", "PLR0912", 12, 5), _v("a.py", "E501", 99, 1)]
    result = summarize(rows, ROOT, lambda _path: SOURCE)
    assert result == {"a.py|PLR0912|Box.method": [12], "a.py|PLR0912|top": [9]}


def test_same_or_better_passes():
    assert compare({"a.py|C901|f": [12]}, {"a.py|C901|f": [11]}) == []


def test_fixing_one_function_does_not_allow_new_violation_elsewhere():
    baseline = {"a.py|C901|old": [20]}
    current = {"a.py|C901|new": [12]}
    assert compare(baseline, current) == ["a.py new: C901 위반이 0건에서 1건으로 늘었다"]


def test_worse_measurement_fails():
    assert compare({"a.py|PLR1702|f": [4]}, {"a.py|PLR1702|f": [5]}) == ["a.py f: PLR1702 측정값이 4에서 5로 나빠졌다"]


def test_baseline_name_uses_repo_relative_path(tmp_path):
    (tmp_path / "web" / "api").mkdir(parents=True)
    assert baseline_name(tmp_path / "web" / "api", tmp_path) == "web__api.json"
    with pytest.raises(ValueError):
        baseline_name(tmp_path, tmp_path)


def test_layer_rule_only_where_configured():
    assert has_layer_rule("[lint.flake8-tidy-imports.banned-api]\n")
    assert not has_layer_rule("[lint.mccabe]\nmax-complexity = 10\n")


def test_diagnostic_without_rule_code_is_a_parse_error():
    syntax = {"filename": "a.py", "code": None, "location": {"row": 3}, "message": "Expected an expression"}
    assert parse_errors([syntax, _v("a.py", "C901", 12, 1)]) == ["검사 불가 a.py:3 Expected an expression"]
    assert parse_errors([_v("a.py", "C901", 12, 1)]) == []


def test_tracked_files_include_folders_ruff_skips_by_default_and_korean_names(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    for name in ("dist/a.py", "venv/b.py", "build/c.py", "ok/한글.py", "ignored/d.py", "readme.md"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
    git("add", ".gitignore", "dist", "venv", "build")
    assert tracked_python_files(tmp_path) == ["build/c.py", "dist/a.py", "ok/한글.py", "venv/b.py"]
