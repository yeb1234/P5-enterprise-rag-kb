#!/usr/bin/env python3
"""文档链接与索引完整性检查（CI 用，仅依赖标准库）。

检查三件事：
1. 仓库内文档（排除本机运行/归档目录）的相对 Markdown 链接、图片与 HTML href/src 目标存在；
2. `docs/README.md` 是否覆盖 `docs/` 下全部主题/专题文档（`docs/reports/` 单独由报告索引负责）；
3. `docs/reports/README.md` 是否覆盖 `docs/reports/` 下全部报告。

用法：
    python scripts/check_docs.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]

# 本机运行数据、依赖、个人归档与本地截图迭代不进入文档门禁
SKIP_PARTS = {
    ".git",
    ".venv",
    ".mineru-env",
    "node_modules",
    ".data",
    "runtime",
    "__pycache__",
}
SKIP_REL_PREFIXES = (
    "delivery/career/",
    "docs/reports/ui/",
)

MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
HTML_ATTR_RE = re.compile(r"""(?:href|src)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")


def skipped(rel: str) -> bool:
    if any(part in SKIP_PARTS for part in Path(rel).parts):
        return True
    return rel.startswith(SKIP_REL_PREFIXES)


def iter_markdown() -> list[Path]:
    files: list[Path] = []
    for path in ROOT.rglob("*.md"):
        rel = path.relative_to(ROOT).as_posix()
        if skipped(rel):
            continue
        files.append(path)
    return sorted(files)


def strip_code(text: str) -> str:
    return INLINE_CODE_RE.sub("", FENCE_RE.sub("", text))


def extract_links(text: str) -> list[str]:
    clean = strip_code(text)
    links = MD_LINK_RE.findall(clean) + HTML_ATTR_RE.findall(clean)
    return [link.strip("<>") for link in links]


def normalize_target(raw: str) -> str | None:
    target = raw.strip()
    if not target or target.startswith("#"):
        return None
    lower = target.lower()
    if lower.startswith(("http://", "https://", "mailto:", "tel:", "data:", "javascript:")):
        return None
    if target.startswith("/"):
        # 仓库内绝对路径按仓库根解析（如 /docs/xxx）；不校验系统绝对路径
        target = target.lstrip("/")
    target = target.split("#", 1)[0].split("?", 1)[0]
    if not target:
        return None
    return unquote(target)


def check_links(md_files: list[Path]) -> list[str]:
    errors: list[str] = []
    for md in md_files:
        rel_md = md.relative_to(ROOT).as_posix()
        text = md.read_text(encoding="utf-8", errors="ignore")
        for raw in extract_links(text):
            if "{" in raw or "}" in raw or "<" in raw or ">" in raw:
                continue
            target = normalize_target(raw)
            if not target:
                continue
            if target.startswith("/") and not target.startswith(str(ROOT)):
                candidate = ROOT / target.lstrip("/")
            else:
                candidate = (md.parent / target).resolve()
            if not candidate.exists():
                errors.append(f"{rel_md}: 断链 -> {raw}")
    return errors


def linked_paths(index: Path) -> set[Path]:
    text = index.read_text(encoding="utf-8", errors="ignore")
    result: set[Path] = set()
    for raw in extract_links(text):
        target = normalize_target(raw)
        if not target:
            continue
        candidate = (index.parent / target).resolve()
        result.add(candidate)
    return result


def check_index(index_rel: str, scope_rel: str, exclude_prefixes: tuple[str, ...] = ()) -> list[str]:
    index = ROOT / index_rel
    scope = ROOT / scope_rel
    errors: list[str] = []
    if not index.exists():
        return [f"索引文件不存在: {index_rel}"]
    linked = linked_paths(index)
    for md in sorted(scope.rglob("*.md")):
        rel = md.relative_to(ROOT).as_posix()
        if md.resolve() == index.resolve():
            continue
        if any(rel.startswith(prefix) for prefix in exclude_prefixes):
            continue
        if md.resolve() not in linked:
            errors.append(f"{index_rel}: 漏索引 -> {rel}")
    return errors


def main() -> int:
    md_files = iter_markdown()
    errors: list[str] = []
    errors.extend(check_links(md_files))
    errors.extend(
        check_index(
            "docs/README.md",
            "docs",
            exclude_prefixes=("docs/reports/",),
        )
    )
    errors.extend(
        check_index(
            "docs/reports/README.md",
            "docs/reports",
            exclude_prefixes=("docs/reports/ui/",),
        )
    )
    if errors:
        print(f"文档检查失败，共 {len(errors)} 项：")
        for err in errors:
            print(f"  [FAIL] {err}")
        return 1
    print(f"文档检查通过：{len(md_files)} 篇 Markdown，链接无断链，docs 与 reports 索引完整。")
    return 0


if __name__ == "__main__":
    sys.exit(main())