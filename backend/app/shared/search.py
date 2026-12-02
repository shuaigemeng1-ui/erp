"""通用搜索与 LIKE 通配符安全转义工具。"""

from __future__ import annotations

LIKE_ESCAPE_CHAR = "\\"


def escape_like(value: str, *, escape_char: str = LIKE_ESCAPE_CHAR) -> str:
    """转义 SQL LIKE 中的 ``%``、``_`` 与转义符本身，防止用户输入通配符放大扫描。"""
    text = str(value or "")
    return (
        text.replace(escape_char, escape_char + escape_char)
        .replace("%", f"{escape_char}%")
        .replace("_", f"{escape_char}_")
    )


def build_like_pattern(keyword: str, *, prefix_only: bool = False) -> str:
    """构造安全的 LIKE 模式：支持前缀索引命中（``kw%``）或转义包含匹配（``%kw%``）。"""
    escaped = escape_like(keyword.strip())
    if prefix_only:
        return f"{escaped}%"
    return f"%{escaped}%"


__all__ = ["LIKE_ESCAPE_CHAR", "build_like_pattern", "escape_like"]
