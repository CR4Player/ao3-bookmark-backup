"""Bookmark scraping, work fetching, and incremental archive execution (Layer 4)."""

from __future__ import annotations

import contextlib
import html as html_mod
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote

from ao3_content import paragraphs
from ao3_diff import Export, TAG_FIELDS, WORK_FIELDS, metadata_changes, read_work_page
from ao3_http import (
    COOKIE_FILE_NAME,
    AO3Client,
    CookieExpiredError,
    atomic_write,
    is_logged_in_html,
    touch_marker,
)
from ao3_legacy import (
    now_iso,
    record_change as _legacy_record_change,
    revision_key,
    save_state,
    slugify,
    strip_html_paragraphs,
    strip_tags,
    ts_iso,
)
from ao3_store import (
    BACKUP_LOG,
    HISTORY_MODES,
    Archive,
    BackupSettings,
    compute_next_runs,
    missing_attachments,
    resolve_schedule,
    snapshot,
    work_files,
    work_sources,
)
import ao3_translate


__version__ = "2.1.1"
log = logging.getLogger("ao3")


# --------------------------------------------------------------------------
# 环境变量 & 运行配置
# --------------------------------------------------------------------------
def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_bool(name: str, default: bool = False) -> bool:
    v = env(name, "").lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "y", "on")


def env_int(name: str, default: int) -> int:
    v = env(name, "")
    if not v:
        return default
    try:
        return int(v)
    except ValueError as exc:
        raise SystemExit(f"环境变量 {name}={v!r} 不是有效整数") from exc


def env_float(name: str, default: float) -> float:
    v = env(name, "")
    if not v:
        return default
    try:
        return float(v)
    except ValueError as exc:
        raise SystemExit(f"环境变量 {name}={v!r} 不是有效数字") from exc


@dataclass
class Config:
    bookmark_user: str
    out_dir: Path
    user: str = ""
    password: str = ""
    delay: float = 1.5
    timeout: int = 60
    retries: int = 4
    max_pages: int = 200
    max_downloads: int = 0
    stop_after_idle_pages: int = 0
    max_errors: int = 5
    keep_versions: bool = True
    run_at: str = "03:30"
    interval: Optional[timedelta] = None
    once: bool = False
    dry_run: bool = False
    run_on_start: bool = True
    prefer_ipv4: bool = True
    formats: tuple[str, ...] = ("html",)
    refresh_content: bool = False
    auth_mode: str = ""
    sync_history: bool = False
    history_mode: str = "metadata"
    history_max_pages: int = 200
    history_stop_after_idle_pages: int = 3
    history_only: bool = False

    @property
    def cookie_file(self) -> Path:
        return self.out_dir / COOKIE_FILE_NAME

    @property
    def setup_pending_file(self) -> Path:
        return self.out_dir / ".setup_pending"

    @property
    def works_dir(self) -> Path:
        return self.out_dir / "works"

    @property
    def versions_dir(self) -> Path:
        return self.out_dir / "versions"

    @property
    def state_file(self) -> Path:
        return self.out_dir / "state.json"

    @property
    def log_file(self) -> Path:
        return self.out_dir / BACKUP_LOG

    @property
    def running_file(self) -> Path:
        return self.out_dir / ".running"

    @property
    def last_run_file(self) -> Path:
        return self.out_dir / ".last_run"

    @property
    def lock_file(self) -> Path:
        return self.out_dir / ".backup.lock"


# --------------------------------------------------------------------------
# 解析书签页 & 阅读历史页
# --------------------------------------------------------------------------
BLURB_TAG = re.compile(r'<li\b[^>]*\bid="bookmark_(\d+)"[^>]*>', re.S)
READING_BLURB_TAG = re.compile(
    r'<li\b(?=(?:[^>]*\bclass=["\'][^"\']*\breading\b[^"\']*\bblurb\b))[^>]*>',
    re.S,
)
WORK_ID_ATTR = re.compile(r'\bid=["\']work_(\d+)["\']')
LIST_END = re.compile(
    r'<!--\s*/content\s*-->|<ol\b[^>]*\bclass="[^"]*\bpagination\b|<div\b[^>]*\bid="dynamic-bookmark',
    re.S,
)
KIND_ID = re.compile(r"\b(work|series|external_work)-(\d+)")
UPDATED = re.compile(r"<!--\s*updated_at=(\d+)\s*-->")
HEADING = re.compile(r'<h4 class="heading">(.*?)</h4>', re.S)
WORK_TITLE = re.compile(r'<a href="/works/\d+">(.*?)</a>', re.S)
ANY_TITLE = re.compile(r'<a href="/(?:works|series|external_works)/\d+">(.*?)</a>', re.S)
AUTHOR_LINK = re.compile(r'<a\b[^>]*\brel="author"[^>]*>(.*?)</a>', re.S)
FANDOMS_BLOCK = re.compile(r'<h5 class="fandoms heading">(.*?)</h5>', re.S)
TAG_LINK = re.compile(r'<a\b[^>]*\bclass="tag"[^>]*>(.*?)</a>', re.S)
REL_LI = re.compile(
    r'<li\b[^>]*\bclass=["\'][^"\']*\brelationships\b[^"\']*["\'][^>]*>(.*?)</li>', re.S
)
CHAR_LI = re.compile(
    r'<li\b[^>]*\bclass=["\'][^"\']*\bcharacters\b[^"\']*["\'][^>]*>(.*?)</li>', re.S
)
WARN_LI = re.compile(
    r'<li\b[^>]*\bclass=["\'][^"\']*\bwarnings\b[^"\']*["\'][^>]*>(.*?)</li>', re.S
)
FREEFORM_LI = re.compile(
    r'<li\b[^>]*\bclass=["\'][^"\']*\bfreeforms\b[^"\']*["\'][^>]*>(.*?)</li>', re.S
)
REQ_TAGS_UL = re.compile(
    r'<ul\b[^>]*\bclass=["\'][^"\']*\brequired-tags\b[^"\']*["\'][^>]*>(.*?)</ul>', re.S
)
LANG_DD = re.compile(r'<dd\b[^>]*\bclass=["\'][^"\']*\blanguage\b[^"\']*["\'][^>]*>(.*?)</dd>', re.S)
WORDS_DD = re.compile(r'<dd class="words">(.*?)</dd>', re.S)
CHAPTERS_DD = re.compile(r'<dd class="chapters">(.*?)</dd>', re.S)
SUMMARY_BQ = re.compile(r'<blockquote class="userstuff summary">(.*?)</blockquote>', re.S)
DATETIME = re.compile(r'<p class="datetime">(.*?)</p>', re.S)
# 登录查看自己的书签时 AO3 会渲染为 class="own user module group"
USER_MOD = re.compile(r'<div class="(?:[^"]*\s)?user module group">', re.S)
BM_TAGS_UL = re.compile(r'<ul class="meta tags commas">(.*?)</ul>', re.S)
BM_NOTES_BQ = re.compile(r'<blockquote class="userstuff notes">(.*?)</blockquote>', re.S)
VIEWED_HEADING = re.compile(
    r'<h4\b[^>]*\bclass=["\'][^"\']*\bviewed\b[^"\']*["\'][^>]*>(.*?)</h4>', re.S
)
NAV_READINGS_USER = re.compile(r'href=["\']/users/([^/"\'?#]+)/readings["\']', re.I)
PAGINATION_NEXT_LINK = re.compile(
    r'<li\b[^>]*\bclass=["\'][^"\']*\bnext\b[^"\']*["\'][^>]*>\s*<a\b|'
    r'<a\b[^>]*\bclass=["\'][^"\']*\bnext\b[^"\']*["\']|'
    r'<a\b[^>]*\brel=["\']?next\b|'
    r'<a\b[^>]*\bhref=["\'][^"\']*[?&]page=\d+[^"\']*>[^<]*Next',
    re.S | re.I,
)
PAGINATION_NEXT_DISABLED = re.compile(
    r'<li\b[^>]*\bclass=["\'][^"\']*\bnext\b[^"\']*["\'][^>]*>\s*<span\b|'
    r'<li\b[^>]*\bclass=["\'][^"\']*\bdisabled\b[^"\']*\bnext\b|'
    r'<li\b[^>]*\bclass=["\'][^"\']*\bnext\b[^"\']*\bdisabled\b',
    re.S | re.I,
)


def has_next_page(page: str, total_li: int, current_page: int = 1) -> bool:
    """综合判断 AO3 书签页是否还有下一页。"""
    if total_li == 0:
        return False

    if PAGINATION_NEXT_DISABLED.search(page):
        return False

    m_next = re.search(
        r'<li\b[^>]*\bclass=["\'][^"\']*\bnext\b[^"\']*["\'][^>]*>\s*'
        r'<a\b[^>]*\bhref=["\'][^"\']*[?&]page=(\d+)',
        page,
        re.I,
    )
    if m_next:
        return int(m_next.group(1)) > current_page

    if re.search(r'href=["\'][^"\']*[?&]page=' + str(current_page + 1) + r'\b', page):
        return True

    if PAGINATION_NEXT_LINK.search(page):
        return True

    if total_li < 20:
        return False

    return True


def _extract_tags(html_fragment: str) -> list[str]:
    return [t for raw in TAG_LINK.findall(html_fragment) if (t := strip_tags(raw))]


def extract_logged_in_user(page: str) -> str:
    m = NAV_READINGS_USER.search(page)
    return unquote(m.group(1)).strip() if m else ""


def _parse_required_tags(head: str) -> tuple[str, list[str]]:
    rating = ""
    categories: list[str] = []
    m_req = REQ_TAGS_UL.search(head)
    if not m_req:
        return rating, categories
    block = m_req.group(1)
    for attrs in re.findall(r'<span\b([^>]*)>', block, re.S | re.I):
        m_cls = re.search(r'\bclass=["\']([^"\']*)["\']', attrs, re.I)
        m_title = re.search(r'\btitle=["\']([^"\']*)["\']', attrs, re.I)
        if not (m_cls and m_title):
            continue
        classes = set(m_cls.group(1).split())
        title_val = html_mod.unescape(m_title.group(1)).strip()
        if not title_val:
            continue
        if "rating" in classes and not rating:
            rating = title_val
        elif "category" in classes and not categories:
            for part in title_val.split(","):
                item = part.strip()
                if item and item.casefold() != "no category" and item not in categories:
                    categories.append(item)
    return rating, categories


def _parse_work_head(head: str) -> dict[str, Any]:
    work_date = ""
    m = DATETIME.search(head)
    if m:
        work_date = strip_tags(m.group(1))

    title = ""
    author = ""
    m_head = HEADING.search(head)
    if m_head:
        heading_html = m_head.group(1)
        m_title = WORK_TITLE.search(heading_html) or ANY_TITLE.search(heading_html)
        if m_title:
            title = strip_tags(m_title.group(1))
        authors = [a for raw in AUTHOR_LINK.findall(heading_html) if (a := strip_tags(raw))]
        if authors:
            author = ", ".join(authors)
        elif "Anonymous" in strip_tags(heading_html):
            author = "Anonymous"

    fandoms: list[str] = []
    m = FANDOMS_BLOCK.search(head)
    if m:
        fandoms = _extract_tags(m.group(1))

    relationships: list[str] = []
    for blk in REL_LI.findall(head):
        relationships.extend(_extract_tags(blk))

    characters: list[str] = []
    for blk in CHAR_LI.findall(head):
        characters.extend(_extract_tags(blk))

    freeforms: list[str] = []
    for blk in FREEFORM_LI.findall(head):
        freeforms.extend(_extract_tags(blk))

    warnings: list[str] = []
    for blk in WARN_LI.findall(head):
        warnings.extend(_extract_tags(blk))

    rating, categories = _parse_required_tags(head)

    language = ""
    m = LANG_DD.search(head)
    if m:
        language = strip_tags(m.group(1))

    words = 0
    m = WORDS_DD.search(head)
    if m:
        digits = re.sub(r"\D", "", strip_tags(m.group(1)))
        words = int(digits) if digits else 0

    chapters = ""
    m = CHAPTERS_DD.search(head)
    if m:
        chapters = strip_tags(m.group(1))

    summary = ""
    m = SUMMARY_BQ.search(head)
    if m:
        summary = strip_html_paragraphs(m.group(1))

    updated = None
    m = UPDATED.search(head)
    if m:
        updated = int(m.group(1))

    return {
        "title": title,
        "author": author,
        "fandoms": fandoms,
        "relationships": relationships,
        "characters": characters,
        "freeforms": freeforms,
        "warnings": warnings,
        "rating": rating,
        "categories": categories,
        "language": language,
        "words": words,
        "chapters": chapters,
        "summary": summary,
        "work_date": work_date,
        "updated_at": updated,
    }


def parse_viewed_heading(text: str) -> dict[str, Any]:
    """解析阅读历史条目的 h4.viewed.heading 文本。"""
    plain = " ".join(strip_tags(text).split())
    lower = plain.casefold()
    raw_date = ""
    iso_date = ""
    m_date = re.search(r'last visited[:\s]+(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})', plain, re.I)
    if m_date:
        raw_date = m_date.group(1).strip()
        for fmt in ("%d %b %Y", "%d %B %Y"):
            try:
                iso_date = datetime.strptime(raw_date, fmt).strftime("%Y-%m-%d")
                break
            except ValueError:
                continue

    visit_count = 0
    if "visited once" in lower:
        visit_count = 1
    else:
        m_cnt = re.search(r'visited\s+(\d+)\s+times?', plain, re.I)
        if m_cnt:
            visit_count = int(m_cnt.group(1))

    status = ""
    if "update available" in lower:
        status = "update_available"
    elif "minor edits" in lower:
        status = "minor_edits"
    elif "latest version" in lower:
        status = "latest"

    return {
        "history_last_visited": raw_date,
        "history_last_visited_date": iso_date,
        "history_visit_count": visit_count,
        "history_marked_for_later": "marked for later" in lower,
        "history_status": status,
        "is_deleted": "deleted work" in lower,
    }


def parse_page(page: str, current_page: int = 1) -> tuple[list[dict[str, Any]], int, bool]:
    """解析单页书签列表，返回 (可识别条目列表, 页面总书签 li 数, 是否有下一页)。"""
    tags = list(BLURB_TAG.finditer(page))
    has_next = has_next_page(page, len(tags), current_page)
    out: list[dict[str, Any]] = []

    for idx, tag in enumerate(tags):
        if idx + 1 < len(tags):
            end = tags[idx + 1].start()
        else:
            m_end = LIST_END.search(page, tag.end())
            end = m_end.start() if m_end else len(page)
        seg = page[tag.end(): end]

        kind_match = KIND_ID.search(tag.group(0))
        if not kind_match:
            continue
        kind, obj_id = kind_match.group(1), int(kind_match.group(2))

        user_mod = USER_MOD.search(seg)
        head, tail = (seg[: user_mod.start()], seg[user_mod.end():]) if user_mod else (seg, "")
        parsed = _parse_work_head(head)

        bookmark_date = ""
        m = DATETIME.search(tail)
        if m:
            bookmark_date = strip_tags(m.group(1))

        bookmark_tags: list[str] = []
        m = BM_TAGS_UL.search(tail)
        if m:
            bookmark_tags = _extract_tags(m.group(1))

        bookmark_notes = ""
        m = BM_NOTES_BQ.search(tail)
        if m:
            bookmark_notes = strip_html_paragraphs(m.group(1))

        out.append(
            {
                "bookmark_id": int(tag.group(1)),
                "kind": kind,
                "object_id": obj_id,
                **parsed,
                "bookmark_date": bookmark_date,
                "bookmark_tags": bookmark_tags,
                "bookmark_notes": bookmark_notes,
            }
        )
    return out, len(tags), has_next


def parse_history_page(page: str, current_page: int = 1) -> tuple[list[dict[str, Any]], int, bool]:
    """解析单页 AO3 阅读历史列表，返回 (可识别条目列表, 页面总历史 li 数, 是否有下一页)。"""
    tags = list(READING_BLURB_TAG.finditer(page))
    has_next = has_next_page(page, len(tags), current_page)
    out: list[dict[str, Any]] = []

    for idx, tag in enumerate(tags):
        if idx + 1 < len(tags):
            end = tags[idx + 1].start()
        else:
            m_end = LIST_END.search(page, tag.end())
            end = m_end.start() if m_end else len(page)
        seg = page[tag.end(): end]

        open_tag = tag.group(0)
        m_id = WORK_ID_ATTR.search(open_tag)
        if m_id:
            obj_id = int(m_id.group(1))
        else:
            kind_match = KIND_ID.search(open_tag)
            if not kind_match or kind_match.group(1) != "work":
                continue
            obj_id = int(kind_match.group(2))

        user_mod = USER_MOD.search(seg)
        head, tail = (seg[: user_mod.start()], seg[user_mod.end():]) if user_mod else (seg, "")
        parsed = _parse_work_head(head)
        is_mystery = not parsed["title"] and "mystery work" in strip_tags(head).casefold()
        if is_mystery:
            parsed["title"] = "Mystery Work"

        m_viewed = VIEWED_HEADING.search(tail) or VIEWED_HEADING.search(seg)
        viewed = parse_viewed_heading(m_viewed.group(1)) if m_viewed else {
            "history_last_visited": "",
            "history_last_visited_date": "",
            "history_visit_count": 0,
            "history_marked_for_later": False,
            "history_status": "",
            "is_deleted": False,
        }
        if viewed.pop("is_deleted", False):
            continue

        out.append(
            {
                "kind": "work",
                "object_id": obj_id,
                "is_mystery": is_mystery,
                **parsed,
                **viewed,
            }
        )
    return out, len(tags), has_next


def parse_blurbs(page: str) -> list[dict[str, Any]]:
    """向后兼容辅助函数：仅返回解析出的书签条目列表。"""
    blurbs, _, _ = parse_page(page)
    return blurbs


# --------------------------------------------------------------------------
# 下载与正文抽取
# --------------------------------------------------------------------------
def looks_like_work(raw: bytes, ext: str = "html") -> bool:
    """确认拿到的确实是作品本体，而不是 Cloudflare 错误页 / 登录重定向页。"""
    if not raw:
        return False
    if ext == "html":
        head = raw[:6000].lower()
        if b"<html" not in head or b"<title>" not in head:
            return False
        if b"ssl handshake failed" in head or b"just a moment" in head:
            return False
        text = raw.decode("utf-8", "replace")
        return 'id="preface"' in text or 'class="meta"' in text
    if ext == "epub":
        return raw[:4] == b"PK\x03\x04"
    if ext == "pdf":
        return raw[:5] == b"%PDF-"
    if ext in ("mobi", "azw3"):
        return b"BOOKMOBI" in raw[:200] or b"TPZ0" in raw[:200]
    return len(raw) > 512


def looks_like_login_redirect(raw: bytes) -> bool:
    """检测响应是否被重定向到了 AO3 登录页（如仅登录可见作品在 Cookie 失效时）。"""
    head = raw[:12000].decode("utf-8", "replace")
    return 'action="/users/login"' in head and not is_logged_in_html(head)


def fetch_article(client: AO3Client, work_id: int) -> tuple[Export, int]:
    path = f"/works/{work_id}?view_full_work=true&view_adult=true"
    raw = client.get_bytes(path)
    if (client.has_credentials() or getattr(getattr(client, "cfg", None), "auth_mode", "") == "cookie") and (
        looks_like_login_redirect(raw) or (client.logged_in and b"/users/logout" not in raw)
    ):
        if not client.has_credentials():
            raise CookieExpiredError("AO3 登录 Cookie 已失效（仅 Cookie 模式），请在网页「账号与安全」重新登录")
        if not client.login(force=True):
            raise ValueError("AO3 登录已失效，重新登录失败")
        raw = client.get_bytes(path)
        if b"/users/logout" not in raw:
            raise ValueError("重新登录后作品页仍未处于登录状态")
    try:
        return read_work_page(raw), len(raw)
    except UnicodeDecodeError as exc:
        raise ValueError("作品页不是有效的 UTF-8") from exc
    except RecursionError as exc:
        raise ValueError("作品页内容嵌套过深") from exc


def resolve_download_path(
    client: AO3Client, work_id: int, ext: str = "html"
) -> Optional[str]:
    """兜底：抓作品页，从下载下拉框里拿真实链接。"""
    try:
        page = client.get_text(f"/works/{work_id}?view_adult=true")
    except (HTTPError, RuntimeError, URLError, OSError) as exc:
        log.warning("取作品页失败 %s: %s", work_id, exc)
        return None
    m = re.search(r'href="(/downloads/[^"]+\.' + re.escape(ext) + r'[^"]*)"', page)
    return html_mod.unescape(m.group(1)) if m else None


def download_work(
    client: AO3Client, cfg: Config, work: dict[str, Any], ext: str = "html"
) -> tuple[bool, bytes, str]:
    work_id = int(work["object_id"])
    slug = slugify(work.get("title") or f"work_{work_id}")
    url_slug = quote(slug, safe="_")
    stamp = work.get("updated_at") or 0
    path = f"/downloads/{work_id}/{url_slug}.{ext}?updated_at={stamp}"

    try:
        raw = client.get_bytes(path)
    except HTTPError as exc:
        if exc.code == 404:
            try:
                alt = resolve_download_path(client, work_id, ext)
                if alt:
                    raw = client.get_bytes(alt)
                else:
                    return False, b"", "404（作品已删除、受限或需登录）"
            except (HTTPError, RuntimeError, URLError, OSError) as exc2:
                return False, b"", f"404 → 兜底也失败: {exc2}"
        else:
            return False, b"", f"HTTP {exc.code}"
    except (RuntimeError, URLError, OSError) as exc:
        return False, b"", str(exc)

    if not looks_like_work(raw, ext) and client.has_credentials() and looks_like_login_redirect(raw):
        log.info("  检测到受限作品需要重新登录，正在刷新登录态…")
        if client.login(force=True):
            try:
                raw = client.get_bytes(path)
            except (HTTPError, RuntimeError, URLError, OSError) as exc:
                return False, b"", f"重登后下载仍失败: {exc}"

    if not looks_like_work(raw, ext):
        alt = resolve_download_path(client, work_id, ext)
        if alt:
            try:
                raw = client.get_bytes(alt)
            except (HTTPError, RuntimeError, URLError, OSError) as exc:
                return False, b"", f"内容异常，兜底失败: {exc}"
    if not looks_like_work(raw, ext):
        return False, b"", "返回的不是作品正文（可能被限制或页面结构变化）"
    return True, raw, ""


# --------------------------------------------------------------------------
# 元数据合并 & 增量抓取流程
# --------------------------------------------------------------------------
def merge_blurb_metadata(
    rec: dict[str, Any], blurb: dict[str, Any], *, work_fields: bool = True, source: str = "bookmark",
    existing_sources: list[str] | None = None,
) -> None:
    """用书签或阅读历史页面上现成的元数据补全本地记录。"""
    if existing_sources is None:
        has_existing = any(
            k in rec for k in (
                "sources", "title", "updated_at", "downloaded_at",
                "article_saved", "bookmark_date", "bookmark_snapshot", "file", "files",
            )
        )
        existing_sources = work_sources(rec) if has_existing else []
    rec["sources"] = list(dict.fromkeys([*existing_sources, source]))
    if work_fields:
        for key in (*WORK_FIELDS, "work_date"):
            value = blurb.get(key)
            can_clear = blurb.get("title") and (key in TAG_FIELDS or key == "summary")
            if value or (can_clear and value is not None):
                rec[key] = value
        for key in ("characters", "warnings", "categories"):
            value = blurb.get(key)
            can_clear = blurb.get("title") and key in blurb
            if value or (can_clear and value is not None):
                rec[key] = list(value)
        for key in ("rating", "language"):
            if blurb.get(key):
                rec[key] = blurb[key]
        if "freeforms" in blurb and blurb.get("title"):
            rec["all_freeforms"] = True
    if source == "bookmark":
        if blurb.get("bookmark_date"):
            rec["bookmark_date"] = blurb["bookmark_date"]
        rec["bookmark_tags"] = list(blurb.get("bookmark_tags") or [])
        rec["bookmark_notes"] = str(blurb.get("bookmark_notes") or "")
    elif source == "history":
        for key in (
            "history_last_visited",
            "history_last_visited_date",
            "history_visit_count",
            "history_marked_for_later",
            "history_status",
            "history_order",
        ):
            if key in blurb:
                rec[key] = blurb[key]


def record_change(
    state: dict[str, Any], rec: dict[str, Any], kind: str,
    changes: dict[str, tuple[Any, Any]], *, previous: str = "",
) -> None:
    _legacy_record_change(state, rec, kind, changes, previous=previous)


def sync_metadata(
    state: dict[str, Any], rec: dict[str, Any], blurb: dict[str, Any]
) -> None:
    before = {key: rec.get(key) for key in (*WORK_FIELDS, "all_freeforms")}
    merge_blurb_metadata(rec, blurb)
    changes = metadata_changes(before, rec)
    if changes and work_files(rec):
        record_change(state, rec, "metadata", changes)
        rec["flag"] = "metadata"


def run_stats() -> dict[str, int]:
    return dict(
        pages=0,
        seen=0,
        new=0,
        updated=0,
        unchanged=0,
        skipped=0,
        skipped_errors=0,
        failed=0,
        downloaded=0,
        bytes=0,
        history_pages=0,
        history_seen=0,
        history_indexed=0,
    )


def _maybe_auto_translate_work(
    archive: Archive,
    wid: str,
    record: dict[str, Any],
    stop: threading.Event,
) -> None:
    try:
        t_settings = archive.translation_settings()
        if not t_settings.enabled or t_settings.mode != "on_capture":
            return
        profile = t_settings.active_profile()
        if profile is None:
            return
        if not t_settings.translate_history_only and "bookmark" not in work_sources(record):
            return
        words = record.get("words") or 0
        if t_settings.max_work_words > 0 and isinstance(words, int) and words > t_settings.max_work_words:
            log.info("  [%s] 跳过 AI 自动翻译（%d 字超过上限 %d 字）", wid, words, t_settings.max_work_words)
            return
        latest = archive.read_latest_article(wid)
        if not latest:
            return
        ver, saved_article, is_fallback = latest
        if is_fallback or not ver.document_digest:
            return
        if t_settings.skip_same_language and ao3_translate.should_skip_language(
            saved_article, record, t_settings.target_lang,
        ):
            return
        existing = archive.get_translation(ver.document_digest, t_settings.target_lang)
        if existing and existing.get("status") == "complete":
            return
        api_key = archive.decrypted_translation_api_key(profile)
        provider_info = f"{profile.name} ({profile.model})"
        existing_body = existing.get("body") if existing else None

        def on_progress(done_ch: int, total_ch: int, partial: dict[str, Any]) -> None:
            log.info("  [%s] AI 自动翻译进度：%d/%d 章 (%s)", wid, done_ch, total_ch, t_settings.target_lang)
            archive.save_translation(
                ver.document_digest,
                t_settings.target_lang,
                partial,
                provider_info=provider_info,
                status="partial",
            )

        log.info("  [%s] 开始 AI 自动翻译 → %s (%s)", wid, t_settings.target_lang, profile.model)
        result = ao3_translate.translate_article(
            saved_article,
            ver.metadata,
            profile=profile,
            api_key=api_key,
            target_lang=t_settings.target_lang,
            existing_body=existing_body,
            translate_metadata=t_settings.translate_metadata,
            stop_event=stop,
            on_progress=on_progress,
        )
        archive.save_translation(
            ver.document_digest,
            t_settings.target_lang,
            result,
            provider_info=provider_info,
            status="complete",
        )
        log.info("  [%s] AI 自动翻译完成并已存储", wid)
    except InterruptedError:
        raise
    except Exception as exc:
        log.warning("  [%s] AI 自动翻译失败（原文已正常归档）· %s", wid, exc)


def _archive_work(
    cfg: Config, client: AO3Client, archive: Archive, works: dict[str, Any],
    blurb: dict[str, Any], stop: threading.Event, stats: dict[str, int], *,
    retry: bool = False,
    downloader: Callable[[AO3Client, Config, dict[str, Any], str], tuple[bool, bytes, str]] | None = None,
    source: str = "bookmark",
    quiet_event: bool = False,
) -> bool:
    download_fn = downloader or download_work
    work_id = blurb["object_id"]
    wid = str(work_id)
    prior = works.get(wid, {})
    prior_sources = work_sources(prior) if prior else []
    record = dict(prior)
    stamp = blurb["updated_at"] or prior.get("updated_at") or 0
    previous_bookmark = prior.get("bookmark_snapshot", snapshot(prior))
    current_bookmark = previous_bookmark if retry else snapshot(blurb)
    capture = (
        (cfg.refresh_content and not retry) or not prior.get("article_saved") or prior.get("error_count", 0) > 0
        or stamp != prior.get("updated_at")
        or bool(metadata_changes(previous_bookmark, current_bookmark))
    )
    existing_files = work_files(prior)
    missing = set(prior.get("missing_current_formats", ())) & set(cfg.formats)
    failed_formats = {ext: num for ext, num in (prior.get("failed_formats") or {}).items() if ext in cfg.formats}
    old_parser_error = "AO3 账号隐藏了警告或附加标签" in (prior.get("last_error") or "")
    if (cfg.refresh_content or old_parser_error or stamp != prior.get("failed_at_stamp")
            or (client.logged_in and not prior.get("failed_logged_in", True))):
        record["error_count"] = 0
        failed_formats.clear()
    if capture and not retry and record.get("error_count", 0) >= cfg.max_errors:
        stats["skipped_errors"] += 1
        return False

    targets = cfg.formats if capture else tuple(
        ext for ext in cfg.formats if (ext not in existing_files or ext in missing or ext in failed_formats)
        and (retry or failed_formats.get(ext, 0) < cfg.max_errors)
    )
    if not capture and not targets:
        if not cfg.dry_run:
            if not retry:
                merge_blurb_metadata(record, blurb, work_fields=False, source=source, existing_sources=prior_sources)
            if source == "bookmark":
                record["metadata_only"] = False
                record.pop("capture_requested", None)
            if not failed_formats and not record.get("error_count"):
                for key in ("last_error", "failed_at_stamp", "failed_logged_in"):
                    record.pop(key, None)
            if "failed_formats" in record:
                record["failed_formats"] = failed_formats
            if "missing_current_formats" in record:
                record["missing_current_formats"] = sorted(missing)
            if record != prior:
                archive.save_status(wid, record)
                works[wid] = record
        if failed_formats:
            stats["skipped_errors"] += 1
        else:
            stats["unchanged"] += 1
        return False

    action = "核对全文" if capture else "补齐附件"
    log.info("  %s [%s] %s", action, wid, blurb["title"] or "(无标题)")
    if cfg.dry_run:
        stats["updated" if prior.get("article_saved") or existing_files else "new"] += 1
        return True

    checked = now_iso()
    if not retry:
        merge_blurb_metadata(
            record, blurb, work_fields=not (prior.get("article_saved") or existing_files),
            source=source, existing_sources=prior_sources,
        )
    else:
        record["sources"] = list(dict.fromkeys([*prior_sources, source]))
    article = None
    size = 0
    if capture:
        try:
            article, size = fetch_article(client, work_id)
        except (InterruptedError, CookieExpiredError):
            raise
        except (ValueError, RuntimeError, URLError, OSError) as exc:
            message = f"抓取全文失败 · {exc}"
            log.warning("  [%s] %s", wid, message)
            record.update(
                error_count=record.get("error_count", 0) + 1, failed_at_stamp=stamp,
                failed_logged_in=client.logged_in, last_error=message, last_checked=checked,
                failed_formats=failed_formats,
            )
            archive.save_status(wid, record)
            works[wid] = record
            stats["failed"] += 1
            return False

        for key, label in WORK_FIELDS.items():
            if label in article.hidden_fields:
                continue
            values = article.fields.get(label, ())
            if key in TAG_FIELDS:
                record[key] = list(values)
            elif key == "summary":
                record[key] = "\n\n".join(paragraphs(article.sections.get(label, [])))
            elif key == "words":
                record[key] = int(values[0])
            else:
                record[key] = ", ".join(values)
        for key, label in (("characters", "角色标签"), ("warnings", "警告"), ("categories", "分类")):
            if label not in article.hidden_fields and label in article.fields:
                record[key] = list(article.fields[label])
        for key, label in (("rating", "分级"), ("language", "语言")):
            if label not in article.hidden_fields and article.fields.get(label):
                record[key] = ", ".join(article.fields[label])
        record.update(
            article_saved=True, bookmark_snapshot=current_bookmark,
            all_freeforms="附加标签" not in article.hidden_fields or bool(prior.get("all_freeforms")),
            hidden_fields=article.hidden_fields,
            updated_at=stamp, downloaded_at=checked, error_count=0,
            metadata_only=False,
        )
        record.pop("capture_requested", None)
        if blurb.get("work_date"):
            record["work_date"] = blurb["work_date"]

    files: dict[str, tuple[str, bytes]] = {}
    errors = []
    base = f"{wid}_{slugify(record.get('title') or 'work')}"
    for ext in targets:
        if stop.is_set():
            raise InterruptedError
        try:
            ok, raw, error = download_fn(client, cfg, blurb, ext)
        except InterruptedError:
            raise
        except (RuntimeError, URLError, OSError) as exc:
            ok, raw, error = False, b"", str(exc)
        if ok:
            files[ext] = (f"{base}.{ext}", raw)
            size += len(raw)
            failed_formats.pop(ext, None)
            missing.discard(ext)
        else:
            failed_formats[ext] = failed_formats.get(ext, 0) + 1
            errors.append(f"{ext}: {error}")
            log.warning("  [%s] %s 附件下载失败 · %s", wid, ext, error)
    if stop.is_set():
        raise InterruptedError

    record.update(last_checked=checked, failed_formats=failed_formats)
    record.pop("missing_current_formats", None)
    if missing and not capture:
        record["missing_current_formats"] = sorted(missing)
    if errors:
        record.update(last_error="；".join(errors), failed_at_stamp=stamp, failed_logged_in=client.logged_in)
    elif not failed_formats:
        for key in ("last_error", "failed_at_stamp", "failed_logged_in"):
            record.pop(key, None)
    if article is None and not files:
        archive.save_status(wid, record)
        works[wid] = record
        stats["failed"] += 1
        return False

    record, kind = archive.save_capture(wid, record, article, files, quiet_event=quiet_event)
    works[wid] = record
    stats[{"new": "new", "updated": "updated", "metadata": "updated"}.get(kind, "unchanged")] += 1
    stats["downloaded"] += 1
    stats["bytes"] += size
    touch_marker(cfg.running_file)
    if article is not None and not stop.is_set():
        _maybe_auto_translate_work(archive, wid, record, stop)
    return True


def _scan_bookmark_pages(
    cfg: Config,
    client: AO3Client,
    state: dict[str, Any],
    stop: threading.Event,
    stats: dict[str, int],
    seen_ids: set[str],
    *,
    archive: Archive | None = None,
    sort_by_updated: bool = False,
    clear_flags_on_first_page: bool = False,
    downloader: Callable[[AO3Client, Config, dict[str, Any], str], tuple[bool, bytes, str]] | None = None,
    writer: Callable[[Path, bytes | str | Path], None] | None = None,
    meta_out: dict[str, Any] | None = None,
) -> tuple[bool, bool]:
    """扫描书签分页列表。"""
    download_fn = downloader or download_work
    write_fn = writer or atomic_write
    works = state["works"]
    idle_pages = 0
    user_quoted = quote(cfg.bookmark_user, safe="")
    mode_label = "按更新时间补扫" if sort_by_updated else "书签页"

    for page in range(1, cfg.max_pages + 1):
        if stop.is_set():
            log.warning("收到停止信号，本轮提前结束")
            return False, False

        if sort_by_updated:
            path = (
                f"/users/{user_quoted}/bookmarks"
                f"?bookmark_search%5Bsort_column%5D=bookmarkable_date&page={page}"
            )
        else:
            path = f"/users/{user_quoted}/bookmarks?page={page}"

        try:
            html = client.get_text(path)
        except InterruptedError:
            log.warning("收到停止信号，本轮提前结束")
            return False, False
        except HTTPError as exc:
            if exc.code == 404:
                log.error("书签页 404：用户 %s 不存在，或该用户书签不公开", cfg.bookmark_user)
            else:
                log.error("%s第 %d 页抓取失败: %s", mode_label, page, exc)
            stats["failed"] += 1
            return False, False
        except (RuntimeError, URLError, TimeoutError, OSError) as exc:
            log.error("%s第 %d 页抓取异常: %s", mode_label, page, exc)
            stats["failed"] += 1
            return False, False

        if page == 1 and not sort_by_updated:
            client.logged_in = is_logged_in_html(html)
            if not client.logged_in:
                if client.has_credentials():
                    log.info("检测到登录态已过期或未登录，正在重新登录…")
                    try:
                        ok = client.login(force=True)
                    except (InterruptedError, HTTPError, RuntimeError, URLError, OSError) as exc:
                        log.error("重新登录异常，中止本轮备份: %s", exc)
                        stats["failed"] += 1
                        return False, False
                    if not ok:
                        log.error("重新登录失败，为避免漏掉私有书签与受限作品，本轮中止")
                        stats["failed"] += 1
                        return False, False
                    try:
                        html = client.get_text(path)
                    except (InterruptedError, HTTPError, RuntimeError, URLError, OSError) as exc:
                        log.error("重登后抓取第 1 页失败: %s", exc)
                        stats["failed"] += 1
                        return False, False
                elif cfg.auth_mode == "cookie":
                    raise CookieExpiredError("AO3 登录 Cookie 已过期（仅 Cookie 模式），请在网页「账号与安全」重新登录")
                else:
                    log.warning("当前是未登录状态，私有书签不会出现；如需备份私有书签请配置账号密码")

            if clear_flags_on_first_page and not cfg.dry_run:
                for rec in works.values():
                    rec.pop("flag", None)
        if page == 1 and meta_out is not None and not meta_out.get("logged_in_user"):
            if detected_user := extract_logged_in_user(html):
                meta_out["logged_in_user"] = detected_user

        blurbs, total_li, has_next = parse_page(html, current_page=page)
        if total_li == 0:
            if not sort_by_updated and meta_out is not None:
                meta_out["bookmark_scan_complete"] = True
            log.info("%s第 %d 页没有书签，翻页结束", mode_label, page)
            return True, False

        unparsed_count = max(0, total_li - len(blurbs))
        if unparsed_count and not sort_by_updated:
            stats["seen"] += unparsed_count
            stats["skipped"] += unparsed_count
            log.debug("第 %d 页有 %d 条已删除或隐藏挑战书签，已跳过", page, unparsed_count)

        stats["pages"] += 1
        log.info("%s第 %d 页：%d 条书签", mode_label, page, total_li)

        page_changed = 0
        for b in blurbs:
            if stop.is_set():
                log.warning("收到停止信号，正在保存进度并退出…")
                return False, False

            b_key = f"{b['kind']}:{b['object_id']}"
            if b_key in seen_ids:
                continue
            seen_ids.add(b_key)

            stats["seen"] += 1
            if b["kind"] != "work":
                stats["skipped"] += 1
                log.debug("  跳过非单篇书签 [%s/%s] %s", b["kind"], b["object_id"], b["title"])
                continue

            if archive is not None:
                try:
                    page_changed += _archive_work(
                        cfg, client, archive, works, b, stop, stats, downloader=download_fn,
                    )
                except CookieExpiredError:
                    raise
                except InterruptedError:
                    log.warning("收到停止信号，正在保存已完成进度并退出…")
                    return False, False
                processed = stats["new"] + stats["updated"] if cfg.dry_run else stats["downloaded"]
                if cfg.max_downloads and processed >= cfg.max_downloads:
                    log.info("已达本次处理上限 %d，停止", cfg.max_downloads)
                    return True, False
                continue

            wid = str(b["object_id"])
            rec = works.get(wid)
            stamp = b["updated_at"] or (rec or {}).get("updated_at") or 0

            existing_files = work_files(rec or {})
            same_stamp = bool(rec and rec.get("updated_at") == stamp)
            failed_formats: dict[str, int] = (
                dict(rec.get("failed_formats") or {}) if (rec and same_stamp) else {}
            )

            if rec and (rec.get("error_count", 0) > 0 or failed_formats):
                stamp_changed = bool(stamp and rec.get("failed_at_stamp") != stamp)
                auth_upgraded = bool(client.logged_in and not rec.get("failed_logged_in", True))
                if stamp_changed or auth_upgraded:
                    rec["error_count"] = 0
                    failed_formats.clear()

            if same_stamp and rec is not None:
                missing_exts = [
                    ext
                    for ext in cfg.formats
                    if (ext not in existing_files or ext in rec.get("missing_current_formats", ()) or
                        not (cfg.works_dir / existing_files[ext]).is_file())
                    and failed_formats.get(ext, 0) < cfg.max_errors
                ]
                if not missing_exts:
                    if not cfg.dry_run:
                        sync_metadata(state, rec, b)
                    stats["unchanged"] += 1
                    continue
                target_exts = tuple(missing_exts)
            else:
                target_exts = cfg.formats

            if rec and rec.get("error_count", 0) >= cfg.max_errors:
                stats["skipped_errors"] += 1
                log.debug(
                    "  跳过连续失败达上限 (%d) 的作品 [%s] %s",
                    rec.get("error_count", 0),
                    wid,
                    b["title"] or "(无标题)",
                )
                continue

            had_backup = bool(existing_files)
            is_update = bool(had_backup and not same_stamp)
            action_label = "补齐格式" if (had_backup and same_stamp) else ("更新" if is_update else "新增")
            log.info(
                "  %s [%s] %s · %s",
                action_label,
                wid,
                b["title"] or "(无标题)",
                b["author"] or "?",
            )

            if cfg.dry_run:
                stats["updated" if (is_update or (had_backup and same_stamp)) else "new"] += 1
                page_changed += 1
                if cfg.max_downloads and (stats["new"] + stats["updated"]) >= cfg.max_downloads:
                    log.info("已达本次干跑上限 %d，停止", cfg.max_downloads)
                    return True, False
                continue

            got: dict[str, bytes] = {}
            last_err = ""
            try:
                for ext in target_exts:
                    ok, raw, err = download_fn(client, cfg, b, ext)
                    if ok:
                        got[ext] = raw
                        failed_formats.pop(ext, None)
                    else:
                        failed_formats[ext] = failed_formats.get(ext, 0) + 1
                        last_err = f"{ext}: {err}"
                        log.warning("  %s 格式下载失败: %s", ext, err)
            except InterruptedError:
                log.warning("收到停止信号，正在保存已完成进度并退出…")
                return False, False

            if not got:
                log.error("  下载失败 %s: %s", wid, last_err)
                rec = dict(rec) if rec else {}
                if same_stamp:
                    sync_metadata(state, rec, b)
                else:
                    merge_blurb_metadata(rec, b, work_fields=same_stamp or not had_backup)
                rec["error_count"] = int(rec.get("error_count", 0)) + 1
                rec["failed_at_stamp"] = stamp
                rec["failed_logged_in"] = client.logged_in
                rec["failed_formats"] = failed_formats
                rec["last_error"] = last_err
                rec["last_checked"] = now_iso()
                works[wid] = rec
                stats["failed"] += 1
                continue

            downloaded_bytes = sum(len(v) for v in got.values())
            base = f"{wid}_{slugify(b['title'] or 'work')}"
            seq = state.get("change_seq", 0) + 1
            revision = revision_key(state, stamp, seq)
            previous = ""
            if is_update:
                previous = rec.get("revision") or revision_key(state, rec.get("updated_at"), 0)
                base = f"{base}_{revision}"
            elif had_backup and same_stamp:
                base = Path(next(iter(existing_files.values()))).stem
            new_files = {ext: f"{base}.{ext}" for ext in got}
            merged_files = {
                ext: name for ext, name in existing_files.items()
                if same_stamp and (cfg.works_dir / name).is_file()
            }
            merged_files.update(new_files)

            try:
                for ext, raw in got.items():
                    write_fn(cfg.works_dir / new_files[ext], raw)
                if previous and cfg.keep_versions:
                    for ext, name in existing_files.items():
                        old = cfg.works_dir / name
                        if old.is_file():
                            write_fn(cfg.versions_dir / wid / f"{previous}.{ext}", old)
            except OSError as exc:
                log.error("  保存版本失败 %s，下轮重试: %s", wid, exc)
                stats["failed"] += 1
                if is_update:
                    for name in new_files.values():
                        with contextlib.suppress(OSError):
                            (cfg.works_dir / name).unlink(missing_ok=True)
                continue

            total_disk_bytes = 0
            for fname in merged_files.values():
                with contextlib.suppress(OSError):
                    total_disk_bytes += (cfg.works_dir / fname).stat().st_size

            new_rec: dict[str, Any] = dict(rec) if rec else {}
            if had_backup and same_stamp:
                sync_metadata(state, new_rec, b)
            else:
                merge_blurb_metadata(new_rec, b)
                new_rec["revision"] = revision
                changes = metadata_changes(rec or {}, new_rec) if is_update else {}
                record_change(
                    state, new_rec, "updated" if is_update else "new", changes,
                    previous=previous,
                )
            new_rec.update(
                {
                    "updated_at": stamp,
                    "work_updated_iso": ts_iso(stamp),
                    "file": merged_files.get("html") or next(iter(merged_files.values())),
                    "files": merged_files,
                    "bytes": total_disk_bytes or downloaded_bytes,
                    "downloaded_at": now_iso(),
                    "last_checked": now_iso(),
                    "error_count": 0,
                    "failed_formats": failed_formats,
                    "flag": "updated" if is_update else ("format" if had_backup else "new"),
                }
            )
            new_rec.pop("last_error", None)
            new_rec.pop("failed_at_stamp", None)
            new_rec.pop("failed_logged_in", None)
            works[wid] = new_rec
            if is_update:
                state.setdefault("retired_files", []).extend(existing_files.values())

            stats["updated" if (is_update or (had_backup and same_stamp)) else "new"] += 1
            stats["downloaded"] += 1
            stats["bytes"] += downloaded_bytes
            page_changed += 1

            if stats["downloaded"] % 10 == 0:
                save_state(cfg, state, writer=write_fn)
                touch_marker(cfg.running_file)

            if cfg.max_downloads and stats["downloaded"] >= cfg.max_downloads:
                log.info("已达本次下载上限 %d，停止", cfg.max_downloads)
                return True, False

        if not has_next:
            if not sort_by_updated and meta_out is not None:
                meta_out["bookmark_scan_complete"] = True
            log.info("%s已到最后一页（第 %d 页）", mode_label, page)
            return True, False

        idle_pages = 0 if page_changed else idle_pages + 1
        if cfg.stop_after_idle_pages and idle_pages >= cfg.stop_after_idle_pages:
            log.info("%s连续 %d 页无变化，提前结束翻页", mode_label, idle_pages)
            return True, True

    return True, False


def _resolve_history_user(cfg: Config, client: AO3Client, logged_in_user: str) -> str:
    if logged_in_user:
        return logged_in_user
    if cfg.user and "@" not in cfg.user:
        return cfg.user
    if client.logged_in or client.has_credentials() or cfg.auth_mode == "cookie":
        with contextlib.suppress(InterruptedError, HTTPError, RuntimeError, URLError, OSError):
            home = client.get_text("/")
            if found := extract_logged_in_user(home):
                return found
    return cfg.bookmark_user


def _scan_history_pages(
    cfg: Config,
    client: AO3Client,
    state: dict[str, Any],
    stop: threading.Event,
    stats: dict[str, int],
    bookmark_seen_ids: set[str],
    *,
    archive: Archive,
    logged_in_user: str = "",
    downloader: Callable[[AO3Client, Config, dict[str, Any], str], tuple[bool, bytes, str]] | None = None,
) -> bool:
    """扫描 AO3 登录用户的阅读历史列表（/users/<user>/readings）。"""
    if not client.logged_in and not client.has_credentials() and cfg.auth_mode != "cookie":
        log.warning("已启用阅读历史同步，但当前未登录 AO3（仅公开模式），跳过历史记录抓取；请前往网页「账号安全」配置登录凭据。")
        return not cfg.history_only

    history_user = _resolve_history_user(cfg, client, logged_in_user)
    if not history_user:
        log.warning("未能确定阅读历史所属的 AO3 用户名，跳过历史记录同步")
        return not cfg.history_only

    works = state["works"]
    history_seen_ids: set[str] = set()
    history_state = archive.history_sync_state()
    backfill_complete = bool(history_state.get("backfill_complete"))
    user_quoted = quote(history_user, safe="")
    idle_pages = 0
    scan_ts_ms = int(time.time() * 1000)
    item_index = 0
    download_fn = downloader or download_work

    for page in range(1, cfg.history_max_pages + 1):
        if stop.is_set():
            log.warning("收到停止信号，阅读历史扫描提前结束")
            return False

        path = f"/users/{user_quoted}/readings?page={page}"
        try:
            html = client.get_text(path)
        except InterruptedError:
            log.warning("收到停止信号，阅读历史扫描提前结束")
            return False
        except HTTPError as exc:
            if exc.code == 404:
                log.error("阅读历史 404：用户 %s 不存在或无法访问其阅读历史", history_user)
            else:
                log.error("阅读历史第 %d 页抓取失败: %s", page, exc)
            stats["failed"] += 1
            return False
        except (RuntimeError, URLError, TimeoutError, OSError) as exc:
            log.error("阅读历史第 %d 页抓取异常: %s", page, exc)
            stats["failed"] += 1
            return False

        if page == 1:
            logged = is_logged_in_html(html)
            if logged:
                client.logged_in = True
            if not logged or looks_like_login_redirect(html.encode("utf-8", "replace")):
                if client.has_credentials():
                    log.info("阅读历史登录态失效，正在重新登录…")
                    try:
                        ok = client.login(force=True)
                    except (InterruptedError, HTTPError, RuntimeError, URLError, OSError) as exc:
                        log.error("重新登录异常，中止阅读历史同步: %s", exc)
                        stats["failed"] += 1
                        return False
                    if not ok:
                        log.error("重新登录失败，中止阅读历史同步")
                        stats["failed"] += 1
                        return False
                    try:
                        html = client.get_text(path)
                    except (InterruptedError, HTTPError, RuntimeError, URLError, OSError) as exc:
                        log.error("重登后抓取阅读历史第 1 页失败: %s", exc)
                        stats["failed"] += 1
                        return False
                elif cfg.auth_mode == "cookie":
                    raise CookieExpiredError("AO3 登录 Cookie 已过期（仅 Cookie 模式），请在网页「账号与安全」重新登录")
                else:
                    log.warning("当前未登录 AO3，无法读取阅读历史")
                    return not cfg.history_only

        entries, total_li, has_next = parse_history_page(html, current_page=page)
        if page == 1 and total_li == 0:
            lower = html.casefold()
            if any(msg in lower for msg in ("don't have permission", "history is not enabled", "turn on viewing history")):
                log.error("AO3 未开启阅读历史或无权限查看用户 %s 的阅读历史", history_user)
                stats["failed"] += 1
                return False

        if total_li == 0:
            if not cfg.dry_run:
                archive.set_history_sync_state({
                    "backfill_complete": True,
                    "last_synced_at": now_iso(),
                    "total_pages": page - 1,
                    "total_seen": stats["history_seen"],
                })
            log.info("阅读历史第 %d 页没有记录，翻页结束", page)
            return True

        stats["history_pages"] += 1
        stats["pages"] += 1
        log.info("阅读历史第 %d 页：%d 条记录", page, total_li)

        page_changed = 0
        for b in entries:
            if stop.is_set():
                log.warning("收到停止信号，正在保存阅读历史进度并退出…")
                return False

            b_key = f"work:{b['object_id']}"
            if b_key in history_seen_ids:
                continue
            history_seen_ids.add(b_key)

            wid = str(b["object_id"])
            item_index += 1
            stats["seen"] += 1
            stats["history_seen"] += 1

            prior = works.get(wid, {})
            already_bookmarked = b_key in bookmark_seen_ids or (bool(prior) and "bookmark" in work_sources(prior))
            is_new_to_history = (not prior) or ("history" not in work_sources(prior))
            history_changed = is_new_to_history or any(
                prior.get(k) != b.get(k)
                for k in ("history_last_visited_date", "history_visit_count", "history_marked_for_later", "history_status")
            )
            work_updated = bool(b.get("updated_at") and b.get("updated_at") != prior.get("updated_at"))
            order_val = scan_ts_ms - item_index

            if b_key in bookmark_seen_ids:
                record = dict(prior)
                entry_payload = dict(b)
                if history_changed or not record.get("history_order"):
                    entry_payload["history_order"] = order_val
                else:
                    entry_payload.pop("history_order", None)
                merge_blurb_metadata(record, entry_payload, work_fields=False, source="history")
                if not cfg.dry_run and record != prior:
                    archive.save_status(wid, record)
                    works[wid] = record
                if history_changed:
                    page_changed += 1
                continue

            if cfg.history_mode == "full" or prior.get("capture_requested") or already_bookmarked:
                if b.get("is_mystery") and not prior.get("article_saved"):
                    log.debug("  跳过尚未公开的 Mystery Work [%s]", wid)
                    continue
                entry_payload = dict(b)
                if history_changed or not prior.get("history_order"):
                    entry_payload["history_order"] = order_val
                try:
                    did_archive = _archive_work(
                        cfg, client, archive, works, entry_payload, stop, stats,
                        downloader=download_fn, source="history", quiet_event=not already_bookmarked,
                    )
                except CookieExpiredError:
                    raise
                except InterruptedError:
                    log.warning("收到停止信号，正在保存已完成进度并退出…")
                    return False
                if did_archive or history_changed:
                    page_changed += 1
                if cfg.max_downloads and (stats["new"] + stats["updated"] if cfg.dry_run else stats["downloaded"]) >= cfg.max_downloads:
                    log.info("已达本次处理上限 %d，停止阅读历史抓取", cfg.max_downloads)
                    return True
                continue

            # metadata 模式：仅索引作品元数据与阅读历史字段，不抓正文
            record = dict(prior)
            entry_payload = dict(b)
            if history_changed or not prior.get("history_order"):
                entry_payload["history_order"] = order_val
            merge_blurb_metadata(record, entry_payload, work_fields=not prior.get("article_saved"), source="history")
            record["metadata_only"] = not bool(prior.get("article_saved"))
            if b.get("updated_at") and not prior.get("article_saved"):
                record["updated_at"] = b["updated_at"]
            if record != prior:
                if is_new_to_history or history_changed or work_updated or not prior.get("history_indexed_at"):
                    record["history_indexed_at"] = now_iso()
                if not cfg.dry_run:
                    archive.save_status(wid, record)
                    works[wid] = record
                stats["history_indexed"] += 1
                page_changed += 1
            else:
                stats["unchanged"] += 1

        if not cfg.dry_run:
            touch_marker(cfg.running_file)

        if not has_next:
            if not cfg.dry_run:
                archive.set_history_sync_state({
                    "backfill_complete": True,
                    "last_synced_at": now_iso(),
                    "total_pages": page,
                    "total_seen": stats["history_seen"],
                })
            log.info("阅读历史已到最后一页（第 %d 页）", page)
            return True

        idle_pages = 0 if page_changed else idle_pages + 1
        if (
            backfill_complete
            and not cfg.refresh_content
            and cfg.history_stop_after_idle_pages > 0
            and idle_pages >= cfg.history_stop_after_idle_pages
        ):
            log.info("阅读历史连续 %d 页无新增或变更，提前结束翻页", idle_pages)
            return True

    if not cfg.dry_run:
        archive.set_history_sync_state({
            "backfill_complete": backfill_complete,
            "last_synced_at": now_iso(),
            "total_pages": cfg.history_max_pages,
            "total_seen": stats["history_seen"],
        })
    return True


def retry_works(
    cfg: Config, client: AO3Client, archive: Archive, state: dict[str, Any], stop: threading.Event,
    *,
    downloader: Callable[[AO3Client, Config, dict[str, Any], str], tuple[bool, bytes, str]] | None = None,
) -> tuple[dict[str, int], bool]:
    works = state["works"]
    targets = [
        wid for wid, record in works.items()
        if record.get("capture_requested")
        or (
            (not record.get("metadata_only") or (cfg.sync_history and cfg.history_mode == "full"))
            and (
                not record.get("article_saved")
                or record.get("error_count")
                or missing_attachments(record, cfg.formats, work_files(record))
            )
        )
    ]
    stats = run_stats()
    log.info("待补抓 %d 篇作品", len(targets))
    for wid in targets:
        if stop.is_set():
            return stats, False
        record = works[wid]
        is_bookmark = "bookmark" in work_sources(record)
        blurb = {
            "object_id": int(wid),
            "title": record.get("title", ""),
            "updated_at": record.get("failed_at_stamp") or record.get("updated_at"),
        }
        stats["seen"] += 1
        touch_marker(cfg.running_file)
        _archive_work(
            cfg, client, archive, works, blurb, stop, stats, retry=True,
            downloader=downloader, source="bookmark" if is_bookmark else "history",
            quiet_event=not is_bookmark,
        )
        if cfg.max_downloads and stats["downloaded"] >= cfg.max_downloads:
            break
    return stats, True


def _reconcile_bookmark_sources(
    archive: Archive, works: dict[str, Any], bookmark_seen_ids: set[str],
) -> int:
    """校正全量书签扫描后仍残留的「仅阅读历史却被误标为书签」记录。"""
    fixed = 0
    for wid, rec in list(works.items()):
        if f"work:{wid}" in bookmark_seen_ids:
            continue
        srcs = work_sources(rec)
        if (
            "bookmark" in srcs
            and "history" in srcs
            and not rec.get("bookmark_date")
            and not rec.get("bookmark_notes")
            and not rec.get("bookmark_tags")
        ):
            updated = dict(rec)
            updated["sources"] = [s for s in srcs if s != "bookmark"]
            archive.save_status(wid, updated)
            works[wid] = updated
            fixed += 1
    if fixed:
        log.info("已自动校正 %d 篇仅阅读历史作品的来源标记（移出书签分类）", fixed)
    return fixed


def run_once(
    cfg: Config, client: AO3Client, state: dict[str, Any], stop: threading.Event,
    *,
    archive: Archive | None = None,
    downloader: Callable[[AO3Client, Config, dict[str, Any], str], tuple[bool, bytes, str]] | None = None,
    writer: Callable[[Path, bytes | str | Path], None] | None = None,
) -> tuple[dict[str, int], bool]:
    stats = run_stats()
    seen_ids: set[str] = set()
    scan_meta: dict[str, Any] = {}
    page_ok = True

    if not cfg.history_only:
        page_ok, stopped_early = _scan_bookmark_pages(
            cfg,
            client,
            state,
            stop,
            stats,
            seen_ids,
            archive=archive,
            sort_by_updated=False,
            clear_flags_on_first_page=True,
            downloader=downloader,
            writer=writer,
            meta_out=scan_meta,
        )

        if (
            page_ok
            and stopped_early
            and cfg.stop_after_idle_pages > 0
            and not stop.is_set()
            and not (cfg.max_downloads and stats["downloaded"] >= cfg.max_downloads)
        ):
            log.info("补扫按「作品更新时间」排序的书签页，检查早期收藏的连载更新…")
            ok2, _ = _scan_bookmark_pages(
                cfg,
                client,
                state,
                stop,
                stats,
                seen_ids,
                archive=archive,
                sort_by_updated=True,
                clear_flags_on_first_page=False,
                downloader=downloader,
                writer=writer,
            )
            page_ok = page_ok and ok2

        if (
            page_ok
            and not stopped_early
            and scan_meta.get("bookmark_scan_complete")
            and client.logged_in
            and archive is not None
            and not cfg.dry_run
        ):
            _reconcile_bookmark_sources(archive, state["works"], seen_ids)

    if (cfg.sync_history or cfg.history_only) and archive is not None and not stop.is_set():
        hist_ok = _scan_history_pages(
            cfg,
            client,
            state,
            stop,
            stats,
            seen_ids,
            archive=archive,
            logged_in_user=str(scan_meta.get("logged_in_user") or ""),
            downloader=downloader,
        )
        page_ok = hist_ok if cfg.history_only else (page_ok and hist_ok)

    return stats, page_ok


def settings_for_config(cfg: Config) -> BackupSettings:
    return BackupSettings(
        run_at=cfg.run_at,
        interval_seconds=cfg.interval.total_seconds() if cfg.interval else 0,
        delay=cfg.delay,
        retries=cfg.retries,
        max_errors=cfg.max_errors,
        bookmark_user=cfg.bookmark_user,
        formats=cfg.formats,
        formats_configured=True,
        run_on_start=cfg.run_on_start,
        stop_after_idle_pages=cfg.stop_after_idle_pages,
        max_pages=cfg.max_pages,
        timeout=cfg.timeout,
        prefer_ipv4=cfg.prefer_ipv4,
        sync_history=cfg.sync_history,
        history_mode=cfg.history_mode if cfg.history_mode in HISTORY_MODES else "metadata",
        history_max_pages=cfg.history_max_pages,
        history_stop_after_idle_pages=cfg.history_stop_after_idle_pages,
    )


def next_run_at(source: Config | BackupSettings, now: Optional[datetime] = None) -> Optional[datetime]:
    settings = source if isinstance(source, BackupSettings) else settings_for_config(source)
    runs = compute_next_runs(settings, count=1, now=now)
    return runs[0] if runs else None


def configured_backup(
    cfg: Config, settings: BackupSettings, creds: tuple[str, str, str] | None = None,
) -> Config:
    sched = resolve_schedule(settings)
    interval = timedelta(seconds=sched["seconds"]) if sched["mode"] == "interval" else None
    bookmark_user = settings.bookmark_user or cfg.bookmark_user
    formats = settings.formats if settings.formats_configured else cfg.formats
    if creds and creds[0]:
        auth_mode, user, password = creds
    else:
        auth_mode = "encrypted" if (cfg.user and cfg.password) else "public"
        user, password = cfg.user, cfg.password
    return replace(
        cfg,
        bookmark_user=bookmark_user,
        user=user,
        password=password,
        auth_mode=auth_mode,
        formats=formats,
        run_at=sched["run_at"],
        interval=interval,
        delay=settings.delay,
        retries=settings.retries,
        max_errors=settings.max_errors,
        run_on_start=settings.run_on_start,
        stop_after_idle_pages=settings.stop_after_idle_pages,
        max_pages=settings.max_pages,
        timeout=settings.timeout,
        prefer_ipv4=settings.prefer_ipv4,
        sync_history=settings.sync_history,
        history_mode=settings.history_mode if settings.history_mode in HISTORY_MODES else "metadata",
        history_max_pages=settings.history_max_pages,
        history_stop_after_idle_pages=settings.history_stop_after_idle_pages,
    )
