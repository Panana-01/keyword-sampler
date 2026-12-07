"""Build research.xlsx from the SQLite database."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import TYPE_STRING
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

sys.path.insert(0, str(Path(__file__).resolve().parent))

from db import DB_PATH, LOG_PATH, connect  # noqa: E402
from normalize import split_keyword  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
XLSX_PATH = ROOT / "research.xlsx"

TYPE_LABELS = {
    "hot": "热门",
    "hot_visible": "可见范围热门",
    "latest": "最新",
    "latest_visible": "可见范围最新",
    "reply": "回复",
}
STATUS_LABELS = {
    "pending": "未开始",
    "in_progress": "正在执行",
    "completed": "已完成",
    "partial": "部分完成",
    "failed": "失败",
}

WRAP = Alignment(wrap_text=True, vertical="top")
HEADER_FONT = Font(bold=True)


def label_types(value):
    if not value:
        return ""
    return "、".join(TYPE_LABELS.get(part.strip(), part.strip()) for part in str(value).split(",") if part.strip())


def label_status(value):
    return STATUS_LABELS.get(value or "", value or "")


def author_label(value):
    if value is None:
        return ""
    return "是" if int(value) else "否"


def apply_header(sheet, widths):
    for cell in sheet[1]:
        cell.font = HEADER_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(widths))}{max(sheet.max_row, 1)}"
    sheet.row_dimensions[1].height = 22


def write_text(cell, value):
    if value is None:
        cell.value = None
        return
    cell.value = str(value)
    cell.data_type = TYPE_STRING
    cell.alignment = WRAP


def write_id(cell, value):
    cell.value = "" if value is None else str(value)
    cell.data_type = TYPE_STRING
    cell.number_format = "@"
    cell.alignment = WRAP


def write_int(cell, value):
    if value is None or value == "":
        cell.value = None
        return
    cell.value = int(value)
    cell.number_format = "0"
    cell.alignment = Alignment(vertical="top")


def write_link(cell, value):
    if not value:
        cell.value = None
        return
    cell.value = str(value)
    cell.hyperlink = str(value)
    cell.style = "Hyperlink"
    cell.alignment = WRAP


def keywords_for_posts(conn):
    rows = conn.execute(
        "SELECT post_id, keyword FROM search_results ORDER BY rowid"
    ).fetchall()
    grouped = {}
    for row in rows:
        grouped.setdefault(row["post_id"], [])
        if row["keyword"] not in grouped[row["post_id"]]:
            grouped[row["post_id"]].append(row["keyword"])
    return {post_id: "；".join(words) for post_id, words in grouped.items()}


def sheet_posts(workbook, conn):
    sheet = workbook.active
    sheet.title = "帖子"
    headers = ["帖子ID", "搜索关键词", "帖子标题", "帖子正文", "图片文字", "发布时间", "点赞数", "评论总数", "原始链接", "备注"]
    sheet.append(headers)
    keywords = keywords_for_posts(conn)
    rows = conn.execute(
        "SELECT post_id, title, content, image_text, date, likes, comments_count, url, notes FROM posts ORDER BY rowid"
    ).fetchall()
    for row in rows:
        sheet.append([None] * len(headers))
        excel_row = sheet.max_row
        values = [
            row["post_id"],
            keywords.get(row["post_id"], ""),
            row["title"],
            row["content"],
            row["image_text"],
            row["date"],
            row["likes"],
            row["comments_count"],
            row["url"],
            row["notes"],
        ]
        writers = [write_id, write_text, write_text, write_text, write_text, write_text, write_int, write_int, write_link, write_text]
        for column, writer, value in zip(range(1, 11), writers, values):
            writer(sheet.cell(excel_row, column), value)
    apply_header(sheet, [28, 36, 36, 60, 36, 16, 12, 12, 46, 46])


def sheet_comments(workbook, conn):
    sheet = workbook.create_sheet("评论")
    headers = [
        "评论ID", "所属帖子ID", "帖子标题", "搜索关键词", "评论原文", "评论类型", "发布时间", "点赞数",
        "是否为帖子作者", "所属一级评论ID", "所属一级评论原文", "回复目标评论ID", "原始帖子链接", "备注",
    ]
    sheet.append(headers)
    keywords = keywords_for_posts(conn)
    rows = conn.execute(
        """
        SELECT c.comment_id, c.post_id, p.title, c.content, c.sample_type, c.date, c.likes,
               c.is_author, c.parent_comment_id, parent.content AS parent_content,
               c.reply_to_comment_id, p.url, c.notes
        FROM comments c
        JOIN posts p ON p.post_id = c.post_id
        LEFT JOIN comments parent ON parent.comment_id = c.parent_comment_id
        ORDER BY p.rowid,
                 CASE WHEN c.parent_comment_id IS NULL THEN c.rowid ELSE parent.rowid END,
                 CASE WHEN c.parent_comment_id IS NULL THEN 0 ELSE 1 END,
                 c.rowid
        """
    ).fetchall()
    writers = [
        write_id, write_id, write_text, write_text, write_text, write_text, write_text, write_int,
        write_text, write_id, write_text, write_id, write_link, write_text,
    ]
    for row in rows:
        sheet.append([None] * len(headers))
        excel_row = sheet.max_row
        values = [
            row["comment_id"], row["post_id"], row["title"], keywords.get(row["post_id"], ""),
            row["content"], label_types(row["sample_type"]), row["date"], row["likes"],
            author_label(row["is_author"]), row["parent_comment_id"], row["parent_content"],
            row["reply_to_comment_id"], row["url"], row["notes"],
        ]
        for column, writer, value in zip(range(1, 15), writers, values):
            writer(sheet.cell(excel_row, column), value)
    apply_header(sheet, [28, 28, 32, 32, 56, 24, 16, 12, 16, 28, 40, 28, 42, 40])


def sheet_search(workbook, conn):
    sheet = workbook.create_sheet("搜索记录")
    headers = ["搜索关键词", "搜索对象", "搜索意图", "帖子ID", "帖子标题", "帖子链接", "采集状态", "备注"]
    sheet.append(headers)
    rows = conn.execute(
        """
        SELECT r.keyword, r.post_id, p.title, p.url, r.status, r.notes
        FROM search_results r
        JOIN posts p ON p.post_id = r.post_id
        ORDER BY r.rowid
        """
    ).fetchall()
    writers = [write_text, write_text, write_text, write_id, write_text, write_link, write_text, write_text]
    for row in rows:
        target, intent = split_keyword(row["keyword"])
        sheet.append([None] * len(headers))
        excel_row = sheet.max_row
        values = [row["keyword"], target, intent, row["post_id"], row["title"], row["url"], label_status(row["status"]), row["notes"]]
        for column, writer, value in zip(range(1, 9), writers, values):
            writer(sheet.cell(excel_row, column), value)
    apply_header(sheet, [28, 18, 18, 28, 36, 46, 14, 40])


def count_sample(conn, keyword, token):
    row = conn.execute(
        f"""
        SELECT COUNT(*) AS n
        FROM comments c
        JOIN search_results r ON r.post_id = c.post_id
        WHERE r.keyword = ?
          AND c.parent_comment_id IS NULL
          AND (
            ',' || c.sample_type || ',' LIKE '%,' || ? || ',%'
          )
        """,
        (keyword, token),
    ).fetchone()
    return row["n"]


def sheet_stats(workbook, conn):
    sheet = workbook.create_sheet("采集统计")
    headers = ["搜索关键词", "已抽样帖子数量", "成功采集帖子数量", "热门评论数量", "最新评论数量", "回复评论数量", "独立评论总数", "任务完成状态", "失败原因或采集限制"]
    sheet.append(headers)
    tasks = conn.execute("SELECT keyword, status, notes FROM search_tasks ORDER BY rowid").fetchall()
    for task in tasks:
        keyword = task["keyword"]
        sampled = conn.execute("SELECT COUNT(*) AS n FROM search_results WHERE keyword = ?", (keyword,)).fetchone()["n"]
        success = conn.execute(
            "SELECT COUNT(*) AS n FROM search_results WHERE keyword = ? AND status = 'completed'",
            (keyword,),
        ).fetchone()["n"]
        hot = count_sample(conn, keyword, "hot") + count_sample(conn, keyword, "hot_visible")
        latest = count_sample(conn, keyword, "latest") + count_sample(conn, keyword, "latest_visible")
        replies = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM comments c
            JOIN search_results r ON r.post_id = c.post_id
            WHERE r.keyword = ? AND c.parent_comment_id IS NOT NULL
            """,
            (keyword,),
        ).fetchone()["n"]
        distinct = conn.execute(
            """
            SELECT COUNT(DISTINCT c.comment_id) AS n
            FROM comments c
            JOIN search_results r ON r.post_id = c.post_id
            WHERE r.keyword = ?
            """,
            (keyword,),
        ).fetchone()["n"]
        sheet.append([None] * len(headers))
        excel_row = sheet.max_row
        values = [keyword, sampled, success, hot, latest, replies, distinct, label_status(task["status"]), task["notes"]]
        writers = [write_text, write_int, write_int, write_int, write_int, write_int, write_int, write_text, write_text]
        for column, writer, value in zip(range(1, 10), writers, values):
            writer(sheet.cell(excel_row, column), value)
    apply_header(sheet, [28, 18, 20, 16, 16, 16, 16, 16, 50])

    start = sheet.max_row + 2
    sheet.cell(start, 1, "总体统计").font = HEADER_FONT
    overall = [
        ("关键词总数", conn.execute("SELECT COUNT(*) AS n FROM search_tasks").fetchone()["n"]),
        ("已完成关键词数量", conn.execute("SELECT COUNT(*) AS n FROM search_tasks WHERE status = 'completed'").fetchone()["n"]),
        ("帖子采样总次数", conn.execute("SELECT COUNT(*) AS n FROM search_results").fetchone()["n"]),
        ("独立帖子数量", conn.execute("SELECT COUNT(*) AS n FROM posts").fetchone()["n"]),
        ("独立一级评论数量", conn.execute("SELECT COUNT(*) AS n FROM comments WHERE parent_comment_id IS NULL").fetchone()["n"]),
        ("独立回复评论数量", conn.execute("SELECT COUNT(*) AS n FROM comments WHERE parent_comment_id IS NOT NULL").fetchone()["n"]),
        ("独立评论总数", conn.execute("SELECT COUNT(*) AS n FROM comments").fetchone()["n"]),
    ]
    sheet.cell(start + 1, 1, "指标").font = HEADER_FONT
    sheet.cell(start + 1, 2, "数量").font = HEADER_FONT
    for offset, (label, value) in enumerate(overall, start=2):
        write_text(sheet.cell(start + offset, 1), label)
        write_int(sheet.cell(start + offset, 2), value)


def sheet_notes(workbook, conn):
    sheet = workbook.create_sheet("采集说明")
    sheet.append(["项目", "说明"])
    dates = []
    if LOG_PATH.exists():
        for line in LOG_PATH.read_text(encoding="utf-8").splitlines():
            if "采集日期" in line and line not in dates:
                dates.append(line.split("] ", 1)[-1])
    limitations = []
    for row in conn.execute("SELECT keyword, notes FROM search_tasks WHERE notes IS NOT NULL AND notes != ''"):
        limitations.append(f"{row['keyword']}：{row['notes']}")
    for row in conn.execute(
        """
        SELECT post_id, notes FROM posts
        WHERE notes IS NOT NULL AND notes != ''
          AND (notes LIKE '%排序%' OR notes LIKE '%无法%' OR notes LIKE '%未能%' OR notes LIKE '%可见%')
        """
    ):
        limitations.append(f"帖子 {row['post_id']}：{row['notes']}")
    rows = [
        ("采集日期", "\n".join(dates) or "见 collection.log"),
        ("帖子随机抽样规则", "每个关键词在默认综合排序下取前20篇非广告且可打开的不同帖子，再用 Python random.sample 无放回抽取5篇。候选不足5篇时全部采集。抽样结果立即写入数据库，中断后不重新抽样。"),
        ("热门评论采样规则", "若页面提供热门排序，按该排序取前5条一级评论，类型记为 hot。若没有可切换的热门排序，则按已加载可见评论的点赞数降序取前5条，类型记为 hot_visible。点赞相同则按可见顺序截取。不足5条按实际数量采集。不把默认展示顺序当成全站热门。"),
        ("最新评论采样规则", "若页面提供最新排序，按该排序取前5条一级评论，类型记为 latest。若没有可切换的最新排序，则按已加载可见评论的平台时间取最新5条，类型记为 latest_visible。不能代表全帖最新评论。不把默认展示顺序当成最新排序。"),
        ("回复评论采样规则", "对已采集的一级评论，按平台默认展示顺序展开回复，每条最多采集5条，类型记为 reply。同一条一级评论只采集一次回复，不继续向下递归。能识别回复目标时保存回复目标评论ID。"),
        ("数据缺失及排序限制", "\n".join(limitations) or "暂无"),
        ("各工作表统计口径", "帖子表一行一篇独立帖子，多个关键词合并在搜索关键词字段。评论表一行一条独立评论或回复，回复行带出所属一级评论原文。搜索记录一行表示一个关键词与一篇抽样帖子的关联。采集统计按关键词计数；热门和最新重叠时分别计入两类，独立评论总数只计一次。总体统计使用去重后的帖子和评论，不把各关键词数量直接相加。"),
        ("代表性说明", "这些数据是指定搜索结果范围内的探索性抽样，不能直接代表该平台的全部用户。"),
    ]
    for label, text in rows:
        sheet.append([None, None])
        excel_row = sheet.max_row
        write_text(sheet.cell(excel_row, 1), label)
        write_text(sheet.cell(excel_row, 2), text)
        sheet.row_dimensions[excel_row].height = 48
    apply_header(sheet, [28, 120])


def export_xlsx():
    workbook = Workbook()
    with connect() as conn:
        sheet_posts(workbook, conn)
        sheet_comments(workbook, conn)
        sheet_search(workbook, conn)
        sheet_stats(workbook, conn)
        sheet_notes(workbook, conn)
    workbook.save(XLSX_PATH)
    return XLSX_PATH


if __name__ == "__main__":
    print(export_xlsx())
