"""실습실 뉴스룸과 정각 수집기."""
import json
import logging
import os
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sources import GROUPS, collect
from card_admin import handle as handle_card_admin
from article_worker import Worker, drafts
from article_media import editor as media_editor, save as save_media
from manual_articles import ArticleRequests, item_key
from planning import Planner, PLANS, KEY, article, direction

ROOT = Path(__file__).resolve().parent
KST = ZoneInfo("Asia/Seoul")


def now():
    return datetime.now(KST)


def next_check(moment):
    hour = moment.replace(minute=0, second=0, microsecond=0)
    if moment.hour < 9:
        return hour.replace(hour=9)
    if moment.hour >= 21:
        return (hour + timedelta(days=1)).replace(hour=9)
    return hour + timedelta(hours=1)


class Store:
    def __init__(self, folder):
        self.db = folder / "watch.sqlite3"
        self.log = folder / "new-items.jsonl"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS snapshots (
                    source TEXT PRIMARY KEY, checked TEXT, items TEXT,
                    attempted TEXT NOT NULL, error TEXT
                );
                CREATE TABLE IF NOT EXISTS seen (
                    source TEXT, url TEXT, PRIMARY KEY (source, url)
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, item TEXT NOT NULL
                );
            """)
        self.sync_log()

    def save(self, group, source, result, attempted):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO snapshots(source, attempted) VALUES (?, ?)",
                       (source, attempted))
            db.execute("UPDATE snapshots SET attempted=?, error=? WHERE source=?",
                       (attempted, result.get("error"), source))
            if "error" in result:
                return
            initialized = db.execute("SELECT checked FROM snapshots WHERE source=?", (source,)).fetchone()[0]
            items = []
            for raw in result["items"]:
                if urlsplit(raw["url"]).scheme not in ("https", "http"):
                    raise ValueError("지원하지 않는 원문 링크")
                title = " ".join((raw.get("title") or "").split())
                if not title:
                    body = " ".join((raw.get("text") or "").split())
                    title = body[:120] + ("…" if len(body) > 120 else "") if body else "제목과 본문 미제공"
                item = dict(group=group, source=source, title=title, published=raw["published"], url=raw["url"])
                items.append(item)
                inserted = db.execute("INSERT OR IGNORE INTO seen VALUES (?, ?)", (source, item["url"]))
                if initialized and inserted.rowcount:
                    db.execute("INSERT INTO events(item) VALUES (?)", (json.dumps(item, ensure_ascii=False),))
            db.execute("UPDATE snapshots SET checked=?, items=? WHERE source=?",
                       (result["checkedAt"], json.dumps(items, ensure_ascii=False), source))

    def sync_log(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            with self.log.open("a+b") as file:
                file.seek(0)
                for (record,) in db.execute("SELECT item FROM events ORDER BY id"):
                    line = (record + "\n").encode()
                    offset = file.tell()
                    if file.readline() != line:
                        file.seek(offset)
                        file.truncate()
                        file.write(line)
                file.truncate(file.tell())
                file.flush()
                os.fsync(file.fileno())

    def read(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.row_factory = sqlite3.Row
            sources = {row["source"]: dict(row) for row in db.execute("SELECT * FROM snapshots")}
            events = [json.loads(row[0]) for row in db.execute("SELECT item FROM events ORDER BY id DESC LIMIT 50")]
            return sources, events


def scan(store):
    attempted = now().isoformat(timespec="seconds")
    jobs = [(group, name, reader) for group, sources in GROUPS.items()
            for name, (_, reader) in sources.items()]
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        pending = [(group, name, pool.submit(collect, reader)) for group, name, reader in jobs]
        for group, name, future in pending:
            result = future.result()
            store.save(group, name, result, attempted)
            logging.info("%s | %s", name, result.get("error") or f"{len(result['items'])}건")
    store.sync_log()


class Schedule:
    def __init__(self, store):
        self.store = store
        self.next = next_check(now())
        self.running = False
        self.error = ""

    def check(self):
        self.running = True
        try:
            scan(self.store)
            self.error = ""
        except Exception:
            logging.exception("수집 실행 실패")
            self.error = "수집 실행 중 오류가 발생했습니다. 서버 로그를 확인해 주세요."
        finally:
            self.running = False

    def run(self):
        self.check()
        while True:
            remaining = (self.next - now()).total_seconds()
            if remaining > 0:
                threading.Event().wait(min(remaining, 30))
                continue
            scheduled = self.next
            moment = now()
            self.next = next_check(moment)
            if moment - scheduled < timedelta(minutes=1):
                self.check()


def display_time(value):
    if not value:
        return "기록 없음"
    date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return date.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S") if date.tzinfo else value


def inline_article(draft):
    if not draft:
        return ""
    paragraphs = "".join(f"<p>{escape(part)}</p>" for part in draft["body"].split("\n\n"))
    return (f'<section class="source-article"><h4>{escape(draft["title"])}</h4>'
            f'<small>{escape(draft["publisher"])} · {escape(draft["published"])}</small>{paragraphs}'
            f'<p><a href="{escape(draft["url"])}">원문 보기</a></p>'
            f'<h5>더 확인할 취재 질문</h5><ol><li>{escape(draft["question1"])}</li>'
            f'<li>{escape(draft["question2"])}</li></ol></section>')


def row(item, plan=None, draft=None):
    plan_link = f'<p><a href="/planning/{plan}">기획기사 읽기</a></p>' if plan else ""
    key = item_key(item["url"])
    return (
        f'<li data-source-item="{key}"><a href="{escape(item["url"])}">{escape(item["title"])}</a>'
        f'<small>{escape(item["source"])} · {escape(display_time(item["published"]))}</small>{plan_link}<button type="button" class="write-article">기사 작성</button>'
        f'<div class="inline-article" aria-live="polite">{inline_article(draft)}</div></li>'
    )


def draft_list(planner):
    jobs = {job["id"]: job for job in planner.jobs()}
    rows = []
    for item in drafts():
        key = item["id"]
        job = jobs.get(key)
        status = job["status"] if job else ""
        if status == "완료":
            action = f'<a href="/planning/{key}">기획기사 읽기</a>'
        elif status in ("취재 중", "취재 대기"):
            action = f'<span role="status">{status}</span>'
        else:
            disabled = "" if direction() else " disabled"
            action = (f'<form method="post" action="/planning/{key}">'
                      f'<button{disabled}>이 기사 심층기획</button></form>')
        rows.append(f'<li><a href="/drafts/{key}">{escape(item["title"])}</a> {action}'
                    f'<small>{escape(item["publisher"])} · {escape(item["published"])}</small></li>')
    return f'<ul>{"".join(rows) or "<li>저장된 초안이 없습니다.</li>"}</ul>'


def planning_list(planner):
    rows = []
    for job in planner.jobs():
        key = job["id"]
        result = article(key) if job["status"] == "완료" else None
        label = (f'<a href="/planning/{key}">{escape(result["title"])}</a>' if result
                 else f'<a href="/drafts/{key}">{escape(job["title"])}</a>')
        error = f' · {escape(job["error"])}' if job["error"] else ""
        rows.append(f'<li>{label}<small>{escape(job["status"])}{error}</small></li>')
    return f'<ul>{"".join(rows) or "<li>기획기사 기록이 없습니다.</li>"}</ul>'


def planning_page(key, item):
    blocks = []
    sources = {source["url"]: source["title"] for source in item["sources"]}
    for section in item["sections"]:
        paragraphs = "".join(f'<p>{escape(part)}</p>' for part in section["body"].split("\n\n"))
        links = " · ".join(f'<a href="{escape(link)}">{escape(sources[link])}</a>' for link in section["links"])
        blocks.append(f'<section><h2>{escape(section["heading"])}</h2>{paragraphs}<p>{links}</p></section>')
    source_list = "".join(f'<li><a href="{escape(url)}">{escape(title)}</a></li>' for url, title in sources.items())
    questions = "".join(f'<li>{escape(question)}</li>' for question in item["questions"])
    chart = item["chart"]
    figure = ""
    if chart["data"]:
        values = "".join(f'<li>{escape(point["label"])} · {point["value"]:g} {escape(chart["unit"])} · '
                         f'<a href="{escape(point["source"])}">출처</a></li>' for point in chart["data"])
        figure = (f'<figure><img src="/planning/{key}/chart.png" alt="아래 목록 순서로 값을 비교한 막대 그래프">'
                  f'<figcaption>{escape(chart["caption"])} · {escape(chart["period"])}'
                  f'<ol>{values}</ol></figcaption></figure>')
    note = escape(item["visual_note"]) if item["visual_note"] else ""
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(item['title'])}</title>
<link rel="stylesheet" href="/style.css"></head><body><main>
<p><a href="/newsroom#planning-articles">기획기사 목록</a> · <a href="/drafts/{key}">기사 초안</a></p>
<article class="draft-body"><h1>{escape(item['title'])}</h1>
<p class="lead">{escape(item['lead'])}</p>{''.join(blocks)}{figure}
<h2>취재 자료</h2><ul>{source_list}</ul><h2>더 확인할 질문</h2><ol>{questions}</ol>
<p>{note}</p></article></main></body></html>"""


def draft_page(key):
    item = next((entry for entry in drafts() if entry["id"] == key), None)
    if item is None:
        return None
    paragraphs = "".join(f'<p>{escape(part)}</p>' for part in item["body"].split("\n\n"))
    plan_link = f'<p><a href="/planning/{key}">기획기사 읽기</a></p>' if article(key) else ""
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(item['title'])}</title><link rel="stylesheet" href="/style.css"></head>
<body><main><p><a href="/newsroom#article-drafts">기사 초안 목록</a></p>
<article class="draft-body"><h1>{escape(item['title'])}</h1>{plan_link}
<p>{'연습 초안 · ' if item.get('practice') else ''}{escape(item['publisher'])} · {escape(item['published'])}</p>{paragraphs}
<p><a href="{escape(item['url'])}">원문 보기</a></p>
<h2>더 확인할 취재 질문</h2><ol><li>{escape(item['question1'])}</li><li>{escape(item['question2'])}</li></ol>
</article></main></body></html>"""


def dashboard(schedule, worker, planner):
    snapshots, events = schedule.store.read()
    groups = []
    event_groups = []
    planned = {}
    saved_drafts = {draft["url"]: draft for draft in drafts()}
    for job in planner.jobs():
        if job["status"] == "완료":
            result = article(job["id"])
            if result:
                planned.update((draft["url"], job["id"]) for draft in drafts() if draft["id"] == job["id"])
    for group, sources in GROUPS.items():
        source_rows = []
        for source, (url, _) in sources.items():
            saved = snapshots.get(source, {})
            items = json.loads(saved.get("items") or "[]")
            error = saved.get("error")
            status = f"확인 실패 · {error}" if error else ("확인 완료" if saved else "확인 대기")
            latest = "".join(row(item, planned.get(item["url"]), saved_drafts.get(item["url"])) for item in items)
            source_rows.append(
                f'<li><details><summary>{escape(source)} <small>{len(items)}건</small></summary>'
                f'<p><a href="{escape(url)}">출처 열기</a></p>'
                f'<p class="{"error" if error else "status"}">{escape(status)}</p>'
                f'<small>최근 시도 {escape(display_time(saved.get("attempted")))}</small>'
                f'<small>{"중앙 서버 확인" if source == "일론 머스크 X" else "마지막 성공"} '
                f'{escape(display_time(saved.get("checked")))}</small>'
                + (f'<ul class="collected-items">{latest}</ul>' if items else "")
                + '</details></li>'
            )
        new_rows = "".join(
            row(item, planned.get(item["url"]), saved_drafts.get(item["url"]))
            for item in events if item["group"] == group)
        groups.append(f'<section><h3>{group}</h3><ul class="source-list">{"".join(source_rows)}</ul></section>')
        event_groups.append(f'<section><h3>{group}</h3>'
                            f'<ul>{new_rows or "<li>기록된 새 글이 없습니다.</li>"}</ul></section>')
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>뉴스룸</title><link rel="stylesheet" href="/style.css"></head>
<body><main><header><h1>뉴스룸</h1>
<p>다음 확인 <strong>{display_time(schedule.next.isoformat())}</strong> 한국 시간</p>
<p>매일 09:00–21:00 매시간 정각 · {'확인 중' if schedule.running else '대기 중'}</p>
<p class="error">{escape(schedule.error)}</p><p class="public-home"><a href="/">동네일보 홈페이지 ↗</a> · <a href="/media-editor">기사 사진·영상 편집</a> · <a href="/motion/">카드뉴스 영상</a> · <a href="/admin">관리자 카드 편집</a></p></header>
<nav class="newsroom-tabs" aria-label="뉴스룸">
<div class="source-popover-wrap">
<button type="button" id="source-results-button" aria-expanded="false" aria-controls="source-results">취재 결과 <span aria-hidden="true">▾</span></button>
<section id="source-results" aria-labelledby="source-results-button" hidden>{''.join(groups)}</section>
</div>
<div class="newsroom-tablist" role="tablist" aria-label="뉴스룸 기록">
<button type="button" role="tab" id="tab-drafts" aria-selected="true" aria-controls="article-drafts">기사 초안</button>
<button type="button" role="tab" id="tab-events" aria-selected="false" aria-controls="new-items" tabindex="-1">새 글 기록</button>
<button type="button" role="tab" id="tab-planning" aria-selected="false" aria-controls="planning-articles" tabindex="-1">심층기획 취재 기록</button>
</div></nav>
<section id="article-drafts" role="tabpanel" aria-labelledby="tab-drafts"><h2>기사 초안</h2>
<p id="worker-status">{escape(worker.status)}</p><p id="planning-feedback" role="status"></p><div id="draft-list">{draft_list(planner)}</div></section>
<section id="planning-articles" role="tabpanel" aria-labelledby="tab-planning" hidden><h2>기획기사</h2>
<p>{escape(direction()) or "기획 방향 입력 대기"}</p>
<h3>기획 취재 기록</h3><div id="planning-list">{planning_list(planner)}</div></section>
<section id="new-items" role="tabpanel" aria-labelledby="tab-events" hidden><h2>새 글 기록</h2>
<p><a href="/new-items.jsonl" download="new-items.jsonl">새 글 기록 내려받기</a></p>{''.join(event_groups)}</section>
<script src="/drafts.js" defer></script></main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def serve_motion_video(self):
        path = ROOT / "motion" / "seoul-winter.mp4"
        if not path.is_file():
            self.send_error(404)
            return
        with path.open("rb") as video:
            total = os.fstat(video.fileno()).st_size
            start, end, status = 0, total - 1, 200
            requested = self.headers.get("Range")
            if requested:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested)
                if not match or not any(match.groups()):
                    self.send_error(416)
                    return
                first, last = match.groups()
                if first:
                    start = int(first)
                    end = min(int(last), end) if last else end
                else:
                    start = max(0, total - int(last))
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.end_headers()
                    return
                status = 206
            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.end_headers()
            video.seek(start)
            while length:
                chunk = video.read(min(length, 256 * 1024))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    break
                length -= len(chunk)

    def do_GET(self):
        if self.path in ("/admin", "/cardnews") or self.path.startswith(("/admin/", "/card-assets/", "/cardnews/")):
            handle_card_admin(self)
            return
        if self.path == "/motion/seoul-winter.mp4":
            self.serve_motion_video()
            return
        motion_assets = {
            "/motion/": ("index.html", "text/html; charset=utf-8"),
            "/motion/poster.jpg": ("poster.jpg", "image/jpeg"),
            "/motion/cards.html": ("cards.html", "text/html; charset=utf-8"),
            "/motion/cards.css": ("cards.css", "text/css; charset=utf-8"),
            "/motion/cards.js": ("cards.js", "text/javascript; charset=utf-8"),
            "/motion/story.js": ("story.js", "text/javascript; charset=utf-8"),
            "/motion/edits.json": ("edits.json", "application/json; charset=utf-8"),
        }
        if self.path in motion_assets:
            name, media_type = motion_assets[self.path]
            path = ROOT / "motion" / name
            if name == "edits.json" and not path.is_file():
                content = b"null"
            elif path.is_file():
                content = path.read_bytes()
            else:
                self.send_error(404)
                return
        elif re.fullmatch(r"/motion/backgrounds/(cover|festival|sauna|skate)\.png", self.path):
            content = (ROOT / self.path.removeprefix("/")).read_bytes()
            media_type = "image/png"
        elif self.path == "/newsroom":
            content = dashboard(self.server.schedule, self.server.worker, self.server.planner).encode()
            media_type = "text/html; charset=utf-8"
        elif self.path == "/" or self.path.startswith("/home/"):
            relative = self.path.removeprefix("/home/").lstrip("/") or "index.html"
            media_types = {".html": "text/html; charset=utf-8",
                           ".css": "text/css; charset=utf-8", ".png": "image/png",
                           ".jpg": "image/jpeg", ".webp": "image/webp"}
            website = ROOT.parent / "public-news"
            path = (website / relative).resolve()
            if relative == "install.js":
                media_types[".js"] = "text/javascript; charset=utf-8"
            if relative == "manifest.json":
                media_types[".json"] = "application/manifest+json; charset=utf-8"
            if not path.is_relative_to(website) or path.suffix not in media_types or not path.is_file():
                self.send_error(404)
                return
            if relative == "index.html":
                tabs = ('<a href="/newsroom#source-results">취재 결과</a>'
                        '<a href="/newsroom#planning-articles">기획기사</a>'
                        '<a href="/motion/">카드뉴스 영상</a>')
                page = path.read_text(encoding="utf-8")
                page = page.replace("<head>", '<head><base href="/home/">', 1)
                for section in ("politics", "economy", "society"):
                    page = page.replace(f'href="#{section}"', f'href="/#{section}"', 1)
                page = page.replace('<a href="index.html">동네일보</a>', '<a href="/">동네일보</a>', 1)
                static_tabs = '<a href="sources.html">취재 자료</a><a href="features.html">기획기사</a>'
                if static_tabs in page:
                    page = page.replace(static_tabs, tabs, 1)
                else:
                    page = page.replace("</nav>", tabs + "</nav>", 1)
                content = page.encode()
            else:
                content = path.read_bytes()
            media_type = media_types[path.suffix]
        elif self.path == "/new-items.jsonl":
            content = self.server.schedule.store.log.read_bytes()
            media_type = "application/x-ndjson; charset=utf-8"
        elif self.path == "/media-editor":
            content = media_editor().encode()
            media_type = "text/html; charset=utf-8"
        elif self.path == "/article-media.js":
            content = (ROOT / "article-media.js").read_bytes()
            media_type = "text/javascript; charset=utf-8"
        elif self.path == "/drafts/list":
            content = json.dumps({"html": draft_list(self.server.planner), "planning": planning_list(self.server.planner), "status": self.server.worker.status}).encode()
            media_type = "application/json; charset=utf-8"
        elif self.path.startswith("/write-article/"):
            key = self.path.removeprefix("/write-article/")
            if not KEY.fullmatch(key):
                self.send_error(404)
                return
            result = self.server.article_requests.status(key)
            if "draft" in result:
                result["html"] = inline_article(result.pop("draft"))
            content = json.dumps(result).encode()
            media_type = "application/json; charset=utf-8"
        elif self.path.startswith("/planning/"):
            route = self.path.removeprefix("/planning/")
            key, _, asset = route.partition("/")
            result = article(key)
            if result is None:
                self.send_error(404)
                return
            if not asset:
                content = planning_page(key, result).encode()
                media_type = "text/html; charset=utf-8"
            elif asset == "chart.png" and result["chart"]["data"]:
                content = (PLANS / key / asset).read_bytes()
                media_type = "image/png"
            else:
                self.send_error(404)
                return
        elif self.path.startswith("/drafts/"):
            page = draft_page(self.path.removeprefix("/drafts/"))
            if page is None:
                self.send_error(404)
                return
            content = page.encode()
            media_type = "text/html; charset=utf-8"
        elif self.path == "/drafts.js":
            content = (ROOT / "drafts.js").read_bytes()
            media_type = "text/javascript; charset=utf-8"
        elif self.path == "/style.css":
            content = (ROOT / "style.css").read_bytes()
            media_type = "text/css; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        if self.path == "/new-items.jsonl":
            self.send_header("Content-Disposition", 'attachment; filename="new-items.jsonl"')
        self.end_headers()
        self.wfile.write(content)

    def do_PUT(self):
        if self.path == "/admin/project":
            handle_card_admin(self)
        else:
            self.send_error(404)

    def do_DELETE(self):
        if self.path in ("/admin/project", "/admin/publish"):
            handle_card_admin(self)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path.startswith("/admin/"):
            handle_card_admin(self)
            return
        if self.path == "/motion/edits.json":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if self.headers.get_content_type() != "application/json" or not 0 < length <= 100000:
                    raise ValueError()
                cards = json.loads(self.rfile.read(length))
                if not isinstance(cards, list) or len(cards) != 4:
                    raise ValueError()
                for boxes, expected in zip(cards, (4, 5, 5, 6)):
                    if not isinstance(boxes, list) or len(boxes) != expected:
                        raise ValueError()
                    for box in boxes:
                        if (not isinstance(box, dict) or not isinstance(box.get("text"), str)
                                or len(box["text"]) > 2000
                                or not isinstance(box.get("color"), str)
                                or not re.fullmatch(r"#[0-9a-fA-F]{6}", box["color"])
                                or box.get("weight") not in ("400", "700", "900")
                                or box.get("align") not in ("left", "center", "right")
                                or any(type(box.get(key)) is not int or not low <= box[key] <= high
                                       for key, low, high in (("x", 0, 1080), ("y", 0, 1920),
                                                              ("width", 150, 1080), ("size", 14, 160)))):
                            raise ValueError()
                folder = ROOT / "motion"
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as temporary:
                    json.dump(cards, temporary, ensure_ascii=False, indent=2)
                Path(temporary.name).replace(folder / "edits.json")
            except (ValueError, OSError):
                self.send_error(400)
                return
            self.send_response(204)
            self.end_headers()
            return
        if self.path == "/media-editor":
            if self.headers.get_content_type() != "application/json":
                self.send_error(415)
                return
            try:
                length = int(self.headers["Content-Length"])
                if not 0 < length <= 7 * 1024 * 1024:
                    raise ValueError("사진은 5MB까지 올릴 수 있습니다.")
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict) or any(not isinstance(value, str) for value in data.values()):
                    raise ValueError("올바른 기사 정보를 보내 주세요.")
                result = {"url": save_media(data)}
                status = 200
            except (OSError, ValueError, TypeError) as exc:
                result = {"error": str(exc)}
                status = 400
            content = json.dumps(result).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return
        if self.path.startswith("/write-article/"):
            key = self.path.removeprefix("/write-article/")
            if not KEY.fullmatch(key) or not self.server.article_requests.request(key):
                self.send_error(404)
                return
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        key = self.path.removeprefix("/planning/")
        if not self.path.startswith("/planning/") or not KEY.fullmatch(key):
            self.send_error(404)
            return
        error = self.server.planner.request(key)
        if error:
            self.send_response(409)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(error.encode())
            return
        if self.headers.get("Accept") == "application/json":
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(303)
        self.send_header("Location", "/newsroom#planning-articles")
        self.end_headers()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    with ThreadingHTTPServer(("0.0.0.0", 8080), Handler) as server:
        server.schedule = Schedule(Store(ROOT))
        threading.Thread(target=server.schedule.run, daemon=True).start()
        server.article_requests = ArticleRequests(server.schedule.store)
        server.worker = Worker()
        threading.Thread(target=server.worker.run, daemon=True).start()
        server.planner = Planner()
        threading.Thread(target=server.planner.run, daemon=True).start()
        logging.info("뉴스룸 및 기사 작성·기획 워커 시작")
        server.serve_forever()
