"""실습실에서 카드 편집을 시험할 때 쓰는 저장소와 관리자 로그인."""
import base64
import hmac
from hashlib import sha256
import json
import re
import secrets
import time
from threading import Lock
from urllib.parse import urlsplit
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "newsroom-public" / "card-assets"
PASSWORD = ROOT / ".card-admin-password"
DATA = ROOT / "card-admin" / ".local"
PROJECT_LOCK = Lock()
TYPES = {".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".jpg": "image/jpeg"}


def respond(handler, status, body=b"", kind="application/json", headers=()):
    handler.send_response(status)
    handler.send_header("Content-Type", kind)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Length", str(len(body)))
    for name, value in headers:
        handler.send_header(name, value)
    handler.end_headers()
    handler.wfile.write(body)


def error(handler, status, message):
    respond(handler, status, json.dumps({"error": message}).encode())


def signature(secret, stamp):
    return hmac.digest(secret, stamp.encode(), "sha256").hex()


def write(path, data):
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=DATA, delete=False) as output:
        output.write(data)
    Path(output.name).replace(path)


def publication():
    path = DATA / "publication.json"
    return json.loads(path.read_bytes()) if path.is_file() else None


def read_public(handler):
    if handler.path == "/cardnews":
        respond(handler, 200, (ASSETS / "reader.html").read_bytes(), "text/html; charset=utf-8")
    elif handler.path == "/cardnews/data":
        respond(handler, 200, json.dumps(publication()).encode())
    else:
        match = re.fullmatch(r"/cardnews/images/([0-9a-f]{32})/([1-4])\.png", handler.path)
        active = publication()
        if not match or not active or active["id"] != match[1]:
            handler.send_error(404)
            return
        path = DATA / f"published-{match[1]}-{match[2]}.png"
        if not path.is_file():
            handler.send_error(404)
            return
        respond(handler, 200, path.read_bytes(), "image/png")


def publish(handler, file, value):
    pngs = value.get("cards")
    if not isinstance(pngs, list) or len(pngs) != 4:
        raise ValueError()
    images = []
    for png in pngs:
        prefix, _, payload = png.partition(",")
        image = base64.b64decode(payload, validate=True)
        if (prefix != "data:image/png;base64" or not image.startswith(b"\x89PNG\r\n\x1a\n")
                or image[16:24] != bytes.fromhex("0000043800000546")):
            raise ValueError()
        images.append(image)
    with PROJECT_LOCK:
        raw = file.read_bytes() if file.is_file() else b""
        if not raw or value.get("revision") != f'"{sha256(raw).hexdigest()}"':
            error(handler, 409, "저장한 카드가 바뀌었습니다. 다시 배포해 주세요.")
            return
        project = json.loads(raw)
        url = urlsplit(project.get("source", ""))
        source = url.geturl() if url.scheme in ("http", "https") and url.hostname and not url.username else ""
        key = secrets.token_hex(16)
        public = {
            "id": key,
            "title": project.get("title", ""),
            "source": source,
            "captions": ["\n".join(box["text"] for box in card["layers"] if box["kind"] == "text")
                         for card in project["cards"]],
        }
        for number, image in enumerate(images, 1):
            write(DATA / f"published-{key}-{number}.png", image)
        write(DATA / "publication.json", json.dumps(public, ensure_ascii=False).encode())
    respond(handler, 201, json.dumps(public).encode())

def handle(handler):
    path = handler.path
    if handler.command == "GET" and (path == "/cardnews" or path.startswith("/cardnews/")):
        read_public(handler)
        return
    if path.startswith("/card-assets/"):
        name = path.removeprefix("/card-assets/")
        suffix = Path(name).suffix
        if (handler.command == "GET" and re.fullmatch(r"[a-z.-]+", name)
                and suffix in TYPES and (ASSETS / name).is_file()):
            respond(handler, 200, (ASSETS / name).read_bytes(), TYPES[suffix])
        else:
            handler.send_error(404)
        return
    method = handler.command
    secret = PASSWORD.read_bytes().strip()
    match = re.search(r"(?:^|;\s*)card_session=(\d{10})\.([0-9a-f]{64})(?:;|$)",handler.headers.get("Cookie",""))
    authenticated = (match and int(match[1]) > time.time()
                     and secrets.compare_digest(match[2], signature(secret, match[1])))
    if method == "GET" and path == "/admin":
        name = "editor.html" if authenticated else "login.html"
        respond(handler, 200, (ASSETS / name).read_bytes(), "text/html; charset=utf-8")
        return
    if path != "/admin/login" and not authenticated:
        error(handler, 401, "관리자 로그인이 필요합니다.")
        return
    if method != "GET":
        if (handler.headers.get("Sec-Fetch-Site") != "same-origin"
                or handler.headers.get_content_type() != "application/json"):
            error(handler, 403, "관리자 화면에서 다시 시도해 주세요.")
            return
    file = DATA / "project.json"
    try:
        if method in ("POST", "PUT"):
            length = int(handler.headers.get("Content-Length", "0"))
            if not 0 < length <= 24_000_000:
                raise ValueError()
            value = json.loads(handler.rfile.read(length))
        if path == "/admin/login" and method == "POST":
            password = value.get("password", "")
            if not isinstance(password,str) or not secrets.compare_digest(password.encode(),secret):
                error(handler, 401, "비밀번호를 확인해 주세요.")
                return
            stamp = str(int(time.time()) + 28800)
            token = stamp + "." + signature(secret, stamp)
            respond(handler, 204, headers=(("Set-Cookie",f"card_session={token}; Path=/; Max-Age=28800; HttpOnly; SameSite=Strict"),))
        elif path == "/admin/logout" and method == "POST":
            respond(handler, 204, headers=(("Set-Cookie","card_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"),))
        elif path == "/admin/project" and method == "GET":
            raw = file.read_bytes() if file.is_file() else None
            headers = (("X-Card-Revision", f'"{sha256(raw).hexdigest()}"'),) if raw is not None else ()
            respond(handler, 200, raw or b"null", headers=headers)
        elif path == "/admin/project" and method == "PUT":
            if not isinstance(value,dict) or not isinstance(value.get("cards"),list) or len(value["cards"])!=4:
                raise ValueError()
            with PROJECT_LOCK:
                write(file,json.dumps(value,ensure_ascii=False).encode())
            respond(handler, 204)
        elif path == "/admin/project" and method == "DELETE":
            with PROJECT_LOCK:
                file.unlink(missing_ok=True)
            for exported in DATA.glob("card-*.png"):
                exported.unlink(missing_ok=True)
            respond(handler, 204)
        elif path == "/admin/publish" and method == "POST":
            publish(handler, file, value)
        elif path == "/admin/publish" and method == "DELETE":
            with PROJECT_LOCK:
                (DATA / "publication.json").unlink(missing_ok=True)
            respond(handler, 204)
        elif path == "/admin/export" and method == "POST":
            number=value.get("number")
            if type(number) is not int or number not in range(1,5) or not value["png"].startswith("data:image/png;base64,"):
                raise ValueError()
            png=base64.b64decode(value["png"].split(",",1)[1],validate=True)
            if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError()
            write(DATA / f"card-{number}-{sha256(png).hexdigest()}.png",png)
            respond(handler, 204)
        else:
            handler.send_error(404)
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        error(handler, 400, "요청 내용을 확인해 주세요.")
