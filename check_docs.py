# -*- coding: utf-8 -*-
"""文档一致性校验：README / PROJECT / update 的交叉引用、最新条目与本地链接。

本项目无版本号体系（按日期 + 轮次迭代），因此校验：
1. README ↔ PROJECT ↔ update 的互相引用文案存在；
2. update.md 顶部「当前状态」行带最新条目的日期；
3. 三份文档中的本地 Markdown 链接目标都存在。
用法：``py check_docs.py``；返回 0 表示一致，1 表示有不一致项。
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
DOCS = ("README.md", "PROJECT.md", "update.md")


def collect_issues() -> list[str]:
    issues: list[str] = []
    texts: dict[str, str] = {}
    for name in DOCS:
        try:
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                texts[name] = f.read()
        except OSError as e:
            issues.append("读不到 %s：%s" % (name, e))
    if issues:
        return issues

    for name, targets in (("README.md", ("PROJECT.md", "update.md")),
                          ("PROJECT.md", ("README.md",))):
        for t in targets:
            if t not in texts[name]:
                issues.append("%s 缺少对 %s 的引用" % (name, t))

    upd = texts["update.md"]
    cur = re.search(r"^- 当前状态：(.+)$", upd, re.M)
    heads = re.findall(r"^## (\d{4}-\d{2}-\d{2})：(.+)$", upd, re.M)
    if not cur:
        issues.append("update.md 找不到「- 当前状态：…」行")
    if not heads:
        issues.append("update.md 找不到「## YYYY-MM-DD：…」条目")
    if cur and heads:
        newest_date, newest_title = heads[0]
        if newest_date not in cur.group(1):
            issues.append("update.md「当前状态」未包含最新条目日期 %s" % newest_date)
        all_dates = [d for d, _ in heads]
        if newest_date != max(all_dates):
            issues.append("update.md 最新条目日期 %s 不是最大日期 %s（应新在前）"
                          % (newest_date, max(all_dates)))
        if newest_title[:6] not in cur.group(1):
            issues.append("update.md「当前状态」未提到最新条目主题「%s」" % newest_title)

    for name, text in texts.items():
        for m in re.finditer(r"\[[^\]]*\]\(([^)]+)\)", text):
            url = m.group(1).split("#")[0].strip()
            if not url or url.startswith(("http://", "https://", "mailto:")):
                continue
            if not os.path.exists(os.path.join(ROOT, url)):
                issues.append("%s 的本地链接目标不存在：%s" % (name, url))
    return issues


def main() -> int:
    issues = collect_issues()
    if issues:
        for x in issues:
            print("[FAIL] %s" % x)
        print("文档一致性：%d 项不一致" % len(issues))
        return 1
    print("文档一致性：OK（无版本号体系；引用 / 最新条目 / 本地链接均一致）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
