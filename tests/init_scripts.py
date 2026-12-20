"""Shared helpers for the clickhouse-init script tests (stdlib only).

Imported by ``tests/test_clickhouse_init.py`` (splitter regression tests) and
``tests/test_init_scripts_integration.py`` (statement application fixture).
"""

import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
INIT_DIR = REPO_ROOT / 'clickhouse-init'


def strip_line_comments(sql: str) -> str:
    """Remove ``--`` line comments from a SQL script.

    The init scripts legitimately contain semicolons inside comments (for
    example the documented ``DROP VIEW ...;`` migration lines), so comments
    must be stripped before splitting on ``;``. String literals in these
    files never contain ``--``, which keeps the naive line scan safe here.
    """
    stripped = []
    for line in sql.splitlines():
        marker = line.find('--')
        if marker != -1:
            line = line[:marker]
        stripped.append(line)
    return '\n'.join(stripped)


def split_sql_statements(sql: str) -> list[str]:
    """Split a clickhouse-init script into executable statements.

    ``--`` line comments are stripped first; a naive ``sql.split(';')`` would
    cut statements open at every semicolon inside a comment.
    """
    parts = (stmt.strip() for stmt in strip_line_comments(sql).split(';'))
    return [stmt for stmt in parts if stmt]


def init_script_paths() -> list[pathlib.Path]:
    """All repo init scripts in file-name order (02..07; 01 lives upstream)."""
    return sorted(INIT_DIR.glob('*.sql'))
