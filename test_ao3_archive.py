import json
import sqlite3
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from unittest.mock import patch

import ao3_backup as backup
from ao3_diff import Difference, compare_exports, compare_snapshots, read_export, read_work_page
from ao3_store import (
    Archive, BackupSettings, VISIT_WINDOW_SECONDS, compute_next_runs, import_legacy, schedule_label,
)
from ao3_web import (
    PER_PAGE, article_html, backup_status, download_filename, home_url, overview_html, render_diff,
    schedule_html, submitted_settings, work_html,
)
from test_ao3_backup import FixtureClient, bookmark


def html_export(*, body="旧正文", start="", end="", css="", chapter="第一个标题"):
    notes = (f'<div class="meta" id="endnotes1"><p>Chapter End Notes</p>'
             f'<blockquote class="userstuff"><p>{end}</p></blockquote></div>' if end else "")
    jump = '<div class="endnote-link"><a href="#endnotes1">Go to notes</a></div>' if end else ""
    opening = (f'<p>Chapter Notes</p><blockquote class="userstuff"><p>{start}</p></blockquote>'
               if start else "")
    return (
        f'<html><head><title>示例作品</title><style>{css}</style></head><body>'
        '<div id="preface"><div class="meta"><h1>示例作品</h1></div></div>'
        f'<div id="chapters"><div class="meta group"><h2 class="heading">Chapter 1: {chapter}</h2>'
        f'{opening}{jump}</div><div class="userstuff"><p>{body}</p></div>{notes}</div></body></html>'
    ).encode()


def work_page(*, body="旧正文", start="", end="", chapter="第一个标题",
              summary="海港的来信。", count="1/?", tags=("悬疑",), single=False, tags_hidden=False):
    def note(classes, text, id_=""):
        return (f'<div class="{classes} module" id="{id_}"><h3 class="heading">Notes:</h3>'
                f'<blockquote class="userstuff"><p>{text}</p></blockquote></div>') if text else ""

    tag_links = "".join(f'<li><a href="/tags/test/works">{tag}</a></li>' for tag in tags)
    if tags_hidden:
        tag_links = '<li id="work_101_category_freeforms"><a href="/works/101/freeforms">Show additional tags</a></li>'
    prose = ('<div class="userstuff module" role="article">'
             f'<h3 class="landmark heading" id="work">Chapter Text</h3><p>{body}</p></div>')
    chapters = prose if single else (
        '<div class="chapter" id="chapter-1"><div class="chapter preface group">'
        f'<h3 class="title"><a href="/works/101/chapters/123">Chapter 1</a>: {chapter}</h3>'
        f'{note("summary", "章节简介测试")}{note("notes", start)}</div>{prose}'
        f'<div class="chapter preface group">{note("end notes", end, "chapter_1_endnotes")}</div></div>'
    )
    return (
        '<html><body><div id="main"><div class="work"><div class="wrapper">'
        '<dl class="work meta group"><dd class="rating tags"><ul><li>'
        '<a href="/tags/General/works">General Audiences</a></li></ul></dd>'
        '<dd class="fandom tags"><ul><li><a href="/tags/test/works">原创作品</a></li></ul></dd>'
        f'<dd class="freeform tags"><ul>{tag_links}</ul></dd>'
        '<dd class="series"><a class="previous" href="/works/100">Previous Work</a>'
        '<span class="position">Part 2 of <a href="/series/2">示例系列</a></span></dd>'
        '<dd class="stats"><dl class="stats"><dd class="words">10</dd>'
        f'<dd class="chapters">{count}</dd></dl></dd></dl></div>'
        '<div id="work-skin"><div id="workskin"><div class="preface group">'
        '<h2 class="title heading"><img alt="(Restricted)" src="/lock.png">示例作品</h2>'
        '<h3 class="byline heading"><a rel="author" href="/users/author">织字人</a></h3>'
        f'{note("summary", summary)}{note("notes", "全篇首注")}</div>'
        f'<div id="chapters">{chapters}</div>'
        f'<div class="afterword preface group">{note("end notes", "全篇尾注", "work_endnotes")}</div>'
        '</div></div></div><div id="comments"><div class="userstuff"><p>读者的评论</p></div></div></body></html>'
    ).encode()


class PageClient(FixtureClient):
    def __init__(self, blurb, html, page):
        super().__init__([blurb], {101: html})
        self.page = page

    def get_bytes(self, path):
        if path.startswith("/works/"):
            self.requests.append(path)
            return self.page
        return super().get_bytes(path)


class SQLiteArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.archive = Archive(self.out)
        self.archive.initialize()
        self.cfg = backup.Config("review", self.out)
        self.old = html_export()
        self.new = html_export(end="&lt;附注&gt;")

    def scan(self, stamp, html, cfg=None, *, page=None, **metadata):
        cfg = cfg or self.cfg
        if page is None:
            fields = {key: metadata[key] for key in ("summary", "tags") if key in metadata}
            page = work_page(end="&lt;附注&gt;" if html == self.new else "", **fields)
        client = PageClient(bookmark(101, "示例作品", stamp, **metadata), html, page)
        state = self.archive.scan_state(cfg.bookmark_user)
        _, ok = backup.run_once(cfg, client, state, threading.Event(), archive=self.archive)
        self.assertTrue(ok)
        return client.requests

    def detail(self, reader=None):
        if reader is None:
            reader, _ = self.archive.reader("")
        return self.archive.detail("101", reader)

    def test_notes_and_body_are_separate_differences(self):
        note_changes = compare_exports(self.old, self.new, {}, {})
        self.assertEqual([change.heading for change in note_changes],
                         ["第 1 章 · 新增章末作者附注"])
        different_text = html_export(body="新正文", start="章首的话", chapter="新章名")
        changes = compare_exports(self.new, different_text, {}, {})
        self.assertEqual({change.heading for change in changes}, {
            "第 1 章 · 修改正文", "第 1 章 · 新增章首作者附注",
            "第 1 章 · 删除章末作者附注", "第 1 章 · 修改章名",
        })

    def test_work_page_and_legacy_export_align(self):
        legacy = html_export(start="章首", end="章末")
        legacy = legacy.replace(
            "<h1>示例作品</h1>".encode(),
            ('<dl><dt>Rating:</dt><dd><a>General Audiences</a></dd>'
             '<dt>Fandom:</dt><dd><a>原创作品</a></dd><dt>Additional Tags:</dt><dd><a>悬疑</a></dd>'
             '<dt>Series:</dt><dd>Part 2 of <a href="/series/2">示例系列</a></dd>'
             '<dt>Stats:</dt><dd>Words: 10 Chapters: 1/?</dd></dl>'
             '<h1>示例作品</h1><div class="byline">by <a>织字人</a></div>'
             '<p>Summary:</p><blockquote class="userstuff"><p>海港的来信。</p></blockquote>'
             '<p>Notes:</p><blockquote class="userstuff"><p>全篇首注</p></blockquote>').encode(),
        ).replace(
            b'<p>Chapter Notes</p>',
            '<p>Chapter Summary</p><blockquote class="userstuff"><p>章节简介测试</p></blockquote>'
            '<p>Chapter Notes</p>'.encode(),
        ).replace(
            b'</body>', '<div id="afterword"><blockquote class="userstuff"><p>全篇尾注</p>'
            '</blockquote></div></body>'.encode(),
        )
        saved = read_export(legacy)
        direct = read_work_page(work_page(start="章首", end="章末"))
        self.assertEqual(compare_snapshots(saved, direct, {}, {}), [])
        self.assertEqual(direct.fields["系列"], ("示例系列",))
        self.assertNotIn("读者的评论", direct.to_markdown({}))
        one_chapter = read_work_page(work_page(single=True, count="1/1"))
        self.assertEqual(len(one_chapter.chapters), 1)
        self.assertNotIn("Chapter Text", one_chapter.to_markdown({}))

    def test_without_attachments_refresh_and_restore(self):
        cfg = replace(self.cfg, formats=())
        self.assertEqual(self.scan(100, self.old, cfg),
                         ["/works/101?view_full_work=true&view_adult=true"])
        reader, _ = self.archive.reader("", visit=True)
        self.assertEqual(self.scan(100, self.new, cfg), [])
        self.scan(100, self.new, replace(cfg, refresh_content=True))
        _, versions, events, _ = self.detail(reader)
        old, new = versions.values()
        self.assertEqual((old.files, new.files), ({}, {}))
        self.assertEqual([event["kind"] for event in events], ["updated", "new"])
        self.assertEqual([d.heading for d in self.archive.compare(old, new)],
                         ["第 1 章 · 新增章末作者附注"])
        reader, _ = self.archive.reader(reader["id"], visit=True)
        for view in ("since", "unread"):
            self.assertIn("第 1 章 · 新增章末作者附注",
                          overview_html(self.archive, reader, view, "", "event"))
        restored = Archive(self.out / "restored")
        self.archive.backup(restored.path)
        version, article = restored.read_article("101", new.id)
        self.assertIn("旧正文", article_html("101", version, article))
        self.assertIn("### 章末作者附注\n\n\\<附注\\>", article.to_markdown(version.metadata))
        with restored.connect(readonly=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM blobs").fetchone()[0], 0)

    def test_incomplete_work_keeps_last_good_version_and_retries(self):
        cfg = replace(self.cfg, formats=())
        self.scan(100, self.old, cfg)
        self.scan(200, self.new, cfg, page=work_page(count="2/?"))
        saved, versions, events, _ = self.detail()
        self.assertEqual(saved["updated_at"], 100)
        self.assertIn("章节数或正文不完整", saved["last_error"])
        self.assertEqual((len(versions), len(events)), (1, 1))
        self.scan(200, self.new, cfg)
        saved, versions, events, _ = self.detail()
        self.assertNotIn("last_error", saved)
        self.assertEqual((len(versions), len(events)), (2, 2))

    def test_hidden_tags_allow_capture_without_reporting_tag_removal(self):
        cfg = replace(self.cfg, formats=())
        self.scan(100, self.old, cfg)
        self.scan(200, self.old, cfg, page=work_page(tags_hidden=True))
        _, versions, events, _ = self.detail()
        self.assertEqual((len(versions), len(events)), (1, 1))

        self.scan(300, self.old, cfg, page=work_page(body="新正文", tags_hidden=True))
        _, versions, events, _ = self.detail()
        before, after = versions.values()
        _, article = self.archive.read_article("101", after.id)
        self.assertEqual(article.hidden_fields, ["附加标签"])
        self.assertEqual(article.fields["附加标签"], ("悬疑",))
        self.assertEqual([diff.heading for diff in self.archive.compare(before, after)], ["第 1 章 · 修改正文"])

        self.scan(400, self.old, cfg, page=work_page(body="新正文", tags=("新标签",)))
        _, versions, events, _ = self.detail()
        self.assertEqual((len(versions), len(events)), (2, 2))
        self.assertEqual(self.archive.read_latest_article("101")[1].fields["附加标签"], ("新标签",))
        self.assertFalse(self.archive.read_latest_article("101")[1].hidden_fields)

    def test_manual_retry_fills_missing_body_and_skips_healthy_works(self):
        cfg = replace(self.cfg, max_errors=1, formats=())
        self.scan(100, self.old, cfg, page=work_page(count="2/?"))
        self.archive.save_capture("102", {"updated_at": 100, "downloaded_at": backup.now_iso()},
                                  read_work_page(work_page()), {})
        self.assertEqual(self.scan(100, self.old, cfg), [])

        client = PageClient(bookmark(101, "示例作品", 100), self.old, work_page(tags_hidden=True))
        state = self.archive.scan_state(cfg.bookmark_user)
        stats, ok = backup.retry_works(cfg, client, self.archive, state, threading.Event())
        self.assertTrue(ok)
        self.assertEqual((stats["seen"], stats["downloaded"], stats["failed"]), (1, 1, 0))
        self.assertEqual(client.requests, ["/works/101?view_full_work=true&view_adult=true"])
        version, article, fallback = self.archive.read_latest_article("101")
        self.assertEqual(version.ao3_updated_at, 100)
        self.assertFalse(fallback)
        self.assertIn("旧正文", article.to_markdown(version.metadata))
        self.assertNotIn("last_error", self.detail()[0])

    def test_mystery_work_reports_unrevealed_body(self):
        with self.assertRaisesRegex(ValueError, "Mystery Work"):
            read_work_page(b"<title>Mystery Work | Archive of Our Own</title><p>No chapter is available.</p>")

    def test_backup_dashboard_upgrades_schema_and_recovers_interrupted_run(self):
        self.scan(100, self.old)
        before = self.archive.read_latest_article("101")
        with self.archive.write() as db:
            db.execute("DROP TABLE backup_runs")
            db.execute("PRAGMA user_version=3")
        self.archive.initialize()
        self.archive.initialize()
        self.assertEqual(before, self.archive.read_latest_article("101"))

        settings = BackupSettings(interval_seconds=3600, retries=2)
        self.archive.set_backup_settings(settings)
        self.assertTrue(self.archive.queue_backup("retry"))
        self.assertFalse(self.archive.queue_backup("retry"))
        first, action, _ = self.archive.claim_backup(None)
        self.assertEqual(action, "retry")
        self.assertTrue(self.archive.queue_backup("scan"))
        second, action, _ = self.archive.claim_backup(None)
        self.assertEqual(action, "scan")
        _, saved, active, last = self.archive.backup_dashboard()
        self.assertEqual(saved, settings)
        self.assertEqual((active[0]["id"], active[0]["status"]), (second, "running"))
        self.assertEqual((last["id"], last["status"]), (first, "interrupted"))
        self.archive.finish_backup(second, "success")
        self.assertIsNone(self.archive.claim_backup(None))

    def test_official_attachment_failure_does_not_block_article(self):
        with patch.object(backup, "download_work", return_value=(False, b"", "暂不可用")):
            self.scan(100, self.old)
        saved, versions, events, _ = self.detail()
        self.assertEqual(len(events), 1)
        self.assertIn("暂不可用", saved["last_error"])
        self.assertTrue(next(iter(versions.values())).document_digest)
        self.assertIn(".html?", self.scan(100, self.old)[0])
        saved, versions, events, _ = self.detail()
        self.assertNotIn("last_error", saved)
        self.assertEqual(len(events), 1)
        self.assertIn("html", next(iter(versions.values())).files)

    def test_refetch_identical_bytes_and_format_fill_do_not_create_events(self):
        self.scan(100, self.old)
        self.assertEqual(len(self.scan(200, self.old)), 2)
        self.assertEqual(self.scan(200, self.old), [])
        cfg = replace(self.cfg, formats=("html", "epub"))
        self.assertIn(".epub?", self.scan(200, self.old, cfg=cfg)[0])
        record, versions, events, _ = self.detail()
        self.assertEqual(record["updated_at"], 200)
        self.assertEqual(len(versions), 1)
        self.assertEqual(len(events), 1)
        version = next(iter(versions.values()))
        self.assertEqual(version.ao3_updated_at, 100)
        self.assertEqual(set(version.files), {"html", "epub"})

    def test_markup_and_metadata_are_reported_independently(self):
        self.scan(100, self.old)
        markup = html_export(css="p {color: black;}")
        self.scan(200, markup)
        self.assertEqual(self.scan(200, markup, note="私人备注"), [])
        self.assertEqual(len(self.scan(200, markup, summary="新简介")), 2)
        _, versions, events, _ = self.detail()
        a, b, c = versions.values()
        self.assertEqual([event["kind"] for event in events], ["metadata", "file", "new"])
        self.assertEqual(self.archive.compare(a, b), [])
        self.assertEqual([d.heading for d in self.archive.compare(a, c)], ["作品资料 · 修改作品简介"])
        self.assertEqual(c.files["html"].digest, b.files["html"].digest)

    def test_write_failure_rolls_back_version_blob_and_event(self):
        self.scan(100, self.old)
        with self.archive.write() as db:
            db.execute("""CREATE TRIGGER block_event BEFORE INSERT ON events
                          BEGIN SELECT RAISE(ABORT, 'test write failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "test write failure"):
            self.scan(200, self.new)
        self.assertEqual(self.archive.scan_state("review")["works"]["101"]["updated_at"], 100)
        with self.archive.write() as db:
            for table in ("blobs", "versions", "events"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 1)
            db.execute("DROP TRIGGER block_event")
        self.scan(200, self.new)
        self.assertEqual(len(self.detail()[1]), 2)

    def test_overview_refresh_and_older_tab_cannot_clear_unread(self):
        self.scan(100, self.old)
        reader, _ = self.archive.reader("", visit=True)
        self.scan(200, self.new)
        first_visit, _ = self.archive.reader(reader["id"], visit=True)
        first_event = self.archive.overview(first_visit)[0]["last_event"]
        self.scan(200, self.new, summary="更新简介")
        next_visit, _ = self.archive.reader(reader["id"], visit=True)
        refresh, _ = self.archive.reader(reader["id"], visit=True)
        self.assertEqual(refresh, next_visit)
        self.assertEqual(self.archive.overview(refresh)[0]["after_visit"], 1)
        status, page = work_html(self.archive, refresh, "101", {})
        self.assertEqual(status, 200)
        self.assertIn("上次读到的版本 ↔ 最新版", page)
        self.assertIn("&lt;附注&gt;", page)
        self.assertIn("第 1 章 · 新增章末作者附注",
                      overview_html(self.archive, refresh, "unread", "", "event"))
        self.archive.mark_read(reader["id"], "101", first_event)
        row = self.archive.overview(refresh)[0]
        self.assertGreater(row["last_event"], row["read_through"])
        with patch("ao3_store.time.time", return_value=refresh["overview_at"] + VISIT_WINDOW_SECONDS):
            later, _ = self.archive.reader(reader["id"], visit=True)
        self.assertEqual(self.archive.overview(later)[0]["after_visit"], 0)
        self.assertGreater(self.archive.overview(later)[0]["last_event"],
                           self.archive.overview(later)[0]["read_through"])
        self.archive.mark_read(reader["id"], "101", row["last_event"])
        self.archive.mark_read(reader["id"], "101", first_event)
        self.assertEqual(self.archive.overview(refresh)[0]["read_through"], row["last_event"])
        self.assertEqual(self.archive.overview(refresh)[0]["after_visit"], 1)

    def test_overview_links_filter_complete_authors_and_tags(self):
        article = read_work_page(work_page())
        tag = "角色 A & B"
        article.fields.update({"作者": ("织字人", "Quill, Jr."), "角色标签": (tag,)})
        self.archive.save_capture("101", {"title": "合著作品", "downloaded_at": "2026-01-01"}, article, {})
        self.archive.save_status("102", {"title": "同作者旧作", "author": "织字人, 另一位",
                                         "freeforms": [tag]})
        self.archive.save_status("103", {"title": "另一个作者", "author": "织字人二号",
                                         "freeforms": [tag + " 的同人"]})
        reader, _ = self.archive.reader("")
        listing = overview_html(self.archive, reader, "all", "", "title")
        self.assertIn('/works/101/latest?view=all&amp;q=&amp;sort=title', listing)
        self.assertIn(escape(home_url("all", sort="title", author="Quill, Jr.")), listing)
        self.assertIn(escape(home_url("all", sort="title", tag=tag)), listing)
        for filters in ({"author": "织字人"}, {"tag": tag}):
            filtered = overview_html(self.archive, reader, "", "", "title", **filters)
            self.assertIn("合著作品", filtered)
            self.assertIn("同作者旧作", filtered)
            self.assertNotIn("另一个作者", filtered)
            self.assertIn(escape(home_url("unread", sort="title", **filters)), filtered)
        self.assertIn("没有匹配的作品。", overview_html(self.archive, reader, "all", "", "title", tag="角色 A"))

    def test_failed_overview_renders_with_queued_backup(self):
        reader, _ = self.archive.reader("")
        self.assertTrue(self.archive.queue_backup("retry"))
        empty = overview_html(self.archive, reader, "failed", "", "event")
        self.assertIn("没有抓取问题。", empty)
        self.assertIn("排队中 · 重试失败或缺失项", empty)
        self.scan(100, self.old)
        self.archive.save_status("102", {"title": "等待抓取的作品", "error_count": 1})
        failed = overview_html(self.archive, reader, "failed", "", "event")
        self.assertIn("等待抓取的作品", failed)
        self.assertIn("全文抓取失败", failed)
        self.assertNotIn("示例作品", failed)
        self.assertIn("排队中 · 重试失败或缺失项", failed)

    def test_opened_article_marks_only_updates_through_displayed_version(self):
        self.scan(100, self.old)
        reader, _ = self.archive.reader("", visit=True)
        self.scan(200, self.new)
        opened, _, _ = self.archive.read_latest_article("101")
        opened_event = self.archive.overview(reader)[0]["last_event"]
        self.scan(300, self.old, page=work_page(body="更新的正文"))

        self.archive.mark_article_read(reader, "101", opened.id)
        row = self.archive.overview(reader)[0]
        self.assertEqual(row["read_through"], opened_event)
        self.assertGreater(row["last_event"], opened_event)

        latest, _, _ = self.archive.read_latest_article("101")
        self.archive.mark_article_read(reader, "101", latest.id)
        self.archive.mark_article_read(reader, "101", opened.id)
        row = self.archive.overview(reader)[0]
        self.assertEqual(row["last_event"], row["read_through"])
        self.assertEqual(row["after_visit"], 2)

    def test_latest_article_uses_saved_body_and_reports_fallback(self):
        self.scan(100, self.old)
        first, _, fallback = self.archive.read_latest_article("101")
        self.assertFalse(fallback)
        with self.archive.write() as db:
            self.archive._add_version(db, "101", 150, None, "legacy", {}, {}, parse_error="缺少章节")
        version, body, fallback = self.archive.read_latest_article("101")
        self.assertEqual(version.id, first.id)
        self.assertTrue(fallback)
        self.assertIn("留存版", article_html("101", version, body, fallback=fallback))
        self.scan(200, self.new)
        version, body, fallback = self.archive.read_latest_article("101")
        self.assertGreater(version.id, first.id)
        self.assertFalse(fallback)
        self.assertIn("&lt;附注&gt;", article_html("101", version, body))
        self.assertIsNone(self.archive.read_latest_article("999"))

    def test_import_is_idempotent_and_online_backup_restores(self):
        source = self.out / "file-archive"
        (source / "works").mkdir(parents=True)
        directory = source / "versions" / "101"
        directory.mkdir(parents=True)
        (directory / "100.html").write_bytes(self.old)
        (source / "works" / "current.html").write_bytes(self.new)
        state = {
            "user": "review",
            "works": {
                "101": {"file": "current.html", "updated_at": 200, "title": "示例作品"},
                "102": {"title": "下载失败", "error_count": 3, "last_error": "HTTP 404"},
            },
        }
        state_file = source / "state.json"
        state_file.write_text(json.dumps(state), encoding="utf-8")
        result = import_legacy(self.archive, source)
        self.assertEqual((result.works, result.files, result.missing), (2, 2, ()))
        self.assertTrue(import_legacy(self.archive, source).already_imported)
        record, versions, events, seen = self.detail()
        self.assertEqual(record["updated_at"], 200)
        self.assertEqual(len(versions), len(events))
        self.assertGreaterEqual(seen, events[0]["id"])
        old, new = versions.values()
        self.assertIsNone(old.captured_at)
        self.assertEqual(self.archive.read_file("101", old.id, "html")[1], self.old)

        restored = Archive(self.out / "restored")
        self.archive.backup(restored.path)
        self.assertEqual(restored.read_file("101", new.id, "html")[1], self.new)
        self.assertEqual(restored.scan_state("review")["works"]["102"]["error_count"], 3)
        self.assertEqual(state_file.read_text(encoding="utf-8"), json.dumps(state))
        self.assertEqual((directory / "100.html").read_bytes(), self.old)

    def test_download_menu_and_export_filename(self):
        self.scan(100, self.old)
        reader, _ = self.archive.reader("")
        _, detail = work_html(self.archive, reader, "101", {})
        self.assertIn('class="download-menu"', detail)
        self.assertIn("Markdown (.md)", detail)
        self.assertIn("JSON (.json)", detail)
        self.assertIn("原始 HTML (.html)", detail)
        version, article, _ = self.archive.read_latest_article("101")
        self.assertIn("html", version.files)
        reader_page = article_html("101", version, article)
        self.assertIn('class="download-menu"', reader_page)
        self.assertIn("原始 HTML (.html)", reader_page)
        header = download_filename("101", 1, "潮汐/笔记", "md")
        self.assertIn('filename="ao3-101-1.md"', header)
        self.assertIn("filename*=UTF-8''101_%E6%BD%AE%E6%B1%90_%E7%AC%94%E8%AE%B0.md", header)

    def test_overview_search_id_filters_sort_pagination_and_seen(self):
        reader, _ = self.archive.reader("", visit=True)
        many_tags = tuple(f"标签{i}" for i in range(13))
        article = read_work_page(work_page(tags=many_tags, count="1/?"))
        self.archive.save_capture("101", {
            "title": "连载星海", "author": "甲", "chapters": "1/?", "words": 12000,
            "summary": "海港的来信。",
            "downloaded_at": "2026-02-01T10:00:00", "bookmark_tags": ["必看"], "bookmark_notes": "很好看",
        }, article, {})
        self.archive.save_status("102", {"title": "完结短篇", "author": "乙", "chapters": "1/1", "words": 500,
                                         "error_count": 1, "last_error": "HTTP 404"})
        reader, _ = self.archive.reader(reader["id"], visit=True)

        by_id = overview_html(self.archive, reader, "all", "101", "words")
        self.assertIn("连载星海", by_id)
        self.assertNotIn("完结短篇", by_id)
        self.assertIn("+ 展开其余 3 个标签", by_id)
        self.assertIn("12,000 字", by_id)
        self.assertIn("书签备注", by_id)
        self.assertIn('class="work-body has-about"', by_id)
        self.assertIn('class="card-summary-wrap is-collapsed"', by_id)
        self.assertIn("展开简介", by_id)

        noted_only = overview_html(self.archive, reader, "all", "", "event", wip=True, noted=True)
        self.assertIn("连载星海", noted_only)
        self.assertNotIn("完结短篇", noted_only)

        failed_page = overview_html(self.archive, reader, "failed", "", "event")
        self.assertIn('href="/works/102?view=failed', failed_page)
        self.assertNotIn('/works/102/latest', failed_page)

        since_page = overview_html(self.archive, reader, "since", "", "event")
        self.assertIn("标为已查看", since_page)
        self.assertTrue(self.archive.mark_overview_seen(reader["id"]))
        reader, _ = self.archive.reader(reader["id"], visit=True)
        self.assertEqual(self.archive.overview(reader)[0]["after_visit"], 0)

        for idx in range(200, 200 + PER_PAGE + 2):
            self.archive.save_status(str(idx), {"title": f"作品{idx}", "words": idx})
        page1 = overview_html(self.archive, reader, "all", "", "words", page_num=1)
        page2 = overview_html(self.archive, reader, "all", "", "words", page_num=2)
        self.assertIn('aria-label="作品分页"', page1)
        self.assertIn("第 2/2 页", page2)

    def test_long_paragraph_diff_and_reader_controls(self):
        long_old = "甲" * 1000 + "旧片段" + "乙" * 1000
        long_new = "甲" * 1000 + "新内容" + "乙" * 1000
        diff_html = render_diff(Difference("第 1 章", "正文", (long_old,), (long_new,)))
        self.assertIn("<mark>旧片段</mark>", diff_html)
        self.assertIn("<mark>新内容</mark>", diff_html)
        self.assertIn("…", diff_html)

        word_diff_html = render_diff(Difference("作品资料", "字数", ("4,120",), ("8,350",)))
        self.assertIn("4,120 字", word_diff_html)
        self.assertIn("8,350 字", word_diff_html)
        self.assertIn("+4,230 字", word_diff_html)

        pure_add_diff = render_diff(Difference("第 1 章", "正文", ("第一段",), ("第一段", "新增的第二段")))
        self.assertIn('class="diff-pair is-single"', pure_add_diff)
        self.assertIn("新增段落", pure_add_diff)
        self.assertIn("新增的第二段", pure_add_diff)
        self.assertNotIn('class="diff-key"', pure_add_diff)

        tag_add_diff = render_diff(Difference("作品资料", "附加标签", ("旧标签",), ("旧标签", "新标签")))
        self.assertIn('class="diff-pair is-single"', tag_add_diff)
        self.assertIn(">新增<", tag_add_diff)
        self.assertNotIn("新增段落", tag_add_diff)
        self.assertNotIn('class="diff-key"', tag_add_diff)

        self.scan(100, self.old)
        self.scan(200, self.new)
        _, versions, _, _ = self.detail()
        old_ver, new_ver = versions.values()
        _, old_article = self.archive.read_article("101", old_ver.id)
        ctx = self.archive.version_info("101", old_ver.id)
        page_html = article_html("101", old_ver, old_article, version_ctx=ctx)
        self.assertIn("正文阅读", page_html)
        self.assertIn("正在阅读历史存档（第 1 / 2 版）", page_html)
        self.assertIn('id="reader-font"', page_html)
        self.assertIn('<option value="sans">现代黑体</option>', page_html)
        self.assertIn('<option value="wenkai">霞鹜文楷（屏显）</option>', page_html)
        self.assertIn('/fonts/wenkai/style.css', page_html)
        self.assertIn('id="reader-size"', page_html)
        self.assertIn('id="reader-width"', page_html)
        self.assertIn('class="ao3-work-meta"', page_html)
        self.assertIn('id="reader-prefs-popover"', page_html)
        self.assertEqual(page_html.count('<h1 data-tkey="meta.title">'), 1)
        self.assertNotIn('id="reader-sidebar"', page_html)
        self.assertIn('id="reading-progress"', page_html)
        for theme_id in ("sage", "lavender", "crimson", "dusk", "midnight"):
            self.assertIn(f'value="{theme_id}"', page_html)
        self.assertNotIn("章节目录 · 1 章", page_html)
        self.assertNotIn('id="reader-toc-popover"', page_html)
        self.assertNotIn('id="reader-bottom-nav"', page_html)

        two_ch = read_work_page(work_page(single=True, count="1/1"))
        two_ch.chapters.append(two_ch.chapters[0])
        multi_html = article_html("101", new_ver, two_ch)
        self.assertIn("章节目录 · 2 章", multi_html)
        self.assertIn('id="reader-toc-popover"', multi_html)
        self.assertIn('id="reader-bottom-nav"', multi_html)
        self.assertIn('id="reader-prev-btn"', multi_html)
        self.assertIn('id="reader-next-btn"', multi_html)
        self.assertEqual(multi_html.count("下一章 →"), 1)
        self.assertNotIn('class="chapter-nav"', multi_html)

    def test_retry_works_preserves_bookmark_notes_and_tags(self):
        cfg = replace(self.cfg, formats=("html",))
        self.scan(100, self.old, cfg, note="保留的书签备注", tags=("保留标签",))
        state = self.archive.scan_state(cfg.bookmark_user)
        state["works"]["101"]["bookmark_tags"] = ["收藏夹标签"]
        self.archive.save_status("101", state["works"]["101"])
        blurb = {"object_id": 101, "title": "示例作品", "updated_at": 100}
        stats = backup.run_stats()
        client = PageClient(bookmark(101, "示例作品", 100), self.old, work_page())
        backup._archive_work(cfg, client, self.archive, state["works"], blurb, threading.Event(), stats, retry=True)
        saved = self.archive.scan_state(cfg.bookmark_user)["works"]["101"]
        self.assertEqual(saved["bookmark_notes"], "保留的书签备注")
        self.assertEqual(saved["bookmark_tags"], ["收藏夹标签"])

    def test_schedule_modes_validation_and_next_runs(self):
        tz = timezone(timedelta(hours=8))
        now = datetime(2026, 2, 28, 19, 20, tzinfo=tz)

        fixed_6h = submitted_settings({
            "schedule_mode": ["interval"],
            "interval_value": ["6"],
            "interval_unit": ["hour"],
            "anchor_mode": ["fixed"],
            "run_at": ["03:30"],
            "delay": ["1.5"],
            "retries": ["4"],
            "max_errors": ["5"],
        })
        self.assertEqual(
            compute_next_runs(fixed_6h, count=3, now=now),
            [
                datetime(2026, 2, 28, 21, 30, tzinfo=tz),
                datetime(2026, 3, 1, 3, 30, tzinfo=tz),
                datetime(2026, 3, 1, 9, 30, tzinfo=tz),
            ],
        )

        after_30m = submitted_settings({
            "schedule_mode": ["interval"],
            "interval_value": ["30"],
            "interval_unit": ["minute"],
            "anchor_mode": ["after"],
            "run_at": ["03:30"],
            "delay": ["1.5"],
            "retries": ["4"],
            "max_errors": ["5"],
        })
        self.assertEqual(compute_next_runs(after_30m, count=1, now=now)[0], now + timedelta(minutes=30))

        weekly = submitted_settings({
            "schedule_mode": ["weekly"],
            "weekdays": ["0", "5"],
            "run_at": ["04:15"],
            "delay": ["1.5"],
            "retries": ["4"],
            "max_errors": ["5"],
        })
        self.assertEqual(weekly.weekdays, (0, 5))
        self.assertEqual(
            compute_next_runs(weekly, count=3, now=now),
            [
                datetime(2026, 3, 2, 4, 15, tzinfo=tz),
                datetime(2026, 3, 7, 4, 15, tzinfo=tz),
                datetime(2026, 3, 9, 4, 15, tzinfo=tz),
            ],
        )

        monthly_eom = submitted_settings({
            "schedule_mode": ["monthly"],
            "month_day": ["31"],
            "run_at": ["02:00"],
            "delay": ["1.5"],
            "retries": ["4"],
            "max_errors": ["5"],
        })
        self.assertEqual(
            compute_next_runs(monthly_eom, count=3, now=datetime(2026, 2, 28, 1, 0, tzinfo=tz)),
            [
                datetime(2026, 2, 28, 2, 0, tzinfo=tz),
                datetime(2026, 3, 31, 2, 0, tzinfo=tz),
                datetime(2026, 4, 30, 2, 0, tzinfo=tz),
            ],
        )

        manual = submitted_settings({
            "schedule_mode": ["manual"],
            "run_at": ["03:30"],
            "delay": ["1.5"],
            "retries": ["4"],
            "max_errors": ["5"],
        })
        self.assertEqual(compute_next_runs(manual, count=3, now=now), [])
        self.assertIn("仅手动", schedule_label(manual))
        self.assertIn("已关闭自动定时", backup_status({}, [], None, manual)["upcoming"])

        self.archive.set_backup_settings(weekly)
        reader, _ = self.archive.reader("1234", visit=True)
        html = schedule_html(self.archive, reader)
        self.assertIn('name="schedule_mode" value="manual"', html)
        self.assertIn('id="backup-interval-unit"', html)
        self.assertIn('id="backup-schedule-preview"', html)

        with self.assertRaisesRegex(ValueError, "至少选择一个星期"):
            submitted_settings({
                "schedule_mode": ["weekly"],
                "run_at": ["03:30"],
                "delay": ["1.5"],
                "retries": ["4"],
                "max_errors": ["5"],
            })

    def test_scheduler_respects_manual_mode_and_queued_jobs(self):
        manual = BackupSettings(schedule_mode="manual", run_at="03:30")
        self.archive.set_backup_settings(manual)
        self.archive.queue_backup("scan")
        cfg = replace(self.cfg, once=False, run_on_start=True)
        stop = threading.Event()
        calls: list[str] = []

        def fake_pass(pass_cfg, action):
            calls.append(action)
            threading.Timer(0.05, stop.set).start()
            return True, backup.run_stats()

        with patch.object(backup, "BACKUP_POLL_SECONDS", 0.01):
            backup.run_scheduler(cfg, self.archive, stop, fake_pass)

        self.assertEqual(calls, ["scan"])
        scheduler, saved, _, last = self.archive.backup_dashboard()
        self.assertEqual(saved, manual)
        self.assertEqual(scheduler["next_run"], 0)
        self.assertEqual((last["action"], last["source"], last["status"]), ("scan", "manual", "success"))

    def test_encrypted_and_cookie_credentials_storage(self):
        self.archive.set_ao3_credentials("encrypted", "my_ao3_user", "SuperSecretAO3!")
        key_file = self.out / ".credentials.key"
        self.assertTrue(key_file.is_file())
        with self.archive.connect(readonly=True) as db:
            raw_row = db.execute("SELECT value FROM settings WHERE key='ao3_credentials'").fetchone()[0]
        self.assertNotIn("SuperSecretAO3!", raw_row)

        status = self.archive.ao3_credentials_status()
        self.assertEqual(status["auth_mode"], "encrypted")
        self.assertEqual(status["user"], "my_ao3_user")
        self.assertTrue(status["has_password"])
        self.assertNotIn("SuperSecretAO3!", json.dumps(status))

        self.assertEqual(
            self.archive.decrypted_ao3_credentials(),
            ("encrypted", "my_ao3_user", "SuperSecretAO3!"),
        )

        # Updating username without re-typing password preserves encrypted secret.
        self.archive.set_ao3_credentials("encrypted", "renamed_user", "")
        self.assertEqual(
            self.archive.decrypted_ao3_credentials(),
            ("encrypted", "renamed_user", "SuperSecretAO3!"),
        )

        # Cookie-only mode discards password completely and supports expiry tracking.
        (self.out / "cookies.txt").write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        self.archive.set_ao3_credentials("cookie", "cookie_user")
        self.assertEqual(self.archive.decrypted_ao3_credentials(), ("cookie", "cookie_user", ""))
        self.assertFalse(self.archive.ao3_credentials_status()["has_password"])
        self.archive.mark_ao3_cookie_expired(True)
        self.assertTrue(self.archive.ao3_credentials_status()["cookie_expired"])

        # Switching to public cleans credentials and cookie file when requested.
        self.archive.set_ao3_credentials("public", clear_cookie_file=True)
        self.assertEqual(self.archive.decrypted_ao3_credentials(), ("public", "", ""))
        self.assertFalse((self.out / "cookies.txt").exists())

    def test_web_auth_setup_login_password_rotation_and_reset(self):
        token1 = self.archive.ensure_setup_token()
        self.assertEqual(token1, self.archive.ensure_setup_token())
        self.assertFalse(self.archive.verify_setup_token("WRONG-TOKEN"))
        self.assertFalse(self.archive.verify_setup_token("中文口令—测试"))
        self.assertTrue(self.archive.verify_setup_token(token1.replace("-", "—")))
        self.assertTrue(self.archive.verify_setup_token(token1.lower().replace("-", "")))

        sess1 = self.archive.setup_web_auth("sitepass123")
        self.assertTrue(self.archive.has_web_auth())
        self.assertFalse((self.out / ".setup_token").exists())
        self.assertTrue(self.archive.verify_session_token(sess1))
        self.assertFalse(self.archive.verify_session_token(sess1[:-1] + ("0" if sess1[-1] != "0" else "1")))

        sess2 = self.archive.change_web_password("sitepass123", "newpass456")
        self.assertFalse(self.archive.verify_session_token(sess1))
        self.assertTrue(self.archive.verify_session_token(sess2))

        token2 = self.archive.reset_web_auth()
        self.assertFalse(self.archive.has_web_auth())
        self.assertTrue(self.archive.verify_setup_token(token2))

    def test_http_site_auth_setup_login_and_account_flows(self):
        import http.cookiejar
        import urllib.error
        import urllib.parse
        import urllib.request
        from ao3_web import serve

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        login_calls = []

        def fake_ao3_login(out_dir, user, password, *, timeout=60, prefer_v4=True):
            login_calls.append((user, password))
            if password == "bad-ao3-password":
                raise ValueError("AO3 登录失败：请核对用户名/密码，或确认未被验证码拦截")
            (out_dir / "cookies.txt").write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

        server_box = {}
        bound = threading.Event()

        def on_bind(srv):
            server_box["srv"] = srv
            bound.set()

        thread = threading.Thread(
            target=serve,
            args=(self.archive, "127.0.0.1", 0),
            kwargs={"ao3_login_fn": fake_ao3_login, "on_bind": on_bind},
            daemon=True,
        )
        thread.start()
        self.assertTrue(bound.wait(3))
        srv = server_box["srv"]
        base = f"http://127.0.0.1:{srv.server_port}"

        def fetch(opener, path, data=None, *, headers=None):
            encoded = urllib.parse.urlencode(data, doseq=True).encode("utf-8") if data is not None else None
            req = urllib.request.Request(
                base + path, data=encoded, method="POST" if data is not None else "GET", headers=headers or {},
            )
            try:
                with opener.open(req, timeout=5) as resp:
                    return resp.status, resp.headers, resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                try:
                    return exc.code, exc.headers, exc.read().decode("utf-8")
                finally:
                    exc.close()

        try:
            jar = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect())

            status, _, body = fetch(opener, "/health")
            self.assertEqual((status, body), (200, "ok\n"))

            status, font_headers, _ = fetch(opener, "/fonts/wenkai/style.css")
            self.assertEqual(status, 200)
            self.assertIn("text/css", font_headers.get("Content-Type", ""))
            self.assertIn("font-src 'self'", font_headers.get("Content-Security-Policy", ""))
            status, _, _ = fetch(opener, "/fonts/wenkai/files/bad.woff2")
            self.assertEqual(status, 404)
            status, _, _ = fetch(opener, "/fonts/wenkai/files/../../etc/passwd")
            self.assertEqual(status, 404)

            status, svg_headers, svg_body = fetch(opener, "/favicon.svg")
            self.assertEqual(status, 200)
            self.assertIn("image/svg+xml", svg_headers.get("Content-Type", ""))
            self.assertIn("img-src 'self'", svg_headers.get("Content-Security-Policy", ""))
            self.assertIn("<svg", svg_body)
            with opener.open(base + "/favicon.ico", timeout=5) as ico_resp:
                self.assertEqual(ico_resp.status, 200)
                self.assertIn("image/x-icon", ico_resp.headers.get("Content-Type", ""))
                self.assertTrue(ico_resp.read().startswith(b"\x00\x00\x01\x00"))
            with opener.open(base + "/apple-touch-icon.png", timeout=5) as png_resp:
                self.assertEqual(png_resp.status, 200)
                self.assertIn("image/png", png_resp.headers.get("Content-Type", ""))
                self.assertTrue(png_resp.read().startswith(b"\x89PNG"))

            status, headers, _ = fetch(opener, "/")
            self.assertEqual(status, 303)
            self.assertEqual(headers["Location"], "/setup")

            status, _, setup_body = fetch(opener, "/setup")
            self.assertEqual(status, 200)
            self.assertIn('href="/favicon.svg"', setup_body)
            self.assertIn('href="/favicon.ico"', setup_body)
            self.assertIn('href="/apple-touch-icon.png"', setup_body)
            self.assertNotIn('name="ao3_auth_mode"', setup_body)
            self.assertNotIn('name="bookmark_user"', setup_body)
            proof_val = setup_body.split('name="proof" value="', 1)[1].split('"', 1)[0]
            setup_token = self.archive.ensure_setup_token()

            # Non-ASCII setup token returns clean 400 error instead of dropping the connection.
            status, _, bad_setup_body = fetch(opener, "/setup", {
                "proof": proof_val,
                "setup_token": "错误—口令",
                "web_password": "secret-site-password",
                "web_password_confirm": "secret-site-password",
            })
            self.assertEqual(status, 400)
            self.assertIn("初始化口令不正确", bad_setup_body)
            self.assertFalse(self.archive.has_web_auth())

            status, headers, _ = fetch(opener, "/setup", {
                "proof": proof_val,
                "setup_token": setup_token,
                "web_password": "secret-site-password",
                "web_password_confirm": "secret-site-password",
            })
            self.assertEqual((status, headers["Location"]), (303, "/"))
            self.assertEqual(login_calls, [])

            status, _, home_body = fetch(opener, "/")
            self.assertEqual(status, 200)
            self.assertIn("账号安全", home_body)
            self.assertIn('href="/schedule"', home_body)
            self.assertIn('href="/logs"', home_body)
            self.assertIn('id="sort" name="sort" data-auto-submit', home_body)
            self.assertIn('class="button js-hide" type="submit">应用</button>', home_body)
            self.assertNotIn('id="backup-settings"', home_body)
            self.assertNotIn('id="backup-logs"', home_body)
            home_proof = home_body.split('name="proof" value="', 1)[1].split('"', 1)[0]

            # Save bookmark user in dedicated /schedule settings page and verify /logs page.
            status, _, sched_body = fetch(opener, "/schedule")
            self.assertEqual(status, 200)
            self.assertIn('id="backup-settings-form"', sched_body)
            status, headers, _ = fetch(opener, "/schedule", {
                "proof": home_proof,
                "bookmark_user": "alice_bm",
                "formats_present": "1",
                "formats": ["epub"],
                "schedule_mode": "interval",
                "interval_value": "6",
                "interval_unit": "hour",
                "anchor_mode": "fixed",
                "run_at": "02:30",
                "delay": "2",
                "retries": "3",
                "max_errors": "3",
            })
            self.assertEqual((status, headers["Location"]), (303, "/schedule?saved=1"))
            status, _, sched_saved_body = fetch(opener, "/schedule?saved=1")
            self.assertEqual(status, 200)
            self.assertIn("alice_bm", sched_saved_body)
            self.assertIn("抓取设置已保存。", sched_saved_body)

            status, _, logs_body = fetch(opener, "/logs")
            self.assertEqual(status, 200)
            self.assertIn('id="backup-log"', logs_body)
            status, headers, _ = fetch(opener, "/backup?from=logs", {
                "proof": home_proof,
                "action": "scan",
            })
            self.assertEqual((status, headers["Location"]), (303, "/logs?backup=queued"))

            # Unauthenticated browser cannot access home or API status.
            anon = urllib.request.build_opener(NoRedirect())
            status, headers, _ = fetch(anon, "/")
            self.assertEqual(status, 303)
            self.assertEqual(headers["Location"], "/login")
            status, _, _ = fetch(anon, "/backup/status")
            self.assertEqual(status, 401)

            # New browser logs in with wrong then correct password, updates backup settings & rotates site password.
            jar2 = http.cookiejar.CookieJar()
            opener2 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar2), NoRedirect())
            _, _, login_page = fetch(opener2, "/login")
            login_proof = login_page.split('name="proof" value="', 1)[1].split('"', 1)[0]

            status, _, _ = fetch(opener2, "/login", {"proof": login_proof, "next": "/", "password": "wrong"})
            self.assertEqual(status, 401)

            status, headers, _ = fetch(opener2, "/login", {
                "proof": login_proof, "next": "/", "password": "secret-site-password",
            })
            self.assertEqual((status, headers["Location"]), (303, "/"))

            status, acct_headers, acct_body = fetch(opener2, "/account")
            self.assertEqual(status, 200)
            self.assertIn("connect-src 'self'", acct_headers.get("Content-Security-Policy", ""))
            self.assertIn("auth-slider", acct_body)
            self.assertIn('id="site-logout-form"', acct_body)
            self.assertIn("退出 AO3 账号", acct_body)
            self.assertIn('id="confirm-popover"', acct_body)
            self.assertNotIn('name="verify_login"', acct_body)
            self.assertIn('id="site-logout-form"', sched_body)
            self.assertIn('id="site-logout-form"', logs_body)
            self.assertIn('id="site-logout-form"', home_body)
            acct_proof = acct_body.split('name="proof" value="', 1)[1].split('"', 1)[0]

            # Invalid AO3 password is always checked online and rejected before writing to DB.
            status, _, bad_cred_body = fetch(opener2, "/account", {
                "proof": acct_proof,
                "action": "credentials",
                "ao3_auth_mode": "encrypted",
                "ao3_user": "alice_ao3",
                "ao3_password": "bad-ao3-password",
            })
            self.assertEqual(status, 400)
            self.assertIn("AO3 登录失败", bad_cred_body)
            self.assertEqual(self.archive.decrypted_ao3_credentials(), ("", "", ""))

            # Valid AO3 password passes live check, saves Cookie, and stores encrypted password.
            status, headers, _ = fetch(opener2, "/account", {
                "proof": acct_proof,
                "action": "credentials",
                "ao3_auth_mode": "encrypted",
                "ao3_user": "alice_ao3",
                "ao3_password": "good-ao3-password",
            })
            self.assertEqual((status, headers["Location"]), (303, "/account?saved=credentials_verified"))
            self.assertEqual(self.archive.decrypted_ao3_credentials(), ("encrypted", "alice_ao3", "good-ao3-password"))

            # Switching to cookie-only validates live and drops saved password.
            status, headers, _ = fetch(opener2, "/account", {
                "proof": acct_proof,
                "action": "credentials",
                "ao3_auth_mode": "cookie",
                "ao3_user": "alice_ao3",
                "ao3_password": "ao3-one-time-password",
            })
            self.assertEqual((status, headers["Location"]), (303, "/account?saved=credentials_verified"))
            self.assertEqual(self.archive.decrypted_ao3_credentials(), ("cookie", "alice_ao3", ""))
            self.assertEqual(
                login_calls,
                [
                    ("alice_ao3", "bad-ao3-password"),
                    ("alice_ao3", "good-ao3-password"),
                    ("alice_ao3", "ao3-one-time-password"),
                ],
            )

            status, headers, _ = fetch(opener2, "/account", {
                "proof": acct_proof,
                "action": "password",
                "current_password": "secret-site-password",
                "new_password": "rotated-password-999",
                "confirm_password": "rotated-password-999",
            })
            self.assertEqual((status, headers["Location"]), (303, "/account?saved=password"))

            # First session cookie was invalidated by password rotation.
            status, headers, _ = fetch(opener, "/")
            self.assertEqual(status, 303)
            self.assertEqual(headers["Location"], "/login")
        finally:
            srv.shutdown()
            thread.join(timeout=2)

    def test_scheduler_awaits_setup_and_handles_cookie_expiry(self):
        cfg = replace(self.cfg, bookmark_user="", once=False, run_on_start=True)
        stop = threading.Event()
        threading.Timer(0.05, stop.set).start()
        with patch.object(backup, "BACKUP_POLL_SECONDS", 0.01):
            backup.run_scheduler(cfg, self.archive, stop, lambda c, a: (True, backup.run_stats()))
        self.assertTrue((self.out / ".setup_pending").exists())
        self.assertEqual(backup.healthcheck(self.out, 48.0), 0)
        scheduler, _, _, _ = self.archive.backup_dashboard()
        self.assertTrue(scheduler.get("awaiting_setup"))

        # Expired cookie marks cookie_expired=True cleanly.
        self.archive.set_ao3_credentials("cookie", "cookie_user")
        expired_cfg = replace(self.cfg, auth_mode="cookie", user="cookie_user", password="")
        fake_client = backup.AO3Client(expired_cfg)
        with patch.object(fake_client, "get_text", return_value='<form action="/users/login">'):
            self.assertFalse(fake_client.verify_cookie_session())
        self.archive.mark_ao3_cookie_expired(True)
        self.assertTrue(self.archive.ao3_credentials_status()["cookie_expired"])

    def test_async_ao3_credential_verification_progress_errors_and_cancel(self):
        import http.cookiejar
        import time
        import urllib.error
        import urllib.parse
        import urllib.request
        from ao3_web import serve

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        token = self.archive.ensure_setup_token()
        self.assertTrue(self.archive.verify_setup_token(token))
        self.archive.setup_web_auth("sitepass123")

        waiting_429 = threading.Event()

        def scripted_login(out_dir, user, password, *, timeout=60, prefer_v4=True, retries=3, stop=None, status_cb=None):
            if status_cb:
                status_cb("正在连接 AO3 获取登录安全令牌…")
            if password == "slow-429-cancel":
                if status_cb:
                    status_cb("AO3 触发限流（HTTP 429），等待第 2/3 次重试（剩余 30 秒）")
                waiting_429.set()
                assert stop is not None
                if stop.wait(5):
                    raise InterruptedError("收到停止信号")
                return
            if password == "fail-429":
                if status_cb:
                    status_cb("AO3 触发限流（HTTP 429），等待第 2/3 次重试（剩余 15 秒）")
                time.sleep(0.05)
                raise ValueError("AO3 请求过于频繁（HTTP 429 限流），自动重试 3 次后仍受限，请稍候几分钟后再试")
            time.sleep(0.05)
            (out_dir / "cookies.txt").write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

        server_box = {}
        bound = threading.Event()
        thread = threading.Thread(
            target=serve,
            args=(self.archive, "127.0.0.1", 0),
            kwargs={"ao3_login_fn": scripted_login, "on_bind": lambda s: (server_box.setdefault("srv", s), bound.set())},
            daemon=True,
        )
        thread.start()
        self.assertTrue(bound.wait(3))
        srv = server_box["srv"]
        base = f"http://127.0.0.1:{srv.server_port}"

        def fetch(opener, path, data=None, *, headers=None):
            encoded = urllib.parse.urlencode(data, doseq=True).encode("utf-8") if data is not None else None
            req = urllib.request.Request(
                base + path, data=encoded, method="POST" if data is not None else "GET", headers=headers or {},
            )
            try:
                with opener.open(req, timeout=5) as resp:
                    return resp.status, resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                try:
                    return exc.code, exc.read().decode("utf-8")
                finally:
                    exc.close()

        try:
            jar = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect())
            _, login_html = fetch(opener, "/login")
            login_proof = login_html.split('name="proof" value="', 1)[1].split('"', 1)[0]
            status, _ = fetch(opener, "/login", {"proof": login_proof, "next": "/", "password": "sitepass123"})
            self.assertEqual(status, 303)

            _, acct_body = fetch(opener, "/account")
            acct_proof = acct_body.split('name="proof" value="', 1)[1].split('"', 1)[0]
            fetch_hdrs = {"X-Requested-With": "fetch"}

            # 1) Long 429 retry starts asynchronously (202 immediate) and reports live status, then cancels cleanly.
            t0 = time.monotonic()
            status, raw = fetch(opener, "/account", {
                "proof": acct_proof, "action": "credentials", "ao3_auth_mode": "encrypted",
                "ao3_user": "alice_ao3", "ao3_password": "slow-429-cancel",
            }, headers=fetch_hdrs)
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertEqual(status, 202)
            self.assertEqual(json.loads(raw)["state"], "running")
            self.assertTrue(waiting_429.wait(2))

            status, raw = fetch(opener, "/account/credentials/status")
            self.assertEqual(status, 200)
            snap = json.loads(raw)
            self.assertEqual((snap["state"], snap["tone"]), ("running", "warn"))
            self.assertIn("429", snap["message"])

            status, raw = fetch(opener, "/account/credentials/cancel", {"proof": acct_proof}, headers=fetch_hdrs)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["state"], "cancelled")
            self.assertEqual(self.archive.decrypted_ao3_credentials(), ("", "", ""))

            # 2) Failed verification exposes exact error message over status endpoint without saving.
            status, _ = fetch(opener, "/account", {
                "proof": acct_proof, "action": "credentials", "ao3_auth_mode": "cookie",
                "ao3_user": "alice_ao3", "ao3_password": "fail-429",
            }, headers=fetch_hdrs)
            self.assertEqual(status, 202)
            for _ in range(40):
                _, raw = fetch(opener, "/account/credentials/status")
                snap = json.loads(raw)
                if snap["state"] != "running":
                    break
                time.sleep(0.03)
            self.assertEqual((snap["state"], snap["tone"]), ("failed", "error"))
            self.assertIn("HTTP 429 限流", snap["message"])
            self.assertEqual(self.archive.decrypted_ao3_credentials(), ("", "", ""))

            # 3) Successful async check persists encrypted credentials & status pill, then AO3 logout clears them & cookies.
            status, _ = fetch(opener, "/account", {
                "proof": acct_proof, "action": "credentials", "ao3_auth_mode": "encrypted",
                "ao3_user": "alice_ao3", "ao3_password": "good-password",
            }, headers=fetch_hdrs)
            self.assertEqual(status, 202)
            for _ in range(40):
                _, raw = fetch(opener, "/account/credentials/status")
                snap = json.loads(raw)
                if snap["state"] != "running":
                    break
                time.sleep(0.03)
            self.assertEqual((snap["state"], snap["tone"], snap["configured"], snap["ao3_logged_in"]), ("succeeded", "ok", True, True))
            self.assertIn("alice_ao3", snap["status_text"])
            self.assertTrue((self.out / "cookies.txt").exists())
            self.assertEqual(self.archive.decrypted_ao3_credentials(), ("encrypted", "alice_ao3", "good-password"))

            status, raw = fetch(opener, "/account/ao3-logout", {
                "proof": acct_proof,
            }, headers=fetch_hdrs)
            self.assertEqual(status, 200)
            logout_snap = json.loads(raw)
            self.assertEqual((logout_snap["state"], logout_snap["mode"], logout_snap["ao3_logged_in"]), ("succeeded", "public", False))
            self.assertFalse((self.out / "cookies.txt").exists())
            self.assertEqual(self.archive.decrypted_ao3_credentials(), ("public", "", ""))
        finally:
            srv.shutdown()
            thread.join(timeout=2)

        # Verify backend error classification in AO3Client / verify_login_and_save_cookies.
        with patch.object(backup.AO3Client, "_request", side_effect=[
            b'<form action="/users/login"><input name="authenticity_token" value="tok"></form>',
            b"<div>The password or user name you entered doesn't match our records</div>",
        ]):
            with self.assertRaises(ValueError) as ctx:
                backup.verify_login_and_save_cookies(self.out, "alice_ao3", "wrong-pw", retries=1)
            self.assertIn("用户名或密码不正确", str(ctx.exception))

        from urllib.error import HTTPError
        err_429 = HTTPError("https://archiveofourown.org/users/login", 429, "Too Many Requests", {}, None)
        try:
            with patch.object(backup.AO3Client, "_request", side_effect=err_429):
                with self.assertRaises(ValueError) as ctx:
                    backup.verify_login_and_save_cookies(self.out, "alice_ao3", "pw", retries=1)
                self.assertIn("HTTP 429 限流", str(ctx.exception))
        finally:
            err_429.close()


def reading_blurb(
    wid, title, stamp, *, author="织字人", fandom="原创作品", rel="A/B", char="角色甲",
    tag="悬疑", warning="No Archive Warnings Apply", rating="Teen And Up Audiences",
    category="M/M", language="中文", words=1200, chapters="2/2",
    summary="海港的来信。", visited_text="Last visited: 08 Dec 2026 (Latest version.) Visited 3 times",
    deleted=False,
):
    if deleted:
        return (
            '<li class="deleted reading work blurb group" role="article">'
            '<div class="user module group">'
            '<h4 class="viewed heading">(Deleted work, last visited 01 Dec 2026)</h4>'
            '</div></li>'
        )
    return (
        f'<li id="work_{wid}" class="reading work blurb group" role="article">'
        '<div class="header module">'
        f'<!-- updated_at={stamp} -->'
        f'<h4 class="heading"><a href="/works/{wid}">{title}</a> by <a rel="author" href="/users/a">{author}</a></h4>'
        f'<h5 class="fandoms heading"><a class="tag">{fandom}</a></h5>'
        '<ul class="required-tags">'
        f'<li><span class="rating-teen rating" title="{rating}"></span></li>'
        f'<li><span class="category-slash category" title="{category}"></span></li>'
        '</ul>'
        '<p class="datetime">08 Dec 2026</p></div>'
        '<ul class="tags commas">'
        f'<li class="warnings"><a class="tag">{warning}</a></li>'
        f'<li class="relationships"><a class="tag">{rel}</a></li>'
        f'<li class="characters"><a class="tag">{char}</a></li>'
        f'<li class="freeforms"><a class="tag">{tag}</a></li>'
        '</ul>'
        f'<blockquote class="userstuff summary"><p>{summary}</p></blockquote>'
        f'<dl class="stats"><dd class="language">{language}</dd>'
        f'<dd class="words">{words}</dd><dd class="chapters">{chapters}</dd></dl>'
        '<div class="user module group">'
        f'<h4 class="viewed heading">{visited_text}</h4>'
        '</div></li>'
    )


class HistoryClient:
    def __init__(self, *, bookmark_pages=None, history_pages=None, work_pages=None, logged_in=True, user="alice"):
        self.bookmark_pages = bookmark_pages or {1: ""}
        self.history_pages = history_pages or {1: ""}
        self.work_pages = work_pages or {}
        self.logged_in = logged_in
        self.user = user
        self.requests = []
        self.history_requests = []

    def has_credentials(self):
        return self.logged_in

    def login(self, force=False):
        return self.logged_in

    def get_text(self, path):
        self.requests.append(path)
        login_nav = f'<a href="/users/logout">Log Out</a><a href="/users/{self.user}/readings">My History</a>' if self.logged_in else ""
        if "/readings" in path:
            self.history_requests.append(path)
            m = __import__("re").search(r"page=(\d+)", path)
            p = int(m.group(1)) if m else 1
            return login_nav + self.history_pages.get(p, "")
        m = __import__("re").search(r"page=(\d+)", path)
        p = int(m.group(1)) if m else 1
        return login_nav + self.bookmark_pages.get(p, "")

    def get_bytes(self, path):
        self.requests.append(path)
        wid = int(path.split("/")[2].split("?")[0])
        raw = self.work_pages[wid]
        if self.logged_in and b"/users/logout" not in raw:
            raw = raw.replace(b"<body>", b'<body><a href="/users/logout">Log Out</a>', 1)
        return raw


class ReadingHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.archive = Archive(self.out)
        self.archive.initialize()
        self.cfg = replace(
            backup.Config("alice", self.out, user="alice", password="pw", auth_mode="encrypted"),
            formats=(),
            sync_history=True,
            history_mode="metadata",
        )

    def test_parse_history_page_variants(self):
        html = (
            '<ol class="reading work index group">'
            + reading_blurb(201, "第一篇", 1000, visited_text="Last visited: 08 Dec 2026 (Update available.) Visited once (Marked for Later.)")
            + reading_blurb(202, "第二篇", 900, visited_text="Last visited: 14 Oct 2026 (Latest version.) Visited 5 times")
            + reading_blurb(0, "", 0, deleted=True)
            + '</ol>'
            '<ol class="pagination"><li class="next"><a href="/users/alice/readings?page=2">Next →</a></li></ol>'
        )
        entries, total_li, has_next = backup.parse_history_page(html, current_page=1)
        self.assertEqual(total_li, 3)
        self.assertTrue(has_next)
        self.assertEqual(len(entries), 2)

        first, second = entries
        self.assertEqual((first["object_id"], first["title"], first["rating"], first["categories"]), (201, "第一篇", "Teen And Up Audiences", ["M/M"]))
        self.assertEqual((first["characters"], first["warnings"], first["language"]), (["角色甲"], ["No Archive Warnings Apply"], "中文"))
        self.assertEqual((first["history_last_visited_date"], first["history_visit_count"], first["history_marked_for_later"], first["history_status"]),
                         ("2026-12-08", 1, True, "update_available"))
        self.assertEqual((second["history_last_visited_date"], second["history_visit_count"], second["history_marked_for_later"], second["history_status"]),
                         ("2026-10-14", 5, False, "latest"))

    def test_sync_history_metadata_mode_and_bookmark_merge(self):
        bm_page = "<ol>" + bookmark(101, "书签重叠篇", 100, note="我自己的书签笔记") + "</ol>"
        hist_page = (
            '<ol class="reading work index group">'
            + reading_blurb(101, "书签重叠篇", 100, visited_text="Last visited: 09 Dec 2026 (Latest version.) Visited 4 times")
            + reading_blurb(202, "纯历史作品", 200, char="特殊角色", tag="哨向", summary="只在历史里看过",
                            visited_text="Last visited: 10 Dec 2026 (Update available.) Visited once (Marked for Later.)")
            + "</ol>"
        )
        client = HistoryClient(
            bookmark_pages={1: bm_page},
            history_pages={1: hist_page},
            work_pages={101: work_page()},
        )
        state = self.archive.scan_state(self.cfg.bookmark_user)
        stats, ok = backup.run_once(self.cfg, client, state, threading.Event(), archive=self.archive)
        self.assertTrue(ok)
        self.assertEqual(stats["downloaded"], 1)
        self.assertEqual(stats["history_indexed"], 1)
        # 202 should NOT trigger /works/202 download in metadata mode
        self.assertFalse(any(req.startswith("/works/202") for req in client.requests))

        reader, _ = self.archive.reader("", visit=True)
        # Bookmark note preserved, sources merged
        rec_101, _, _, _ = self.archive.detail("101", reader)
        self.assertEqual(rec_101["bookmark_notes"], "我自己的书签笔记")
        self.assertEqual(rec_101["sources"], ["bookmark", "history"])
        self.assertEqual((rec_101["history_last_visited_date"], rec_101["history_visit_count"]), ("2026-12-09", 4))

        # History-only 202 indexed cleanly without polluting since/unread/failed
        rec_202, versions_202, events_202, _ = self.archive.detail("202", reader)
        self.assertEqual(rec_202["sources"], ["history"])
        self.assertTrue(rec_202["metadata_only"])
        self.assertTrue(rec_202["history_marked_for_later"])
        self.assertEqual((len(versions_202), len(events_202)), (0, 0))

        # Overview search & counts
        all_html = overview_html(self.archive, reader, "", "", "event")
        self.assertIn("纯历史作品", all_html)
        self.assertIn("仅索引", all_html)
        for quiet_view in ("since", "unread", "failed"):
            html_q = overview_html(self.archive, reader, quiet_view, "", "event")
            self.assertNotIn("纯历史作品", html_q)

        # retry_works skips metadata_only works unless requested
        retry_stats, retry_ok = backup.retry_works(self.cfg, client, self.archive, self.archive.scan_state("alice"), threading.Event())
        self.assertTrue(retry_ok)
        self.assertEqual(retry_stats["seen"], 0)

    def test_sync_history_full_mode_and_quiet_events(self):
        cfg = replace(self.cfg, history_mode="full", history_only=True)
        hist_page = "<ol>" + reading_blurb(301, "全文历史篇", 300) + "</ol>"
        client = HistoryClient(
            history_pages={1: hist_page},
            work_pages={301: work_page(body="历史正文内容").replace("示例作品".encode(), "全文历史篇".encode())},
        )
        reader, _ = self.archive.reader("", visit=True)
        state = self.archive.scan_state(cfg.bookmark_user)
        stats, ok = backup.run_once(cfg, client, state, threading.Event(), archive=self.archive)
        self.assertTrue(ok)
        self.assertEqual(stats["downloaded"], 1)
        rec, versions, events, _ = self.archive.detail("301", reader)
        self.assertEqual(rec["sources"], ["history"])
        self.assertFalse(rec["metadata_only"])
        self.assertEqual(len(versions), 1)
        self.assertEqual(events[0]["kind"], "history")
        version, article, _ = self.archive.read_latest_article("301")
        self.assertIn("历史正文内容", article.to_markdown(version.metadata))
        # Quiet event does not inflate since/unread
        self.assertEqual(overview_html(self.archive, reader, "since", "", "event").count("全文历史篇"), 0)
        self.assertEqual(overview_html(self.archive, reader, "unread", "", "event").count("全文历史篇"), 0)
        self.assertNotIn("全文历史篇", overview_html(self.archive, reader, "all", "", "event", source="bookmark"))
        hist_only_html = overview_html(self.archive, reader, "all", "", "event", source="history_only")
        self.assertIn("全文历史篇", hist_only_html)
        self.assertIn("仅历史", hist_only_html)

    def test_sync_history_incremental_stop_and_backfill(self):
        p1 = "<ol>" + reading_blurb(401, "第一页", 100) + '</ol><ol class="pagination"><li class="next"><a href="/users/alice/readings?page=2">Next</a></li></ol>'
        p2 = "<ol>" + reading_blurb(402, "第二页", 100) + '</ol><ol class="pagination"><li class="next"><a href="/users/alice/readings?page=3">Next</a></li></ol>'
        p3 = "<ol>" + reading_blurb(403, "第三页", 100) + "</ol>"
        cfg = replace(self.cfg, history_only=True, history_stop_after_idle_pages=1)
        client = HistoryClient(history_pages={1: p1, 2: p2, 3: p3})

        # First run: backfill_complete is False -> scans all 3 pages even if idle limit is 1
        _, ok1 = backup.run_once(cfg, client, self.archive.scan_state("alice"), threading.Event(), archive=self.archive)
        self.assertTrue(ok1)
        self.assertEqual(len(client.history_requests), 3)
        self.assertTrue(self.archive.history_sync_state()["backfill_complete"])

        # Second run with identical history: stops after 1 idle page!
        client.history_requests.clear()
        _, ok2 = backup.run_once(cfg, client, self.archive.scan_state("alice"), threading.Event(), archive=self.archive)
        self.assertTrue(ok2)
        self.assertEqual(len(client.history_requests), 1)

    def test_history_on_demand_capture_and_web_filters(self):
        bm_page = "<ol>" + bookmark(101, "我的书签", 100) + "</ol>"
        hist_page = (
            "<ol>"
            + reading_blurb(202, "特殊历史篇", 200, char="哈利波特", tag="时间旅行",
                            visited_text="Last visited: 01 Dec 2026 (Latest version.) Visited 2 times (Marked for Later.)")
            + reading_blurb(203, "普通历史篇", 150, char="赫敏",
                            visited_text="Last visited: 10 Dec 2026 (Latest version.) Visited 1 time")
            + "</ol>"
        )
        client = HistoryClient(
            bookmark_pages={1: bm_page},
            history_pages={1: hist_page},
            work_pages={
                101: work_page().replace("示例作品".encode(), "我的书签".encode()),
                202: work_page(body="按需抓取的正文").replace("示例作品".encode(), "特殊历史篇".encode()),
            },
        )
        _, ok = backup.run_once(self.cfg, client, self.archive.scan_state("alice"), threading.Event(), archive=self.archive)
        self.assertTrue(ok)
        reader, _ = self.archive.reader("", visit=True)

        # Search by history character tag & filter by source/later & sort by visited
        search_html = overview_html(self.archive, reader, "all", "哈利波特", "event")
        self.assertIn("特殊历史篇", search_html)
        self.assertNotIn("普通历史篇", search_html)

        bm_only = overview_html(self.archive, reader, "all", "", "event", source="bookmark")
        self.assertIn("我的书签", bm_only)
        self.assertNotIn("特殊历史篇", bm_only)

        later_only = overview_html(self.archive, reader, "all", "", "visited", source="history", later=True)
        self.assertIn("特殊历史篇", later_only)
        self.assertNotIn("普通历史篇", later_only)

        # Schedule settings form & submitted_settings round-trip
        sched_form = schedule_html(self.archive, reader)
        self.assertIn('name="sync_history"', sched_form)
        self.assertIn('name="history_mode"', sched_form)
        parsed = submitted_settings({
            "bookmark_user": "alice", "delay": "1.5", "retries": "4", "max_errors": "5",
            "schedule_mode": "daily", "run_at": "04:00",
            "history_present": "1", "sync_history": "1", "history_mode": "full",
            "history_max_pages": "50", "history_stop_after_idle_pages": "2",
        })
        self.assertTrue(parsed.sync_history)
        self.assertEqual((parsed.history_mode, parsed.history_max_pages, parsed.history_stop_after_idle_pages), ("full", 50, 2))

        # On-demand capture request on metadata-only work 202
        _, page_202 = work_html(self.archive, reader, "202", {})
        self.assertIn("抓取正文到本地", page_202)
        self.assertTrue(self.archive.request_capture("202"))
        r_stats, r_ok = backup.retry_works(self.cfg, client, self.archive, self.archive.scan_state("alice"), threading.Event())
        self.assertTrue(r_ok)
        self.assertEqual(r_stats["downloaded"], 1)
        _, article, _ = self.archive.read_latest_article("202")
        self.assertIn("按需抓取的正文", article.to_markdown({}))

    def test_reconcile_misclassified_history_sources_on_full_bookmark_scan(self):
        self.archive.bind_user("alice")
        self.archive.save_capture("101", {
            "title": "在列表里的书签", "updated_at": 100, "downloaded_at": backup.now_iso(),
            "bookmark_date": "08 Dec 2026", "sources": ["bookmark", "history"],
        }, read_work_page(work_page().replace("示例作品".encode(), "在列表里的书签".encode())), {})
        self.archive.save_capture("102", {
            "title": "旧书签已失效", "updated_at": 100, "downloaded_at": backup.now_iso(),
            "bookmark_date": "01 Jan 2025", "sources": ["bookmark", "history"],
        }, read_work_page(work_page().replace("示例作品".encode(), "旧书签已失效".encode())), {})
        self.archive.save_capture("202", {
            "title": "被误标的仅历史作品", "updated_at": 200, "downloaded_at": backup.now_iso(),
            "history_last_visited_date": "2026-12-10", "sources": ["bookmark", "history"],
        }, read_work_page(work_page().replace("示例作品".encode(), "被误标的仅历史作品".encode())), {})

        bm_page = "<ol>" + bookmark(101, "在列表里的书签", 100) + "</ol>"
        hist_page = "<ol>" + reading_blurb(202, "被误标的仅历史作品", 200) + "</ol>"
        client = HistoryClient(
            bookmark_pages={1: bm_page},
            history_pages={1: hist_page},
            work_pages={
                101: work_page().replace("示例作品".encode(), "在列表里的书签".encode()),
                202: work_page().replace("示例作品".encode(), "被误标的仅历史作品".encode()),
            },
        )
        stats, ok = backup.run_once(
            replace(self.cfg, history_mode="full"), client, self.archive.scan_state("alice"),
            threading.Event(), archive=self.archive,
        )
        self.assertTrue(ok)
        reader, _ = self.archive.reader("", visit=True)
        self.assertEqual(self.archive.detail("101", reader)[0]["sources"], ["bookmark", "history"])
        self.assertEqual(self.archive.detail("102", reader)[0]["sources"], ["bookmark", "history"])
        self.assertEqual(self.archive.detail("202", reader)[0]["sources"], ["history"])

        all_html = overview_html(self.archive, reader, "all", "", "event")
        self.assertIn("书签 <span>2</span>", all_html)
        self.assertIn("仅历史 <span>1</span>", all_html)
        bm_only = overview_html(self.archive, reader, "all", "", "event", source="bookmark")
        self.assertIn("在列表里的书签", bm_only)
        self.assertIn("旧书签已失效", bm_only)
        self.assertNotIn("被误标的仅历史作品", bm_only)
        hist_only = overview_html(self.archive, reader, "all", "", "event", source="history_only")
        self.assertIn("被误标的仅历史作品", hist_only)
        self.assertNotIn("在列表里的书签", hist_only)

    def test_sync_history_skips_cleanly_in_public_mode(self):
        cfg = replace(self.cfg, user="", password="", auth_mode="public", sync_history=True)
        client = FixtureClient([bookmark(101, "公开书签", 100)], {101: work_page()})
        # FixtureClient doesn't serve full work_page in get_bytes unless PageClient; use PageClient
        p_client = PageClient(bookmark(101, "公开书签", 100), html_export(), work_page())
        stats, ok = backup.run_once(cfg, p_client, self.archive.scan_state("alice"), threading.Event(), archive=self.archive)
        self.assertTrue(ok)
        self.assertEqual(stats["downloaded"], 1)
        self.assertEqual(stats["history_indexed"], 0)


class SidebarFilterAndTranslationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.archive = Archive(self.root)
        self.archive.initialize()

    def tearDown(self):
        self.tmp.cleanup()

    def test_ao3_sidebar_filters_include_exclude_ranges_and_facets(self):
        from ao3_web import parse_ao3_filters

        reader, _ = self.archive.reader("", visit=True)
        w1 = read_work_page(work_page(tags=("Slow Burn", "Fluff"), single=True, count="1/1"))
        w1.fields["分级"] = ("Teen And Up Audiences",)
        w1.fields["原作"] = ("Star Trek",)
        w1.fields["关系标签"] = ("Kirk/Spock",)
        w2 = read_work_page(work_page(tags=("Angst", "Hurt/Comfort"), count="1/?"))
        w2.fields["分级"] = ("Mature",)
        w2.fields["原作"] = ("Sherlock (TV)",)
        w2.fields["关系标签"] = ("Sherlock/John",)
        self.archive.save_capture("201", {
            "title": "星际慢热", "author": "甲", "rating": "Teen And Up Audiences",
            "fandoms": ["Star Trek"], "relationships": ["Kirk/Spock"],
            "freeforms": ["Slow Burn", "Fluff"], "language": "English",
            "chapters": "10/10", "words": 25000, "updated_at": 1765000000,
            "downloaded_at": "2026-12-01T10:00:00",
        }, w1, {})
        self.archive.save_capture("202", {
            "title": "伦敦雨夜", "author": "乙", "rating": "Mature",
            "fandoms": ["Sherlock (TV)"], "relationships": ["Sherlock/John"],
            "freeforms": ["Angst", "Hurt/Comfort"], "language": "中文",
            "chapters": "3/?", "words": 8000, "updated_at": 1700000000,
            "downloaded_at": "2026-12-02T10:00:00",
        }, w2, {})
        # Mark w1 as having a saved translation
        ver1 = self.archive.read_latest_article("201")[0]
        self.archive.save_translation(ver1.document_digest, "简体中文", {"meta": {"title": "星际译名"}, "chapters": {}})
        reader, _ = self.archive.reader(reader["id"], visit=True)

        base_html = overview_html(self.archive, reader, "all", "", "event")
        self.assertIn('id="ao3-filter-sidebar"', base_html)
        self.assertIn("Star Trek", base_html)
        self.assertIn("Sherlock (TV)", base_html)
        self.assertIn("已译", base_html)

        # Include rating + fandom
        af_inc = parse_ao3_filters({"inc_rating": ["Mature"], "inc_fandom": ["Sherlock (TV)"]})
        html_inc = overview_html(self.archive, reader, "all", "", "event", ao3_filters=af_inc)
        self.assertIn("伦敦雨夜", html_inc)
        self.assertNotIn("星际慢热", html_inc)

        # Exclude tag via exc_tags
        af_exc = parse_ao3_filters({"exc_tags": ["Angst"]})
        html_exc = overview_html(self.archive, reader, "all", "", "event", ao3_filters=af_exc)
        self.assertIn("星际慢热", html_exc)
        self.assertNotIn("伦敦雨夜", html_exc)

        # Word count & completion & translated filter
        af_range = parse_ao3_filters({"complete": ["complete"], "words_from": ["20000"], "translated": ["1"]})
        html_range = overview_html(self.archive, reader, "all", "", "event", ao3_filters=af_range)
        self.assertIn("星际慢热", html_range)
        self.assertNotIn("伦敦雨夜", html_range)

        # Search matches translated title
        html_q = overview_html(self.archive, reader, "all", "星际译名", "event")
        self.assertIn("星际慢热", html_q)
        self.assertNotIn("伦敦雨夜", html_q)

    def test_multi_profile_ai_settings_encryption_and_public_redaction(self):
        from ao3_store import TranslationProviderProfile, TranslationSettings

        p1 = TranslationProviderProfile(
            id="p_deepseek", name="DeepSeek", protocol="openai_compatible",
            base_url="https://api.deepseek.com/v1", model="deepseek-chat",
            glossary_notes="Sherlock=夏洛克",
        )
        p2 = TranslationProviderProfile(
            id="p_gemini", name="Gemini", protocol="gemini",
            base_url="https://generativelanguage.googleapis.com", model="gemini-2.5-flash",
        )
        settings = TranslationSettings(
            enabled=True, mode="on_capture", target_lang="简体中文",
            max_work_words=50000, active_profile_id="p_deepseek", profiles=(p1, p2),
        )
        saved = self.archive.save_translation_settings(
            settings, raw_api_keys={"p_deepseek": "sk-secret-ds-123", "p_gemini": "gm-secret-456"},
        )
        self.assertEqual(self.archive.decrypted_translation_api_key(saved.profiles[0]), "sk-secret-ds-123")
        self.assertEqual(self.archive.decrypted_translation_api_key(saved.profiles[1]), "gm-secret-456")

        # Verify raw SQLite value does NOT contain plaintext API keys
        with self.archive.connect(readonly=True) as db:
            raw_json = db.execute("SELECT value FROM settings WHERE key='ai_translation_settings'").fetchone()[0]
        self.assertNotIn("sk-secret-ds-123", raw_json)
        self.assertNotIn("gm-secret-456", raw_json)

        # Public dict never leaks keys
        pub = saved.to_public_dict()
        self.assertTrue(pub["profiles"][0]["has_api_key"])
        self.assertNotIn("api_key_enc", pub["profiles"][0])

        # Re-saving without raw_api_keys preserves existing encrypted keys; clear_api_keys clears one
        resaved = self.archive.save_translation_settings(
            TranslationSettings.from_dict(pub), clear_api_keys={"p_gemini"},
        )
        self.assertEqual(self.archive.decrypted_translation_api_key(resaved.profiles[0]), "sk-secret-ds-123")
        self.assertEqual(self.archive.decrypted_translation_api_key(resaved.profiles[1]), "")

    def test_translate_protocols_context_and_truncation_split_retry(self):
        import ao3_translate
        from ao3_store import TranslationProviderProfile

        calls = []

        def fake_http(url, *, method="POST", headers=None, payload=None, timeout=120, stop_event=None):
            calls.append((url, headers, payload))
            if "anthropic" in url:
                return {"content": [{"type": "text", "text": "OK"}], "stop_reason": "end_turn"}
            if "generateContent" in url:
                return {"candidates": [{"content": {"parts": [{"text": "OK"}]}, "finishReason": "STOP"}]}
            return {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]}

        for proto, base, hdr_key in (
            ("openai_compatible", "https://api.openai.com/v1", "Authorization"),
            ("anthropic", "https://api.anthropic.com", "x-api-key"),
            ("gemini", "https://generativelanguage.googleapis.com", "x-goog-api-key"),
        ):
            prof = TranslationProviderProfile(id=proto, protocol=proto, base_url=base, model="m1", thinking_level="high")
            res = ao3_translate.test_provider_connection(prof, "k123", http_fn=fake_http)
            self.assertTrue(res["ok"])
            self.assertIn(hdr_key, calls[-1][1])
            sent_payload = calls[-1][2]
            if proto == "openai_compatible":
                self.assertEqual(sent_payload.get("reasoning_effort"), "high")
            elif proto == "gemini":
                self.assertEqual(sent_payload["generationConfig"].get("thinkingConfig"), {"thinkingLevel": "HIGH"})
            elif proto == "anthropic":
                self.assertEqual(sent_payload.get("thinking"), {"type": "enabled", "budget_tokens": 16384})
                self.assertNotIn("temperature", sent_payload)
                self.assertNotIn("top_p", sent_payload)

        # Test chunking, AO3 metadata + glossary injection, sliding context & truncation half-split recovery
        article = read_work_page(work_page(count="1/1", tags=("Sherlock/John",)))
        prompts_seen = []

        def fake_llm(profile, api_key, messages, *, max_tokens=None, stop_event=None):
            user_msg = messages[1]["content"]
            prompts_seen.append(user_msg)
            json_part = user_msg.split("【待译段落 JSON", 1)[1].split("\n", 1)[1]
            batch = json.loads(json_part)
            # Simulate truncation on batch size >= 2
            if len(batch) >= 2:
                partial = {next(iter(batch)): "截断一半"}
                return json.dumps({"translations": partial}, ensure_ascii=False), "length"
            out = {k: f"译:{v}" for k, v in batch.items()}
            return json.dumps({"translations": out}, ensure_ascii=False), "stop"

        prof = TranslationProviderProfile(
            id="p1", protocol="openai_compatible", base_url="https://api.example.com/v1",
            model="m1", chunk_chars=5000, context_paragraphs=2, glossary_notes="Sherlock=夏洛克",
        )
        translated_blocks, tail_ctx = ao3_translate.translate_blocks(
            ["Paragraph one.", "Paragraph two."],
            profile=prof, api_key="k", target_lang="简体中文",
            work_context={"title": "Test", "fandoms": ["Sherlock"], "relationships": ["Sherlock/John"], "characters": ["Sherlock"]},
            llm_fn=fake_llm,
        )
        self.assertEqual(translated_blocks, ["译:Paragraph one.", "译:Paragraph two."])
        self.assertEqual(len(tail_ctx), 2)
        self.assertTrue(any("Sherlock=夏洛克" in p for p in prompts_seen))
        self.assertTrue(any("前文衔接参考" in p and "译:Paragraph one." in p for p in prompts_seen))

        # Language skip & markdown export
        self.assertFalse(ao3_translate.should_skip_language(article, {"language": "English"}, "简体中文"))
        self.assertTrue(ao3_translate.should_skip_language(article, {"language": "中文"}, "简体中文"))
        md_bi = ao3_translate.translation_to_markdown(
            article, {"title": "Sample"},
            {"meta": {"title": "示例"}, "chapters": {"0": {"title": "第一章", "body": ["译文段"]}}},
            bilingual=True,
        )
        self.assertIn("> 译文段", md_bi)

    def test_scraper_on_capture_auto_translation_and_error_isolation(self):
        import ao3_translate
        from ao3_store import TranslationProviderProfile, TranslationSettings

        prof = TranslationProviderProfile(
            id="p1", name="TestLLM", protocol="openai_compatible",
            base_url="https://api.example.com/v1", model="m-fast",
        )
        self.archive.save_translation_settings(
            TranslationSettings(
                enabled=True, mode="on_capture", target_lang="简体中文",
                max_work_words=50000, active_profile_id="p1", profiles=(prof,),
            ),
            raw_api_keys={"p1": "sk-test"},
        )

        def ok_llm(profile, api_key, messages, *, max_tokens=None, stop_event=None):
            user_msg = messages[1]["content"]
            json_part = user_msg.split("【待译段落 JSON", 1)[1].split("\n", 1)[1]
            batch = json.loads(json_part)
            return json.dumps({"translations": {k: f"中文[{v}]" for k, v in batch.items()}}, ensure_ascii=False), "stop"

        cfg = backup.Config(
            bookmark_user="alice", out_dir=self.root, formats=("html",), delay=0, retries=1,
            stop_after_idle_pages=0,
        )
        client = PageClient(bookmark(101, "示例作品", 100), html_export(), work_page())
        with patch.object(ao3_translate, "call_llm", side_effect=ok_llm):
            stats, ok = backup.run_once(cfg, client, self.archive.scan_state("alice"), threading.Event(), archive=self.archive)
        self.assertTrue(ok)
        self.assertEqual(stats["new"], 1)
        ver, _, _ = self.archive.read_latest_article("101")
        tr = self.archive.get_translation(ver.document_digest, "简体中文")
        self.assertIsNotNone(tr)
        self.assertEqual(tr["status"], "complete")
        self.assertTrue(tr["body"]["chapters"]["0"]["body"])

        # API failure must NOT break work archiving
        client2 = PageClient(bookmark(102, "失败隔离", 100), html_export(), work_page().replace("示例作品".encode(), "失败隔离".encode()))
        client2.works[102] = client2.works[101]
        with patch.object(ao3_translate, "call_llm", side_effect=RuntimeError("LLM quota exceeded")):
            stats2, ok2 = backup.run_once(cfg, client2, self.archive.scan_state("alice"), threading.Event(), archive=self.archive)
        self.assertTrue(ok2)
        self.assertIsNotNone(self.archive.read_latest_article("102"))

    def test_web_ai_settings_reader_translation_save_delete_and_font_routes(self):
        import http.cookiejar
        import urllib.error
        import urllib.parse
        import urllib.request
        import ao3_translate
        from ao3_web import serve

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        self.archive.save_capture("101", {
            "title": "English Story", "author": "Alice", "language": "English",
            "chapters": "1/1", "words": 500, "downloaded_at": "2026-12-01T10:00:00",
        }, read_work_page(work_page(count="1/1")), {})
        setup_token = self.archive.ensure_setup_token()

        server_box = {}
        bound = threading.Event()
        thread = threading.Thread(
            target=serve,
            args=(self.archive, "127.0.0.1", 0),
            kwargs={"on_bind": lambda srv: (server_box.setdefault("srv", srv), bound.set())},
            daemon=True,
        )
        thread.start()
        self.assertTrue(bound.wait(3))
        srv = server_box["srv"]
        base = f"http://127.0.0.1:{srv.server_port}"
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect())

        def req_raw(path, data=None, headers=None):
            req = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET", headers=headers or {})
            try:
                with opener.open(req, timeout=5) as resp:
                    return resp.status, resp.headers, resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                try:
                    return exc.code, exc.headers, exc.read().decode("utf-8")
                finally:
                    exc.close()

        try:
            _, _, setup_html_body = req_raw("/setup")
            setup_proof = setup_html_body.split('name="proof" value="', 1)[1].split('"', 1)[0]
            req_raw("/setup", urllib.parse.urlencode({
                "proof": setup_proof, "setup_token": setup_token,
                "web_password": "password123", "web_password_confirm": "password123",
            }).encode())

            # Font routes & traversal guard
            st, hdr, _ = req_raw("/fonts/editorial/style.css")
            self.assertEqual(st, 200)
            self.assertIn("text/css", hdr.get("Content-Type", ""))
            st, _, _ = req_raw("/fonts/misans/style.css")
            self.assertEqual(st, 200)
            st, _, _ = req_raw("/fonts/misans/files/../../etc/passwd")
            self.assertEqual(st, 404)

            # Settings page (/settings alias)
            st, _, settings_html = req_raw("/settings")
            self.assertEqual(st, 200)
            self.assertIn('id="ai-settings-root"', settings_html)
            proof = settings_html.split('data-proof="', 1)[1].split('"', 1)[0]

            # Save AI translation settings (on_demand mode)
            ai_payload = {
                "proof": proof,
                "enabled": True,
                "mode": "on_demand",
                "target_lang": "简体中文",
                "active_profile_id": "p_custom",
                "profiles": [{
                    "id": "p_custom", "name": "MyLLM", "protocol": "openai_compatible",
                    "base_url": "https://api.example.com/v1", "model": "gpt-4o-mini",
                    "raw_api_key": "sk-web-secret",
                }],
            }
            st, _, res_body = req_raw(
                "/api/ai/settings",
                json.dumps(ai_payload).encode(),
                {"Content-Type": "application/json", "X-Requested-With": "fetch"},
            )
            self.assertEqual(st, 200)
            self.assertNotIn("sk-web-secret", res_body)
            self.assertTrue(json.loads(res_body)["ok"])

            # Reader page shows misans option and AI bar
            st, reader_hdr, reader_html = req_raw("/works/101/latest")
            self.assertEqual(st, 200)
            self.assertIn("connect-src 'self'", reader_hdr.get("Content-Security-Policy", ""))
            self.assertIn('<option value="misans">MiSans（小米兰亭）</option>', reader_html)
            self.assertIn('id="ai-translate-bar"', reader_html)
            ver_id = self.archive.read_latest_article("101")[0].id

            # Translate chapter in on_demand mode -> persisted == False
            def fake_llm(profile, api_key, messages, *, max_tokens=None, stop_event=None):
                user_msg = messages[1]["content"]
                json_part = user_msg.split("【待译段落 JSON", 1)[1].split("\n", 1)[1]
                batch = json.loads(json_part)
                return json.dumps({"translations": {k: f"译:{v}" for k, v in batch.items()}}, ensure_ascii=False), "stop"

            with patch.object(ao3_translate, "call_llm", side_effect=fake_llm):
                st, _, tr_body = req_raw(
                    "/api/translate/chapter",
                    json.dumps({
                        "proof": proof, "wid": "101", "vid": ver_id,
                        "chapter_index": 0, "include_front_matter": True,
                    }).encode(),
                    {"Content-Type": "application/json", "X-Requested-With": "fetch"},
                )
            self.assertEqual(st, 200)
            tr_json = json.loads(tr_body)
            self.assertFalse(tr_json["persisted"])
            self.assertTrue(tr_json["chapter"]["body"])

            # Explicit save button in on_demand mode
            st, _, save_body = req_raw(
                "/api/translate/save",
                json.dumps({
                    "proof": proof, "wid": "101", "vid": ver_id,
                    "target_lang": "简体中文",
                    "body": {"meta": tr_json["meta"], "chapters": {"0": tr_json["chapter"]}},
                }).encode(),
                {"Content-Type": "application/json", "X-Requested-With": "fetch"},
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(save_body)["ok"])

            # Export translated & bilingual markdown
            st, _, md_bi = req_raw(f"/works/101/versions/{ver_id}/md?bilingual=1")
            self.assertEqual(st, 200)
            self.assertIn("> 译:", md_bi)

            # Delete saved translation
            st, _, del_body = req_raw(
                "/api/translate/delete",
                json.dumps({"proof": proof, "wid": "101", "vid": ver_id, "target_lang": "简体中文"}).encode(),
                {"Content-Type": "application/json", "X-Requested-With": "fetch"},
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(del_body)["deleted"])
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=2)

    def test_full_text_body_and_translation_search_and_migration(self):
        from ao3_web import overview_html, parse_ao3_filters

        reader, _ = self.archive.reader("", visit=True)
        art1 = read_work_page(work_page(body="这是正文独有的星辰暗号，还有 UniqueBodyTokenABC 在里面。"))
        art1.fields["作者"] = ("AuthorOne",)
        art2 = read_work_page(work_page(body="第二篇只写普通内容。"))
        art2.fields["作者"] = ("AuthorTwo",)
        self.archive.save_capture("301", {
            "title": "标题甲", "author": "AuthorOne", "rating": "General Audiences",
            "fandoms": ["Star Trek"], "freeforms": ["Slow Burn", "Fluff"], "language": "English",
            "chapters": "1/1", "words": 1000, "downloaded_at": "2026-12-01T10:00:00",
        }, art1, {})
        self.archive.save_capture("302", {
            "title": "标题乙", "author": "AuthorTwo", "rating": "Mature",
            "fandoms": ["Star Trek"], "freeforms": ["Slow Burn"], "language": "中文",
            "chapters": "1/1", "words": 1200, "downloaded_at": "2026-12-02T10:00:00",
        }, art2, {})
        ver1 = self.archive.read_latest_article("301")[0]
        self.archive.save_translation(
            ver1.document_digest,
            "简体中文",
            {
                "meta": {"title": "译名甲"},
                "chapters": {"0": {"title": "第一章", "body": {"0": "这一段包含译文正文独享词 TransSecretWord。"}}},
            },
        )
        reader, _ = self.archive.reader(reader["id"], visit=True)

        # Body match (Chinese + English) under default scope="all"
        html_body_hit = overview_html(self.archive, reader, "all", "星辰暗号 UniqueBodyTokenABC", "event")
        self.assertIn("标题甲", html_body_hit)
        self.assertNotIn("标题乙", html_body_hit)
        self.assertIn("card-match-snippet", html_body_hit)
        self.assertIn("<mark>星辰暗号</mark>", html_body_hit)

        # Cross-field query (author in metadata + token in body)
        html_cross = overview_html(self.archive, reader, "all", "AuthorOne UniqueBodyTokenABC", "event")
        self.assertIn("标题甲", html_cross)

        # scope=meta skips body-only hits
        html_meta_only = overview_html(
            self.archive, reader, "all", "UniqueBodyTokenABC", "event",
            ao3_filters=parse_ao3_filters({"scope": ["meta"]}),
        )
        self.assertNotIn("标题甲", html_meta_only)

        # scope=body skips title-only hits, matches body-only hits
        html_body_only_title = overview_html(
            self.archive, reader, "all", "标题乙", "event",
            ao3_filters=parse_ao3_filters({"scope": ["body"]}),
        )
        self.assertIn("没有匹配的作品。", html_body_only_title)
        self.assertNotIn("/works/302/", html_body_only_title)

        # Translation chapter body search + removal after delete_translation
        html_tr_body = overview_html(self.archive, reader, "all", "TransSecretWord", "event")
        self.assertIn("标题甲", html_tr_body)
        self.assertIn("译文正文命中", html_tr_body)
        self.assertIn("<mark>TransSecretWord</mark>", html_tr_body)

        self.assertTrue(self.archive.delete_translation(ver1.document_digest, "简体中文"))
        html_after_del = overview_html(self.archive, reader, "all", "TransSecretWord", "event")
        self.assertNotIn("标题甲", html_after_del)

        # Upgrade migration & backfill from v5 (empty/missing search tables) -> v6
        with self.archive.write() as db:
            db.execute("DROP TABLE document_search_texts")
            db.execute("DROP TABLE translation_search_texts")
            db.execute("PRAGMA user_version=5")
        self.archive.initialize()
        with self.archive.connect(readonly=True) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
        html_reindexed = overview_html(self.archive, reader, "all", "UniqueBodyTokenABC", "event")
        self.assertIn("标题甲", html_reindexed)

    def test_ao3_include_and_semantics_and_tag_suggest_api(self):
        import http.cookiejar
        import urllib.error
        import urllib.parse
        import urllib.request
        from ao3_web import overview_html, parse_ao3_filters, serve

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        reader, _ = self.archive.reader("", visit=True)
        art_a = read_work_page(work_page(body="Body A", tags=("Slow Burn", "Fluff"), single=True, count="1/1"))
        art_a.fields["分级"] = ("Mature",)
        art_a.fields["原作"] = ("Sherlock (TV)",)
        art_b = read_work_page(work_page(body="Body B", tags=("Slow Burn",), single=True, count="1/1"))
        art_b.fields["分级"] = ("Explicit",)
        art_b.fields["原作"] = ("Sherlock (TV)",)
        self.archive.save_capture("401", {
            "title": "作品A", "author": "A", "rating": "Mature",
            "fandoms": ["Sherlock (TV)"], "freeforms": ["Slow Burn", "Fluff"],
            "bookmark_tags": ["MyShelfFav"], "language": "English",
            "chapters": "1/1", "words": 500, "downloaded_at": "2026-12-01T10:00:00",
        }, art_a, {})
        self.archive.save_capture("402", {
            "title": "作品B", "author": "B", "rating": "Explicit",
            "fandoms": ["Sherlock (TV)"], "freeforms": ["Slow Burn"],
            "bookmark_tags": [], "language": "中文",
            "chapters": "1/1", "words": 500, "downloaded_at": "2026-12-02T10:00:00",
        }, art_b, {})
        reader, _ = self.archive.reader(reader["id"], visit=True)

        # Include freeform uses AND semantics (must contain BOTH Slow Burn and Fluff)
        af_and = parse_ao3_filters({"inc_freeform": ["Slow Burn", "Fluff"]})
        html_and = overview_html(self.archive, reader, "all", "", "event", ao3_filters=af_and)
        self.assertIn("作品A", html_and)
        self.assertNotIn("作品B", html_and)

        # Include rating & language remain OR semantics
        af_or = parse_ao3_filters({"inc_rating": ["Mature", "Explicit"], "inc_language": ["English", "中文"]})
        html_or = overview_html(self.archive, reader, "all", "", "event", ao3_filters=af_or)
        self.assertIn("作品A", html_or)
        self.assertIn("作品B", html_or)

        # Token picker markup & split active chips
        af_chips = parse_ao3_filters({"inc_tags": ["Slow Burn, MyShelfFav"]})
        html_chips = overview_html(self.archive, reader, "all", "", "event", ao3_filters=af_chips)
        self.assertIn('data-tag-picker="inc_tags"', html_chips)
        self.assertIn('data-tag-picker="exc_tags"', html_chips)
        self.assertIn("包含标签 · <strong>Slow Burn</strong>", html_chips)
        self.assertIn("包含标签 · <strong>MyShelfFav</strong>", html_chips)

        # HTTP /api/tags/suggest endpoint
        setup_token = self.archive.ensure_setup_token()
        server_box = {}
        bound = threading.Event()
        thread = threading.Thread(
            target=serve,
            args=(self.archive, "127.0.0.1", 0),
            kwargs={"on_bind": lambda srv: (server_box.setdefault("srv", srv), bound.set())},
            daemon=True,
        )
        thread.start()
        self.assertTrue(bound.wait(3))
        srv = server_box["srv"]
        base = f"http://127.0.0.1:{srv.server_port}"
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect())

        def req_raw(path, data=None):
            req = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET")
            try:
                with opener.open(req, timeout=5) as resp:
                    return resp.status, resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                try:
                    return exc.code, exc.read().decode("utf-8")
                finally:
                    exc.close()

        try:
            _, setup_html_body = req_raw("/setup")
            setup_proof = setup_html_body.split('name="proof" value="', 1)[1].split('"', 1)[0]
            req_raw("/setup", urllib.parse.urlencode({
                "proof": setup_proof, "setup_token": setup_token,
                "web_password": "password123", "web_password_confirm": "password123",
            }).encode())

            st, body = req_raw("/api/tags/suggest?q=slow&limit=10")
            self.assertEqual(st, 200)
            items = json.loads(body)["items"]
            self.assertTrue(any(it["tag"] == "Slow Burn" and it["count"] == 2 for it in items))

            # Bookmark tag is included in suggestions & excluded when already selected
            st, body_bm = req_raw("/api/tags/suggest?q=shelf&limit=10")
            self.assertEqual(st, 200)
            bm_items = json.loads(body_bm)["items"]
            self.assertTrue(any(it["tag"] == "MyShelfFav" and it["group"] == "书签标签" for it in bm_items))

            st, body_exc = req_raw("/api/tags/suggest?q=shelf&exclude=MyShelfFav")
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body_exc)["items"], [])

            # Shell & tabbed settings & simplified 7-field AI layout checks
            st, home_html = req_raw("/")
            self.assertEqual(st, 200)
            self.assertIn('id="app-rail-toggle"', home_html)
            self.assertIn("退出登录", home_html)
            self.assertNotIn(">锁定<", home_html)
            self.assertNotIn('id="ao3-filter-open"', home_html)
            self.assertNotIn('id="ao3-filter-backdrop"', home_html)

            st, set_html = req_raw("/settings?tab=ai")
            self.assertEqual(st, 200)
            for tab_id in ("ai", "ao3", "appearance", "security"):
                self.assertIn(f'data-settings-tab="{tab_id}"', set_html)
                self.assertIn(f'data-settings-panel="{tab_id}"', set_html)
            for field_id in (
                "ai-prof-name", "ai-prof-protocol", "ai-prof-url",
                "ai-prof-apikey", "ai-prof-model", "ai-prof-thinking", "ai-prof-prompt",
                "ai-model-dropdown",
            ):
                self.assertIn(f'id="{field_id}"', set_html)
            for removed_id in ("ai-prof-temp", "ai-prof-headers", "ai-max-words", "ai-preset-select"):
                self.assertNotIn(f'id="{removed_id}"', set_html)
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
