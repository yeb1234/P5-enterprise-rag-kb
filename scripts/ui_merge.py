#!/usr/bin/env python
"""把多份并行工作副本合并成一份一致的静态前端。

为什么需要它：index.html / style.css / app.js / i18n.js 是 4 个共享文件，多人同时改会互相覆盖。
所以每个并行组只在自己那一格里写，合并脚本按「可判定的边界」把改动收回来：

  index.html  → 按 <section id="view-x"> ... </section> 整块替换（同一块被两组改则报冲突）
  style.css   → 只取 /* >>> UI:Gx START >>> */ ... /* <<< UI:Gx END <<< */ 之间的内容
  i18n.js     → 同上（分组标记之间），并检查两组是否加了同一个中文 key
  app.js      → 行级三方合并：算出 base→组 的改动区间，区间互不重叠才应用，重叠即冲突退出
  docai.*     → 归属某一组，两组都改则冲突

用法：
  python scripts/ui_merge.py --base runtime/work/ui/base --out runtime/work/ui/dist \
      --groups g1=runtime/work/ui/g1,g2=runtime/work/ui/g2,g3=runtime/work/ui/g3

退出码：0 合并成功；1 有冲突（不会写半成品到 --out）。
"""
from __future__ import annotations

import argparse
import difflib
import os
import re
import shutil
import sys

SHARED = ["index.html", "style.css", "app.js", "i18n.js", "docai.css", "docai.js", "theme.js"]
SIDE_FILES = ["docai.css", "docai.js", "theme.js"]

SECTION_RE = re.compile(r'^\s*<section id="view-([a-z]+)"')


def read(path: str) -> str:
    # 统一成 \n 再比较：Windows 上 PowerShell 写出来的副本可能是 CRLF，
    # 不归一化会让「整篇都变了」从而误判成大范围冲突。仓库约定 LF。
    with open(path, "r", encoding="utf-8", newline=None) as fh:
        return fh.read()


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def split_sections(html: str):
    """返回 {view: (start_line_idx, end_line_idx_inclusive)}。

    视图段里的面板也是 <section class="panel">，所以必须按标签配对（数深度）来找结束行，
    不能"遇到第一个 </section> 就收尾"——那样会把嵌套面板之后的内容整段截掉。
    """
    lines = html.splitlines(keepends=True)
    marks = {}
    cur = None
    start = 0
    depth = 0
    for i, ln in enumerate(lines):
        opens = ln.count("<section")
        closes = ln.count("</section>")
        if cur is None:
            m = SECTION_RE.match(ln)
            if m:
                cur = m.group(1)
                start = i
                depth = opens - closes
                if depth <= 0:
                    marks[cur] = [start, i]
                    cur = None
            continue
        depth += opens - closes
        if depth <= 0:
            marks[cur] = [start, i]
            cur = None
    return lines, {k: (v[0], v[1]) for k, v in marks.items() if v[1] is not None}


def merge_index(base_text: str, group_texts: dict) -> tuple[str, list, list]:
    base_lines, base_marks = split_sections(base_text)
    applied, conflicts = {}, []
    owner = {}
    for g, txt in group_texts.items():
        g_lines, g_marks = split_sections(txt)
        for view, (s, e) in g_marks.items():
            if view not in base_marks:
                conflicts.append(f"[index] {g} 里有 base 不存在的 section: view-{view}")
                continue
            bs, be = base_marks[view]
            if g_lines[s:e + 1] == base_lines[bs:be + 1]:
                continue
            if view in owner:
                conflicts.append(f"[index] view-{view} 被 {owner[view]} 和 {g} 同时改")
                continue
            owner[view] = g
            applied[view] = g_lines[s:e + 1]
    if conflicts:
        return base_text, [], conflicts
    out = []
    i = 0
    view_of_line = {}
    for view, (s, e) in base_marks.items():
        for k in range(s, e + 1):
            view_of_line[k] = view
    while i < len(base_lines):
        v = view_of_line.get(i)
        if v and v in applied:
            out.extend(applied[v])
            i = base_marks[v][1] + 1
            continue
        out.append(base_lines[i])
        i += 1
    result = "".join(out)
    # 自校验：合并结果里每个被替换的视图段，必须与来源组逐行一致。
    # 这是防「嵌套 <section class="panel"> 把视图段截断」这类静默损坏的最后一道闸。
    chk_lines, chk_marks = split_sections(result)
    for view, g in owner.items():
        cs, ce = chk_marks.get(view, (None, None))
        if cs is None:
            conflicts.append(f"[index] 合并后找不到 view-{view}")
        elif chk_lines[cs:ce + 1] != applied[view]:
            conflicts.append(f"[index] view-{view} 合并后与 {g} 源码不一致（段边界被截断）")
    if conflicts:
        return base_text, [], conflicts
    return result, sorted(owner.items()), []


def extract_block(text: str, group: str) -> str | None:
    g = group.upper()
    start = f"/* >>> UI:{g} START >>> */"
    end = f"/* <<< UI:{g} END <<< */"
    if start not in text or end not in text:
        return None
    body = text.split(start, 1)[1].split(end, 1)[0]
    return body


def fill_block(text: str, group: str, body: str) -> str:
    g = group.upper()
    start = f"/* >>> UI:{g} START >>> */"
    end = f"/* <<< UI:{g} END <<< */"
    head, rest = text.split(start, 1)
    _, tail = rest.split(end, 1)
    return head + start + body + end + tail


def i18n_keys(body: str) -> list[str]:
    return re.findall(r"^\s*'([^']+)'\s*:", body, re.M)


def merge_appjs(base_text: str, group_texts: dict) -> tuple[str, list, list]:
    base = base_text.splitlines(keepends=True)
    ranges = []          # (start, end, group, new_lines)  end 为开区间，base 行号
    conflicts = []
    for g, txt in group_texts.items():
        other = txt.splitlines(keepends=True)
        sm = difflib.SequenceMatcher(a=base, b=other, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            ranges.append((i1, i2, g, other[j1:j2]))
    ranges.sort(key=lambda r: (r[0], r[1]))
    for idx in range(1, len(ranges)):
        p, c = ranges[idx - 1], ranges[idx]
        if c[0] < p[1] or (p[0] == p[1] == c[0] == c[1]):
            conflicts.append(f"[app.js] {p[2]}{p[0] + 1}-{p[1]} 与 {c[2]}{c[0] + 1}-{c[1]} 改动区间重叠")
    if conflicts:
        return base_text, [], conflicts
    out = []
    cur = 0
    for i1, i2, g, new in ranges:
        out.extend(base[cur:i1])
        out.extend(new)
        cur = i2
    out.extend(base[cur:])
    return "".join(out), [(g, i1, i2) for i1, i2, g, _ in ranges], []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--groups", required=True, help="g1=dir,g2=dir,...")
    args = ap.parse_args()

    groups = {}
    for item in args.groups.split(","):
        if not item.strip():
            continue
        name, d = item.split("=", 1)
        groups[name.strip()] = os.path.abspath(d.strip())

    base = os.path.abspath(args.base)
    out_dir = os.path.abspath(args.out)
    conflicts, notes = [], []

    def path(d, f):
        p = os.path.join(d, f)
        return p if os.path.isfile(p) else None

    texts = {}
    for f in SHARED:
        bp = path(base, f)
        if not bp:
            continue
        btxt = read(bp)
        gt = {}
        for g, d in groups.items():
            gp = path(d, f)
            if gp:
                gtxt = read(gp)
                if gtxt != btxt:
                    gt[g] = gtxt
        texts[f] = (btxt, gt)

    merged = {}

    # ---- index.html：按 section 整块替换 ----
    if "index.html" in texts:
        btxt, gt = texts["index.html"]
        res, applied, errs = merge_index(btxt, gt)
        conflicts += errs
        merged["index.html"] = res
        for view, g in applied:
            notes.append(f"[index] view-{view} ← {g}")

    # ---- style.css / i18n.js：分组标记内替换 ----
    for f in ("style.css", "i18n.js"):
        if f not in texts:
            continue
        btxt, gt = texts[f]
        res = btxt
        seen_keys = {}
        for g, gtxt in gt.items():
            body = extract_block(gtxt, g)
            if body is None:
                conflicts.append(f"[{f}] {g} 的副本里找不到 UI:{g} 标记")
                continue
            if not body.strip():
                notes.append(f"[{f}] {g} 未在标记内写内容（改动可能在标记外，已忽略）")
            if f == "i18n.js":
                # 同一个中文 key 被多组各写一份属并行施工的正常结果。
                # 只删除「整行就是一个 'k': 'v',」的重复行；一行多键、跨行长文案一律原样保留
                # （JS 对象字面量里重复键合法，后者覆盖前者，不会报语法错，比手工重建行安全）。
                kept = []
                single = re.compile(r"^\s*'([^']+)'\s*:\s*'.*',\s*$")
                for line in body.splitlines(keepends=True):
                    m = single.match(line.rstrip("\n"))
                    if m and m.group(1) in seen_keys:
                        prev_g, _ = seen_keys[m.group(1)]
                        notes.append(f"[i18n] '{m.group(1)}' 与 {prev_g} 重复，已删除 {g} 的重复行")
                        continue
                    if m:
                        seen_keys.setdefault(m.group(1), (g, ""))
                    kept.append(line)
                body = "".join(kept)
            res = fill_block(res, g, body)
            notes.append(f"[{f}] {g} 标记内 {len(body.splitlines())} 行" + (f" / {len(i18n_keys(body))} 键" if f == "i18n.js" else ""))
        # 标记外是否被偷改
        for g, gtxt in gt.items():
            a = extract_block(gtxt, g) or ""
            U = g.upper()
            body_no_block = gtxt.replace(f"/* >>> UI:{U} START >>> */" + a + f"/* <<< UI:{U} END <<< */", "")
            base_no_block = btxt.replace(f"/* >>> UI:{U} START >>> */" + (extract_block(btxt, g) or "") + f"/* <<< UI:{U} END <<< */", "")
            if body_no_block != base_no_block:
                notes.append(f"[{f}] ⚠ {g} 在分组标记之外也有改动（已忽略，请人工确认是否有意为之）")
        merged[f] = res

    # ---- app.js：行级三方 ----
    if "app.js" in texts:
        btxt, gt = texts["app.js"]
        res, hunks, errs = merge_appjs(btxt, gt)
        conflicts += errs
        merged["app.js"] = res
        for g, i1, i2 in hunks:
            notes.append(f"[app.js] {g} 改 base:{i1 + 1}-{i2}")

    # ---- 其余单属文件 ----
    for f in SIDE_FILES:
        if f not in texts:
            continue
        btxt, gt = texts[f]
        if len(gt) > 1:
            conflicts.append(f"[{f}] 被多组同时修改: {', '.join(gt)}")
        elif gt:
            merged[f] = list(gt.values())[0]
            notes.append(f"[{f}] ← {list(gt)[0]}")
        else:
            merged[f] = btxt

    print("== 合并计划 ==")
    for n in notes:
        print("  ", n)
    if conflicts:
        print("\n== 冲突（未写出）==")
        for c in conflicts:
            print("  !", c)
        return 1

    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    for f, txt in merged.items():
        write(os.path.join(out_dir, f), txt)
    for f in SHARED:
        if f not in merged and os.path.isfile(os.path.join(base, f)):
            shutil.copy2(os.path.join(base, f), os.path.join(out_dir, f))
    print(f"\n== 已写出 {len(merged)} 个文件 → {out_dir} ==")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
