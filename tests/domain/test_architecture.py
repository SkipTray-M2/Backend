"""AST-based Clean Architecture boundary tests for domain modules."""

import ast
from pathlib import Path
import pytest

BASE_DIR = Path(__file__).resolve().parents[2]
FORBIDDEN_ROOT_MODULES = {"django", "rest_framework", "supabase"}


def find_forbidden_imports(source: str, filename: str = "<string>") -> list[str]:
    """Return a list of forbidden root module names imported in `source`."""
    tree = ast.parse(source, filename=filename)
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_ROOT_MODULES:
                    violations.append(f"{filename}:{node.lineno} imports {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                root = node.module.split(".")[0]
                if root in FORBIDDEN_ROOT_MODULES:
                    violations.append(f"{filename}:{node.lineno} imports from {node.module}")
    return violations


def test_ast_scanner_detects_forbidden_imports_and_ignores_strings():
    clean_code = '''
"""This docstring mentions django, rest_framework, and supabase."""
import hmac
import hashlib
comment = "from django.db import models"
'''
    assert find_forbidden_imports(clean_code) == []

    dirty_code = """
import django
from rest_framework.exceptions import ValidationError
from supabase import create_client
"""
    violations = find_forbidden_imports(dirty_code)
    assert len(violations) == 3


def test_domain_layer_has_no_framework_or_supabase_imports():
    domain_dir = BASE_DIR / "backend" / "domain"
    if not domain_dir.exists():
        pytest.skip("backend/domain/ directory is not present in this flat Django layout.")

    all_violations: list[str] = []
    for py_file in sorted(domain_dir.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        all_violations.extend(find_forbidden_imports(source, str(py_file.relative_to(BASE_DIR))))

    assert all_violations == [], f"Forbidden imports in domain layer: {all_violations}"
