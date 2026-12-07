"""Deterministic normalization for collected post and comment fields."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta


SAMPLE_TYPE_ORDER = ["hot", "hot_visible", "latest", "latest_visible", "reply"]


def clean_text(value):
    if value is None:
        return None
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    if text.strip() == "":
        return ""
    return text


def parse_count(raw):
    """Return (integer or None, note or None). Unknown values stay empty."""
    if raw is None or isinstance(raw, bool):
        return None, None
    if isinstance(raw, int):
        return raw, None
    if isinstance(raw, float):
        return int(round(raw)), "计数由小数转换为整数"
    text = str(raw).strip().replace(",", "").replace("，", "").replace(" ", "")
    if text in {"", "-", "—", "赞", "点赞", "评论", "收藏", "转发"}:
        return None, None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)万", text)
    if match:
        return int(round(float(match.group(1)) * 10000)), "平台以“万”缩写显示，换算结果为近似值"
    match = re.fullmatch(r"(\d+(?:\.\d+)?)千", text)
    if match:
        return int(round(float(match.group(1)) * 1000)), "平台以“千”缩写显示，换算结果为近似值"
    match = re.fullmatch(r"(\d+(?:\.\d+)?)[wW]", text)
    if match:
        return int(round(float(match.group(1)) * 10000)), "平台以“w”缩写显示，换算结果为近似值"
    match = re.fullmatch(r"(\d+)", text)
    if match:
        return int(match.group(1)), None
    return None, f"无法解析数值“{raw}”"


def parse_display_date(raw, collect_date: date):
    """Return (stored date text or None, note or None)."""
    if raw is None:
        return None, None
    original = str(raw).strip()
    if original == "":
        return None, None
    text = re.sub(r"^(编辑于|发布于)\s*", "", original).strip()
    text = re.sub(
        r"^((?:刚刚|今天|昨天|前天)|(?:\d+\s*(?:分钟|小时|天)前)|(?:\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?)|(?:\d{1,2}[-/.]\d{1,2}))\s*[\u4e00-\u9fff]{2,8}$",
        r"\1",
        text,
    )

    match = re.fullmatch(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat(), None
        except ValueError:
            return text, f"原始时间“{text}”。无法转换为日期，采集日期 {collect_date.isoformat()}"

    if text in {"刚刚", "今天"}:
        return collect_date.isoformat(), f"原始时间“{text}”。按采集日期转换为当天"
    if text == "昨天":
        return (collect_date - timedelta(days=1)).isoformat(), f"原始时间“{text}”。按采集日期转换"
    if text == "前天":
        return (collect_date - timedelta(days=2)).isoformat(), f"原始时间“{text}”。按采集日期转换"

    match = re.fullmatch(r"(\d+)\s*天前", text)
    if match:
        converted = collect_date - timedelta(days=int(match.group(1)))
        return converted.isoformat(), f"原始时间“{text}”。按采集日期转换"
    if re.fullmatch(r"(\d+)\s*(?:小时|分钟)前", text):
        return collect_date.isoformat(), f"原始时间“{text}”。按采集日期转换为当天"

    match = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})", text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        try:
            candidate = date(collect_date.year, month, day)
        except ValueError:
            return text, f"原始时间“{text}”。无法转换为日期，采集日期 {collect_date.isoformat()}"
        if candidate > collect_date:
            try:
                candidate = date(collect_date.year - 1, month, day)
            except ValueError:
                return text, f"原始时间“{text}”。无法转换为日期，采集日期 {collect_date.isoformat()}"
        return candidate.isoformat(), f"原始时间“{text}”。缺少年份，按采集日期推定"

    return text, f"原始时间“{text}”。无法准确转换为日期，采集日期 {collect_date.isoformat()}"


def recency_minutes(raw, collect_dt: datetime):
    """Smaller means newer. None when the visible text cannot order the comment."""
    if raw is None:
        return None
    text = re.sub(r"^(编辑于|发布于)\s*", "", str(raw).strip()).strip()
    if text in {"刚刚", "今天"}:
        return 0
    if text == "昨天":
        return 24 * 60
    if text == "前天":
        return 2 * 24 * 60
    match = re.fullmatch(r"(\d+)\s*分钟前", text)
    if match:
        return int(match.group(1))
    match = re.fullmatch(r"(\d+)\s*小时前", text)
    if match:
        return int(match.group(1)) * 60
    match = re.fullmatch(r"(\d+)\s*天前", text)
    if match:
        return int(match.group(1)) * 24 * 60
    match = re.fullmatch(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?", text)
    if match:
        try:
            found = datetime(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
        return int((collect_dt - found).total_seconds() // 60)
    match = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})", text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        try:
            found = datetime(collect_dt.year, month, day)
        except ValueError:
            return None
        if found.date() > collect_dt.date():
            found = datetime(collect_dt.year - 1, month, day)
        return int((collect_dt - found).total_seconds() // 60)
    return None


def merge_sample_types(*values):
    found = []
    for value in values:
        if not value:
            continue
        for part in str(value).split(","):
            item = part.strip()
            if item and item not in found:
                found.append(item)
    found.sort(key=lambda item: SAMPLE_TYPE_ORDER.index(item) if item in SAMPLE_TYPE_ORDER else 99)
    return ",".join(found)


def synthetic_comment_id(post_id, parent_comment_id, content, date_text, ordinal):
    basis = "\n".join(
        [
            post_id or "",
            parent_comment_id or "",
            content or "",
            date_text or "",
            str(ordinal if ordinal is not None else ""),
        ]
    )
    digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:20]
    return f"syn_{digest}"


def append_note(existing, addition):
    if not addition:
        return existing
    addition = str(addition).strip()
    if not addition:
        return existing
    if not existing:
        return addition
    if addition in existing:
        return existing
    return existing.rstrip() + "\n" + addition


def split_keyword(keyword):
    parts = str(keyword).split(None, 1)
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], parts[1]
