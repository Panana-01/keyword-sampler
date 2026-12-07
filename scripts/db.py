"""SQLite storage for keyword sampling of posts and comments."""

from __future__ import annotations

import json
import random
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from normalize import (
    append_note,
    clean_text,
    merge_sample_types,
    parse_count,
    parse_display_date,
    recency_minutes,
    synthetic_comment_id,
)


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "research.db"
KEYWORDS_PATH = ROOT / "keywords.json"
LOG_PATH = ROOT / "collection.log"

TASK_STATUSES = {"pending", "in_progress", "completed", "partial", "failed"}
RESULT_STATUSES = {"pending", "in_progress", "completed", "partial", "failed"}


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(message):
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(f"[{now_iso()}] {message}\n")


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS search_tasks (
                keyword TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                notes TEXT
            );

            CREATE TABLE IF NOT EXISTS posts (
                post_id TEXT PRIMARY KEY,
                url TEXT,
                title TEXT,
                content TEXT,
                image_text TEXT,
                date TEXT,
                likes INTEGER,
                comments_count INTEGER,
                notes TEXT
            );

            CREATE TABLE IF NOT EXISTS comments (
                comment_id TEXT PRIMARY KEY,
                post_id TEXT NOT NULL,
                parent_comment_id TEXT,
                reply_to_comment_id TEXT,
                content TEXT,
                date TEXT,
                likes INTEGER,
                is_author INTEGER,
                sample_type TEXT,
                notes TEXT,
                FOREIGN KEY (post_id) REFERENCES posts(post_id),
                FOREIGN KEY (parent_comment_id) REFERENCES comments(comment_id),
                FOREIGN KEY (reply_to_comment_id) REFERENCES comments(comment_id)
            );

            CREATE TABLE IF NOT EXISTS search_results (
                keyword TEXT NOT NULL,
                post_id TEXT NOT NULL,
                status TEXT NOT NULL,
                notes TEXT,
                PRIMARY KEY (keyword, post_id),
                FOREIGN KEY (keyword) REFERENCES search_tasks(keyword),
                FOREIGN KEY (post_id) REFERENCES posts(post_id)
            );
            """
        )
    log(f"数据库已就绪 path={DB_PATH}")


def load_keywords():
    data = json.loads(KEYWORDS_PATH.read_text(encoding="utf-8"))
    cleaned = []
    for keyword in data.get("keywords", []):
        text = str(keyword).strip()
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned


def sync_keywords(collect_date: date | None = None):
    init_db()
    keywords = load_keywords()
    with connect() as conn:
        for keyword in keywords:
            row = conn.execute(
                "SELECT keyword FROM search_tasks WHERE keyword = ?", (keyword,)
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO search_tasks (keyword, status, notes) VALUES (?, 'pending', NULL)",
                    (keyword,),
                )
                log(f"新增任务 keyword={keyword} status=pending")
    if collect_date is not None:
        log(f"采集日期 {collect_date.isoformat()}")
    return keywords


def set_task_status(keyword, status, notes=None):
    if status not in TASK_STATUSES:
        raise ValueError(f"invalid task status: {status}")
    with connect() as conn:
        row = conn.execute(
            "SELECT notes FROM search_tasks WHERE keyword = ?", (keyword,)
        ).fetchone()
        if row is None:
            raise KeyError(keyword)
        conn.execute(
            "UPDATE search_tasks SET status = ?, notes = ? WHERE keyword = ?",
            (status, append_note(row["notes"], notes), keyword),
        )
    log(f"任务状态 keyword={keyword} status={status}" + (f" notes={notes}" if notes else ""))


def task_row(keyword):
    with connect() as conn:
        row = conn.execute(
            "SELECT keyword, status, notes FROM search_tasks WHERE keyword = ?",
            (keyword,),
        ).fetchone()
    return dict(row) if row else None


def keyword_results(keyword):
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT r.keyword, r.post_id, r.status, r.notes, p.url, p.title, p.content
            FROM search_results r
            JOIN posts p ON p.post_id = r.post_id
            WHERE r.keyword = ?
            ORDER BY r.rowid
            """,
            (keyword,),
        ).fetchall()
    return [dict(row) for row in rows]


def _insert_post_stub(conn, post):
    conn.execute(
        """
        INSERT INTO posts (post_id, url, title, content, image_text, date, likes, comments_count, notes)
        VALUES (?, ?, ?, NULL, NULL, NULL, NULL, NULL, NULL)
        ON CONFLICT(post_id) DO UPDATE SET
            url = COALESCE(posts.url, excluded.url),
            title = CASE
                WHEN posts.title IS NULL OR posts.title = '' THEN excluded.title
                ELSE posts.title
            END
        """,
        (post["post_id"], post.get("url"), clean_text(post.get("title"))),
    )


def sample_keyword(keyword, candidates, limit=5):
    """Persist one without-replacement sample. A saved sample is never redrawn."""
    existing = keyword_results(keyword)
    if existing:
        log(f"沿用已保存抽样 keyword={keyword} count={len(existing)}")
        return existing, False

    unique = []
    seen = set()
    for item in candidates:
        if item.get("is_ad"):
            continue
        post_id = str(item.get("post_id") or "").strip()
        url = str(item.get("url") or "").strip()
        if not post_id or not url or post_id in seen:
            continue
        seen.add(post_id)
        unique.append({"post_id": post_id, "url": url, "title": item.get("title") or ""})
        if len(unique) >= 20:
            break

    chosen = list(unique) if len(unique) <= limit else random.sample(unique, limit)
    with connect() as conn:
        task = conn.execute(
            "SELECT keyword FROM search_tasks WHERE keyword = ?", (keyword,)
        ).fetchone()
        if task is None:
            raise KeyError(keyword)
        for item in chosen:
            _insert_post_stub(conn, item)
            conn.execute(
                "INSERT INTO search_results (keyword, post_id, status, notes) VALUES (?, ?, 'pending', NULL)",
                (keyword, item["post_id"]),
            )
    ids = ",".join(item["post_id"] for item in chosen)
    log(f"抽样已保存 keyword={keyword} pool={len(unique)} sampled={len(chosen)} post_ids={ids}")
    return keyword_results(keyword), True


def _prefer_text(old, new):
    if new is None:
        return old
    if old is None or old == "":
        return new
    if new == "":
        return old
    if len(new) >= len(old):
        return new
    return old


def _merge_post(conn, post, collect_date: date):
    notes = []
    raw_date = post.get("date_raw", post.get("date"))
    stored_date, date_note = parse_display_date(raw_date, collect_date)
    if date_note:
        notes.append(date_note)
    raw_likes = post.get("likes_raw", post.get("likes"))
    likes, likes_note = parse_count(raw_likes)
    if likes_note and raw_likes not in (None, ""):
        notes.append("点赞数：" + likes_note)
    raw_comments = post.get("comments_count_raw", post.get("comments_count"))
    comments_count, comments_note = parse_count(raw_comments)
    if comments_note and raw_comments not in (None, ""):
        notes.append("评论总数：" + comments_note)
    if post.get("notes"):
        notes.append(post["notes"])

    current = conn.execute("SELECT * FROM posts WHERE post_id = ?", (post["post_id"],)).fetchone()
    if current is None:
        conn.execute(
            """
            INSERT INTO posts (
                post_id, url, title, content, image_text, date, likes, comments_count, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                post["post_id"],
                post.get("url"),
                clean_text(post.get("title")),
                clean_text(post.get("content")) if "content" in post else None,
                clean_text(post.get("image_text")) if "image_text" in post else None,
                stored_date,
                likes,
                comments_count,
                append_note(None, "\n".join(note for note in notes if note)),
            ),
        )
        return

    content = current["content"]
    if "content" in post and post.get("content") is not None:
        content = _prefer_text(current["content"], clean_text(post.get("content")))
    image_text = current["image_text"]
    if "image_text" in post and post.get("image_text") is not None:
        image_text = _prefer_text(current["image_text"], clean_text(post.get("image_text")))
    date_value = current["date"]
    if stored_date and (not date_value or (len(stored_date) == 10 and len(str(date_value)) != 10)):
        date_value = stored_date
    conn.execute(
        """
        UPDATE posts
        SET url = ?, title = ?, content = ?, image_text = ?, date = ?, likes = ?, comments_count = ?, notes = ?
        WHERE post_id = ?
        """,
        (
            current["url"] or post.get("url"),
            _prefer_text(current["title"], clean_text(post.get("title"))),
            content,
            image_text,
            date_value,
            current["likes"] if likes is None else likes,
            current["comments_count"] if comments_count is None else comments_count,
            append_note(current["notes"], "\n".join(note for note in notes if note)),
            post["post_id"],
        ),
    )


def _comment_identity(item, post_id, parent_id, ordinal):
    platform_id = str(item.get("comment_id") or "").strip()
    if platform_id:
        return platform_id, None
    content = clean_text(item.get("content")) or ""
    date_text = str(item.get("date_raw") or item.get("date") or "")
    return (
        synthetic_comment_id(post_id, parent_id, content, date_text, ordinal),
        "comment_id 为程序根据帖子、所属评论、原文、时间和出现顺序生成的稳定替代ID，并非平台官方ID",
    )


def _prepare_comment(item, post_id, parent_id, ordinal, collect_date: date):
    comment_id, synthetic_note = _comment_identity(item, post_id, parent_id, ordinal)
    notes = []
    if synthetic_note:
        notes.append(synthetic_note)
    raw_date = item.get("date_raw", item.get("date"))
    stored_date, date_note = parse_display_date(raw_date, collect_date)
    if date_note:
        notes.append(date_note)
    raw_likes = item.get("likes_raw", item.get("likes"))
    likes, likes_note = parse_count(raw_likes)
    if likes_note and raw_likes not in (None, ""):
        notes.append("点赞数：" + likes_note)
    if item.get("notes"):
        notes.append(item["notes"])
    is_author = item.get("is_author")
    author_value = None if is_author is None else (1 if bool(is_author) else 0)
    reply_to = str(item.get("reply_to_comment_id") or "").strip() or None
    sample_type = merge_sample_types(
        item.get("sample_type"),
        ",".join(item.get("sample_types") or []),
    )
    return {
        "comment_id": comment_id,
        "post_id": post_id,
        "parent_comment_id": parent_id,
        "reply_to_comment_id": reply_to,
        "content": clean_text(item.get("content")),
        "date": stored_date,
        "likes": likes,
        "is_author": author_value,
        "sample_type": sample_type,
        "notes": append_note(None, "\n".join(notes)),
        "replies": item.get("replies") or [],
    }


def _upsert_comment(conn, comment):
    current = conn.execute(
        "SELECT * FROM comments WHERE comment_id = ?", (comment["comment_id"],)
    ).fetchone()
    reply_to = comment["reply_to_comment_id"]
    if reply_to:
        exists = conn.execute(
            "SELECT 1 FROM comments WHERE comment_id = ?", (reply_to,)
        ).fetchone()
        if exists is None:
            reply_to = None
            comment["notes"] = append_note(comment["notes"], "回复目标评论未纳入已保存评论，回复目标评论ID留空")

    if current is None:
        conn.execute(
            """
            INSERT INTO comments (
                comment_id, post_id, parent_comment_id, reply_to_comment_id,
                content, date, likes, is_author, sample_type, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                comment["comment_id"],
                comment["post_id"],
                comment["parent_comment_id"],
                reply_to,
                comment["content"],
                comment["date"],
                comment["likes"],
                comment["is_author"],
                comment["sample_type"],
                comment["notes"],
            ),
        )
        return

    is_author = current["is_author"]
    if comment["is_author"] is not None:
        is_author = comment["is_author"] if is_author is None else max(is_author, comment["is_author"])
    kept_reply = current["reply_to_comment_id"] or reply_to
    conn.execute(
        """
        UPDATE comments
        SET content = ?, date = ?, likes = ?, is_author = ?, sample_type = ?, notes = ?, reply_to_comment_id = ?
        WHERE comment_id = ?
        """,
        (
            _prefer_text(current["content"], comment["content"]),
            current["date"] or comment["date"],
            current["likes"] if comment["likes"] is None else comment["likes"],
            is_author,
            merge_sample_types(current["sample_type"], comment["sample_type"]),
            append_note(current["notes"], comment["notes"]),
            kept_reply,
            comment["comment_id"],
        ),
    )


def _latest_sort_key(item, collect_dt: datetime):
    """Smaller means newer. Platform timestamps outrank displayed relative text."""
    ms = item.get("create_time_ms")
    if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0:
        return -int(ms)
    return recency_minutes(item.get("date_raw", item.get("date")), collect_dt)


def select_visible_comments(visible, collect_dt: datetime):
    """Rank visible comments only when likes or timestamps can actually order them."""
    notes = [
        f"评论区未提供可切换的热门或最新排序。已加载可见一级评论 {len(visible)} 条，只在这些评论中比较，不能代表全帖排序。"
    ]
    hot_rows = []
    latest_rows = []
    for index, item in enumerate(visible):
        likes, _ = parse_count(item.get("likes_raw", item.get("likes")))
        hot_rows.append((likes, index, item))
        latest_rows.append((_latest_sort_key(item, collect_dt), index, item))

    hot = []
    if any(row[0] is not None for row in hot_rows):
        known = [row for row in hot_rows if row[0] is not None]
        known.sort(key=lambda row: (-row[0], row[1]))
        hot = [row[2] for row in known[:5]]
        if any(row[0] is None for row in hot_rows):
            notes.append("部分可见评论没有点赞数，未纳入热门候选。")
        notes.append("未确认平台热门排序，热门评论按可见范围内点赞数降序选取，采样类型为 hot_visible。点赞数相同的评论按可见顺序截取。")
    else:
        notes.append("可见评论无法可靠获取点赞数，未把默认展示顺序认定为热门排序。")

    latest = []
    if any(row[0] is not None for row in latest_rows):
        known = [row for row in latest_rows if row[0] is not None]
        known.sort(key=lambda row: (row[0], row[1]))
        latest = [row[2] for row in known[:5]]
        if any(row[0] is None for row in latest_rows):
            notes.append("部分可见评论无法判断发布时间，未纳入最新候选。")
        notes.append("未确认平台最新排序，最新评论按可见范围内可解析时间选取，采样类型为 latest_visible。")
    else:
        notes.append("可见评论无法可靠判断发布时间，未把默认展示顺序认定为最新排序。")
    return hot, latest, notes


def _comment_key(item):
    platform_id = str(item.get("comment_id") or "").strip()
    if platform_id:
        return "id:" + platform_id
    return "raw:" + json.dumps(
        {
            "content": item.get("content"),
            "date": item.get("date_raw", item.get("date")),
            "likes": item.get("likes_raw", item.get("likes")),
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def save_post_collection(keyword, payload, collect_date: date):
    """Save one post, its comments, and replies in a single transaction."""
    post = dict(payload["post"])
    post_id = str(post["post_id"]).strip()
    post["post_id"] = post_id
    status = payload.get("status") or "completed"
    if status not in RESULT_STATUSES:
        raise ValueError(status)

    raw_comments = list(payload.get("comments") or [])
    limitations = list(payload.get("limitations") or [])
    if payload.get("visible_comments") is not None and not payload.get("comments"):
        collect_dt = datetime.combine(collect_date, datetime.now().time())
        hot, latest, visible_notes = select_visible_comments(payload["visible_comments"], collect_dt)
        limitations.extend(visible_notes)
        merged = {}
        replies_by_id = payload.get("replies_by_id") or {}
        for item in hot:
            bucket = merged.setdefault(_comment_key(item), dict(item))
            bucket.setdefault("sample_types", [])
            if "hot_visible" not in bucket["sample_types"]:
                bucket["sample_types"].append("hot_visible")
        for item in latest:
            bucket = merged.setdefault(_comment_key(item), dict(item))
            bucket.setdefault("sample_types", [])
            if "latest_visible" not in bucket["sample_types"]:
                bucket["sample_types"].append("latest_visible")
        for bucket in merged.values():
            replies = replies_by_id.get(bucket.get("comment_id")) or bucket.get("replies") or []
            if replies and not bucket.get("replies"):
                bucket["replies"] = replies
        raw_comments = list(merged.values())

    if limitations:
        post["notes"] = append_note(post.get("notes"), "\n".join(limitations))

    saved_comments = 0
    with connect() as conn:
        try:
            conn.execute("BEGIN")
            _merge_post(conn, post, collect_date)
            prepared = [
                _prepare_comment(item, post_id, None, ordinal, collect_date)
                for ordinal, item in enumerate(raw_comments)
            ]
            for comment in prepared:
                _upsert_comment(conn, comment)
                saved_comments += 1
            for comment in prepared:
                for reply_ordinal, reply in enumerate(comment["replies"][:5]):
                    prepared_reply = _prepare_comment(
                        reply, post_id, comment["comment_id"], reply_ordinal, collect_date
                    )
                    prepared_reply["sample_type"] = merge_sample_types(prepared_reply["sample_type"], "reply")
                    _upsert_comment(conn, prepared_reply)
                    saved_comments += 1
            exists = conn.execute(
                "SELECT notes FROM search_results WHERE keyword = ? AND post_id = ?",
                (keyword, post_id),
            ).fetchone()
            if exists is None:
                conn.execute(
                    "INSERT INTO search_results (keyword, post_id, status, notes) VALUES (?, ?, ?, ?)",
                    (keyword, post_id, status, payload.get("result_notes")),
                )
            else:
                conn.execute(
                    "UPDATE search_results SET status = ?, notes = ? WHERE keyword = ? AND post_id = ?",
                    (
                        status,
                        append_note(exists["notes"], payload.get("result_notes")),
                        keyword,
                        post_id,
                    ),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    log(
        f"已保存帖子 keyword={keyword} post_id={post_id} status={status} comments_and_replies={saved_comments}"
    )
    return {"post_id": post_id, "saved_comments": saved_comments, "status": status}


def mark_result(keyword, post_id, status, notes=None):
    if status not in RESULT_STATUSES:
        raise ValueError(status)
    with connect() as conn:
        current = conn.execute(
            "SELECT notes FROM search_results WHERE keyword = ? AND post_id = ?",
            (keyword, post_id),
        ).fetchone()
        if current is None:
            raise KeyError((keyword, post_id))
        conn.execute(
            "UPDATE search_results SET status = ?, notes = ? WHERE keyword = ? AND post_id = ?",
            (status, append_note(current["notes"], notes), keyword, post_id),
        )
    log(f"帖子状态 keyword={keyword} post_id={post_id} status={status}" + (f" notes={notes}" if notes else ""))


def post_is_complete(post_id):
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM search_results WHERE post_id = ? AND status = 'completed'",
            (post_id,),
        ).fetchone()
    return bool(row and row["n"])


def reuse_completed_post(keyword, post_id):
    mark_result(keyword, post_id, "completed", "复用其他关键词已完整采集的帖子及评论")
    log(f"复用帖子 keyword={keyword} post_id={post_id}")
