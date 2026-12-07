"""Deterministic checks for the research database and Excel export."""

from __future__ import annotations

import sys
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))

from db import DB_PATH, connect, load_keywords  # noqa: E402
from export_xlsx import XLSX_PATH, label_status, label_types  # noqa: E402
from normalize import split_keyword  # noqa: E402


def check():
    issues = []
    with connect() as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            issues.append(f"SQLite integrity_check: {integrity}")
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            issues.append(f"外键错误 {len(fk_errors)} 条")

        keywords = load_keywords()
        for keyword in keywords:
            row = conn.execute("SELECT keyword FROM search_tasks WHERE keyword = ?", (keyword,)).fetchone()
            if row is None:
                issues.append(f"关键词没有任务记录：{keyword}")
            sampled = conn.execute(
                "SELECT COUNT(*) AS n FROM search_results WHERE keyword = ?", (keyword,)
            ).fetchone()["n"]
            if sampled > 5:
                issues.append(f"{keyword} 抽样帖子 {sampled} 篇，超过 5 篇")

        duplicate_posts = conn.execute(
            "SELECT post_id, COUNT(*) AS n FROM posts GROUP BY post_id HAVING n > 1"
        ).fetchall()
        if duplicate_posts:
            issues.append(f"帖子主键重复 {len(duplicate_posts)} 个")
        duplicate_comments = conn.execute(
            "SELECT comment_id, COUNT(*) AS n FROM comments GROUP BY comment_id HAVING n > 1"
        ).fetchall()
        if duplicate_comments:
            issues.append(f"评论主键重复 {len(duplicate_comments)} 个")

        orphan_comments = conn.execute(
            """
            SELECT c.comment_id FROM comments c
            LEFT JOIN posts p ON p.post_id = c.post_id
            WHERE p.post_id IS NULL
            """
        ).fetchall()
        if orphan_comments:
            issues.append(f"评论没有有效帖子 {len(orphan_comments)} 条")

        bad_replies = conn.execute(
            """
            SELECT c.comment_id FROM comments c
            LEFT JOIN comments parent ON parent.comment_id = c.parent_comment_id
            WHERE c.parent_comment_id IS NOT NULL
              AND (parent.comment_id IS NULL OR parent.parent_comment_id IS NOT NULL)
            """
        ).fetchall()
        if bad_replies:
            issues.append(f"回复没有挂到有效一级评论 {len(bad_replies)} 条")

        for row in conn.execute(
            """
            SELECT post_id,
                   SUM(CASE WHEN parent_comment_id IS NULL AND (',' || sample_type || ',' LIKE '%,hot,%' OR ',' || sample_type || ',' LIKE '%,hot_visible,%') THEN 1 ELSE 0 END) AS hot_n,
                   SUM(CASE WHEN parent_comment_id IS NULL AND (',' || sample_type || ',' LIKE '%,latest,%' OR ',' || sample_type || ',' LIKE '%,latest_visible,%') THEN 1 ELSE 0 END) AS latest_n
            FROM comments
            GROUP BY post_id
            """
        ):
            if row["hot_n"] > 5:
                issues.append(f"帖子 {row['post_id']} 热门一级评论 {row['hot_n']} 条")
            if row["latest_n"] > 5:
                issues.append(f"帖子 {row['post_id']} 最新一级评论 {row['latest_n']} 条")

        for row in conn.execute(
            """
            SELECT parent_comment_id, COUNT(*) AS n
            FROM comments
            WHERE parent_comment_id IS NOT NULL
            GROUP BY parent_comment_id
            HAVING n > 5
            """
        ):
            issues.append(f"一级评论 {row['parent_comment_id']} 的回复有 {row['n']} 条")

        missing_posts = conn.execute(
            """
            SELECT p.post_id FROM posts p
            JOIN search_results r ON r.post_id = p.post_id AND r.status = 'completed'
            WHERE p.content IS NULL OR p.url IS NULL OR p.url = ''
            """
        ).fetchall()
        for row in missing_posts:
            issues.append(f"已完成帖子缺少正文或链接：{row['post_id']}")

        empty_comments = conn.execute(
            """
            SELECT comment_id, notes FROM comments
            WHERE content IS NULL OR content = ''
            """
        ).fetchall()
        for row in empty_comments:
            if row["notes"] and "没有文字" in row["notes"]:
                continue
            issues.append(f"评论正文为空：{row['comment_id']}")

        visible_without_note = conn.execute(
            """
            SELECT post_id FROM posts
            WHERE notes IS NULL OR (
                notes NOT LIKE '%hot_visible%' AND notes NOT LIKE '%latest_visible%' AND notes NOT LIKE '%可见%'
            )
            """
        ).fetchall()
        linked = conn.execute(
            """
            SELECT DISTINCT post_id FROM comments
            WHERE sample_type LIKE '%hot_visible%' OR sample_type LIKE '%latest_visible%'
            """
        ).fetchall()
        noted = {row["post_id"] for row in conn.execute("SELECT post_id, notes FROM posts")}
        for row in linked:
            notes = conn.execute("SELECT notes FROM posts WHERE post_id = ?", (row["post_id"],)).fetchone()["notes"] or ""
            if "可见" not in notes and "排序" not in notes:
                issues.append(f"帖子 {row['post_id']} 使用了可见范围排序，但备注没有记录限制")

    if not XLSX_PATH.exists():
        issues.append("Excel 尚未导出")
    else:
        issues.extend(compare_excel())
    return issues


def compare_excel():
    issues = []
    workbook = load_workbook(XLSX_PATH, read_only=True, data_only=True)
    with connect() as conn:
        posts = conn.execute("SELECT post_id, content, url FROM posts ORDER BY rowid").fetchall()
        excel_posts = list(workbook["帖子"].iter_rows(min_row=2, values_only=True))
        if len(excel_posts) != len(posts):
            issues.append(f"帖子表行数不一致：Excel {len(excel_posts)}，数据库 {len(posts)}")
        else:
            for excel_row, db_row in zip(excel_posts, posts):
                if str(excel_row[0] or "") != db_row["post_id"]:
                    issues.append(f"帖子ID不一致：{excel_row[0]} / {db_row['post_id']}")
                if (excel_row[3] or "") != (db_row["content"] or ""):
                    issues.append(f"帖子正文不一致：{db_row['post_id']}")
                if (excel_row[8] or "") != (db_row["url"] or ""):
                    issues.append(f"帖子链接不一致：{db_row['post_id']}")

        comments = conn.execute(
            """
            SELECT c.comment_id, c.content, c.sample_type, p.title
            FROM comments c JOIN posts p ON p.post_id = c.post_id
            ORDER BY c.rowid
            """
        ).fetchall()
        excel_comments = list(workbook["评论"].iter_rows(min_row=2, values_only=True))
        if len(excel_comments) != len(comments):
            issues.append(f"评论表行数不一致：Excel {len(excel_comments)}，数据库 {len(comments)}")
        else:
            for excel_row, db_row in zip(excel_comments, comments):
                if str(excel_row[0] or "") != db_row["comment_id"]:
                    issues.append(f"评论ID不一致：{excel_row[0]} / {db_row['comment_id']}")
                if (excel_row[4] or "") != (db_row["content"] or ""):
                    issues.append(f"评论原文不一致：{db_row['comment_id']}")
                if (excel_row[5] or "") != label_types(db_row["sample_type"]):
                    issues.append(f"评论类型不一致：{db_row['comment_id']}")

        results = conn.execute(
            "SELECT keyword, post_id, status FROM search_results ORDER BY rowid"
        ).fetchall()
        excel_results = list(workbook["搜索记录"].iter_rows(min_row=2, values_only=True))
        if len(excel_results) != len(results):
            issues.append(f"搜索记录行数不一致：Excel {len(excel_results)}，数据库 {len(results)}")
        else:
            for excel_row, db_row in zip(excel_results, results):
                target, intent = split_keyword(db_row["keyword"])
                if excel_row[0] != db_row["keyword"] or excel_row[1] != target or excel_row[2] != intent:
                    issues.append(f"搜索记录不一致：{db_row['keyword']} {db_row['post_id']}")
                if excel_row[6] != label_status(db_row["status"]):
                    issues.append(f"采集状态不一致：{db_row['keyword']} {db_row['post_id']}")
    workbook.close()
    return issues


if __name__ == "__main__":
    found = check()
    if not found:
        print("QC_OK")
    else:
        print(f"QC_ISSUES {len(found)}")
        for item in found:
            print(item)
        raise SystemExit(1)
