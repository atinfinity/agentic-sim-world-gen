"""Local HTTP server for preview pages (the page polls api/version and patches itself when the version changes).

One server per root directory, in a daemon thread: the MCP server process lives as long as the
Claude Code session, so the page keeps updating while Claude works. The root is the scene's parent
(usually AGENTIC_SIM_WORLD_GEN_OUT), so every scene there gets its own URL on the same port.
Bound to 127.0.0.1 by default; over ssh forward the port (ssh -L 8765:127.0.0.1:8765 host).
AGENTIC_SIM_WORLD_GEN_PREVIEW = "host:port" (default 127.0.0.1:8765; a busy port falls back to the one the folder had last
time, AGENTIC_SIM_WORLD_GEN_CACHE/preview_ports.json, then the next free one, so an ssh tunnel survives a new session).
AGENTIC_SIM_WORLD_GEN_BROWSER = command that opens the page instead of xdg-open / open, e.g.
"chromium --app={url} --window-size=1200,1400" ({url} is replaced; without it the URL is appended).

Edits from the page: POST <scene>/api/edit with JSON {op: move | try | select, id, ...} calls the same
service functions as the MCP tools (move_object / select_asset), so the page reloads itself as usual and
the history marks the step as the user's (by "preview"). Writes need the server's token, which is put
into preview.html only when it is served from here, plus a loopback client and a loopback Host / Origin
(another web page cannot read the token, and DNS rebinding gets a foreign Host).
Every GET checks Host too: loopback names, the host AGENTIC_SIM_WORLD_GEN_PREVIEW binds to, and, when it binds
to 0.0.0.0 / "" / ::, any IP-literal Host. Domain names (DNS rebinding, mDNS names, proxies / forwards that send a domain Host) get 403;
ssh -L and desktop VS Code forwards send localhost:port and pass. HEAD is checked the same way.
"""

from __future__ import annotations

import html
import ipaddress
import json
import math
import os
import secrets
import shlex
import subprocess
import sys
import threading
import time
import traceback
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from agentic_sim_world_gen.preview.page import PAGE, STATE, editable_svg

GALLERY_PAGE = "gallery.html"  # agentic_sim_world_gen.gallery.PAGE

_servers: dict[Path, ThreadingHTTPServer] = {}
_polled: dict[Path, float] = {}  # scene dir -> last time an open page asked for api/version
_lock = threading.Lock()
_edit_lock = threading.Lock()  # one edit at a time (each loads, changes and saves the whole scene)
LAUNCHER: str | None = None  # who started this process: "cli" / "mcp" / None; the page words itself by it


def set_launcher(who: str | None) -> None:
    """Last call wins; the page tells apart \"mcp\" from everything else."""
    global LAUNCHER
    LAUNCHER = who


TOKEN = secrets.token_urlsafe(24)  # per process; only pages served by this process carry it
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
MAX_BODY = 64 * 1024


def _host_of(value: str) -> str:
    """'127.0.0.1:8765' / '[::1]:8765' / 'http://localhost:8765' -> the host name."""
    host = urlparse(value if "//" in value else "//" + value).hostname or ""
    return host.lower()


class _Handler(SimpleHTTPRequestHandler):
    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _host_ok(self) -> bool:
        """GET answers only for a Host that names this machine (DNS rebinding gets a foreign name)."""
        value = self.headers.get("Host")
        if not value:  # HTTP/1.0 without Host: only a loopback client
            return self.client_address[0] in LOOPBACK
        host = _host_of(value)
        if host in LOOPBACK:
            return True
        bound = _address()[0].strip("[]").lower()
        try:
            got = ipaddress.ip_address(host)
        except ValueError:
            got = None
        try:
            want = ipaddress.ip_address(bound)  # '::1' and '0:0:0:0:0:0:0:1' are the same address
        except ValueError:
            want = None
        if bound and not (want is not None and want.is_unspecified):  # any spelling of 0.0.0.0 or ::
            return host == bound if want is None else got == want
        return got is not None

    def do_HEAD(self) -> None:
        if not self._host_ok():
            return self.send_error(403)
        super().do_HEAD()

    def do_GET(self) -> None:
        if not self._host_ok():
            return self.send_error(403)
        path = unquote(urlparse(self.path).path)
        if path.endswith("/api/version"):  # what the page polls (a few bytes instead of preview.json)
            return self._version(path[: -len("/api/version")])
        if (path.endswith("/" + PAGE) or path == "/" + GALLERY_PAGE) and self._local():
            f = self._file(path)
            if f is not None and f.is_file():
                meta = f"<meta name='wg-token' content='{TOKEN}'>"
                if LAUNCHER:
                    meta += f"<meta name='wg-launcher' content='{LAUNCHER}'>"
                html = f.read_text(encoding="utf-8").replace("<head>", "<head>" + meta, 1)
                if path.endswith("/" + PAGE):
                    html = editable_svg(html)  # Tab stops only where the page can edit
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        super().do_GET()

    def _version(self, scene_path: str) -> None:
        d = self._file(scene_path + "/" + STATE)
        try:
            st = json.loads(d.read_text(encoding="utf-8")) if d is not None else None
        except (OSError, ValueError):
            st = None
        if not isinstance(st, dict):
            return self.send_error(404)
        _polled[d.parent] = time.time()
        out = {"v": st.get("v"), "usd_error": st.get("usd_error")}
        return self._json(200, out)

    def do_POST(self) -> None:
        path = unquote(urlparse(self.path).path)
        if path == "/api/gallery/pick":
            return self._gallery_pick()
        if not path.endswith("/api/edit"):
            return self._json(404, {"error": "not found"})
        if not self._local():
            return self._json(403, {"error": "loopback only"})
        if not secrets.compare_digest(self.headers.get("X-Agentic-Sim-World-Gen-Token", ""), TOKEN):
            return self._json(403, {"error": "ページを読み込み直してください"})
        n = self._body_len()
        if n is None:
            return
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
            scene = self._file(path[: -len("/api/edit")] + "/scene.resolved.json")
            if scene is None or not scene.is_file():
                return self._json(404, {"error": "no scene here"})
            return self._json(200, edit(scene.parent, req))
        except (KeyError, ValueError, IndexError, TypeError) as e:
            return self._json(400, {"error": _ja(e)})
        except Exception:  # the page shows it; the server must keep running
            traceback.print_exc(file=sys.stderr)
            return self._json(500, {"error": "サーバーでエラーが起きました(端末のログを見てください)"})

    def _gallery_pick(self) -> None:
        """The entry the user clicked on gallery.html, kept for start_from_example."""
        from agentic_sim_world_gen import gallery

        if not self._local():
            return self._json(403, {"error": "loopback only"})
        if not secrets.compare_digest(self.headers.get("X-Agentic-Sim-World-Gen-Token", ""), TOKEN):
            return self._json(403, {"error": "ページを読み込み直してください"})
        n = self._body_len()
        if n is None:
            return
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
            return self._json(200, gallery.pick(self.directory, str(req["id"])))
        except (KeyError, ValueError, TypeError) as e:
            return self._json(400, {"error": _ja(e)})

    def _body_len(self) -> int | None:
        """Content-Length as a size, or None after the 400 / 413 is sent ('abc' or '-1' used to kill the
        handler without an answer)."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0:
            self._json(400, {"error": "リクエストの大きさが正しくありません"})
            return None
        if n > MAX_BODY:
            self._json(413, {"error": "大きすぎます"})
            return None
        return n

    def _local(self) -> bool:
        if self.client_address[0] not in LOOPBACK or _host_of(self.headers.get("Host", "")) not in LOOPBACK:
            return False
        origin = self.headers.get("Origin")
        return origin is None or _host_of(origin) in LOOPBACK

    def _file(self, path: str) -> Path | None:
        """The file under the served root, or None when the path leaves it."""
        root = Path(self.directory).resolve()
        f = (root / path.lstrip("/")).resolve()
        return f if f.is_relative_to(root) else None

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj: dict) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json")

    def send_error(self, code, message=None, explain=None) -> None:  # the stock page is English and echoes the path
        """The error page in Japanese. The path is not written back; HEAD gets no body. (Directory listings: see list_directory.)"""
        from http import HTTPStatus

        try:
            phrase = HTTPStatus(code).phrase
        except ValueError:
            phrase = ""
        text = {404: "ページが見つかりません", 403: "このアドレスからは開けません"}.get(code, f"エラー({code})")
        more = {403: "<p>このパソコンでは 127.0.0.1 か localhost、ほかの機械からはサーバーの IP アドレスで開いてください。ドメイン名では開けません。</p>",
                404: "<p><a href='/'>シーン一覧</a>へ戻ってください。</p>"}.get(code, "")
        body = (f"<!DOCTYPE html><html lang='ja'><head><meta charset='utf-8'><title>{text}</title></head>"
                f"<body><h1>{text}</h1>{more}</body></html>").encode()
        self.send_response(code, phrase)
        self.send_header("Content-Type", "text/html;charset=utf-8")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD" and code >= 200 and code not in (204, 205, 304):
            self.wfile.write(body)

    def list_directory(self, path):  # only the scene list at "/"; no folder listings
        from datetime import datetime

        if unquote(urlparse(self.path).path) != "/":
            self.send_error(404)
            return
        rows = []
        for d in sorted(Path(self.directory).iterdir(), key=lambda q: q.name):
            f = d / PAGE
            if d.name.startswith(".") or not d.is_dir() or not f.is_file():
                continue
            when = datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            rows.append(f"<li><a href='{quote(d.name)}/{PAGE}'>{html.escape(d.name)}</a>"
                        f"<small> 更新 {when}</small></li>")
        body = ("<!DOCTYPE html><html lang='ja'><head><meta charset='utf-8'><title>シーン一覧</title></head>"
                "<body><h1>シーン一覧</h1>"
                + (f"<ul>{''.join(rows)}</ul>" if rows else "<p>シーンがありません</p>")
                + "</body></html>").encode()
        self._send(200, body, "text/html; charset=utf-8")
        return

    def log_message(self, *args) -> None:  # stdout/stderr belong to the MCP stdio transport
        pass


def edit(scene_dir: Path, req: dict) -> dict:
    """One edit from the page. try: issues if the object stood there (nothing saved, for coloring a drag);
    move: move_object (position and / or facing_deg; clears its layout); select: select_asset. A saved edit
    also rewrites scene.usda when there is one, so the USD follows the page. feedback: the user's words on one
    assumption row, kept for the agent; the scene is not changed. choose_layout: keep one proposed layout.
    note / note_delete: the user's words at a spot of the top view or the 3D viewer, kept for the agent."""
    from agentic_sim_world_gen import service

    op = req["op"]
    if op == "feedback":
        with _edit_lock:
            tok = service.ACTOR.set("preview")
            try:
                service.assumption_feedback(scene_dir, str(req["item"]), str(req.get("text") or ""),
                                            object=str(req["object"]) if req.get("object") else None)
            finally:
                service.ACTOR.reset(tok)
        return {"ok": True}
    if op in ("mood", "mood_undo"):  # a look from the sample pictures: asks before overwriting, undo
        with _edit_lock:
            tok = service.ACTOR.set("preview")
            try:
                got = service.apply_mood(scene_dir, "undo" if op == "mood_undo" else str(req["name"]),
                                         confirm=not req.get("force"))
            finally:
                service.ACTOR.reset(tok)
        if got.get("applied") is False:  # what the user decided would change: the page asks first
            return {"ok": False, "confirm": got["confirm"]}
        # The saved scene already rewrote the page; the USD follows in the background so the page shows the new
        # Colors at once (a shop with thousands of products takes a while to compose).
        return {"ok": True, "usd": _compose_later(scene_dir)}
    if op in ("note", "note_delete"):
        with _edit_lock:
            tok = service.ACTOR.set("preview")
            try:
                if op == "note_delete":
                    service.resolve_notes(scene_dir, [str(req["id"])])
                else:
                    num = lambda k: float(req[k]) if req.get(k) is not None else None
                    service.add_note(scene_dir, str(req.get("text") or ""),
                                     position=_xy(req["position"]) if req.get("position") is not None else None,
                                     object=str(req["object"]) if req.get("object") else None,
                                     view=str(req.get("view") or "plan"),
                                     frame=int(req["frame"]) if req.get("frame") is not None else None,
                                     u=num("u"), v=num("v"), aspect=num("aspect"))
            finally:
                service.ACTOR.reset(tok)
        return {"ok": True}
    if op == "choose_layout":  # keep one of the proposed layouts
        with _edit_lock:
            tok = service.ACTOR.set("preview")
            try:
                service.choose_layout(scene_dir, str(req["name"]))
            finally:
                service.ACTOR.reset(tok)
        return {"ok": True, "usd": _compose_later(scene_dir)}
    if op in ("restore", "remove", "duplicate", "density", "room", "light"):  # undo and the direct edits
        num = lambda k: float(req[k]) if req.get(k) is not None else None
        with _edit_lock:
            tok = service.ACTOR.set("preview")
            try:
                if op == "restore":
                    st = service.restore(scene_dir, int(req["version"]) if req.get("version") is not None else None)
                elif op == "remove":
                    st = service.remove_object(scene_dir, str(req["id"]))
                elif op == "duplicate":
                    st = service.duplicate_object(scene_dir, str(req["id"]))
                elif op == "density":
                    st = service.set_room(scene_dir, density=str(req["density"]), correction=True)
                elif op == "room":
                    _check_room_size(num("width"), num("depth"), num("height"))
                    st = service.set_room(scene_dir, width=num("width"), depth=num("depth"), height=num("height"),
                                          correction=True)
                else:
                    st = service.set_room(scene_dir, lighting_scale=num("lighting_scale"),
                                          light_kelvin=num("light_kelvin"), correction=True)
            finally:
                service.ACTOR.reset(tok)
        new = set(st.get("added") or [])
        mine = [i for i in st["issues"] if new & set(i["objects"])] if new else []
        return {"ok": True, "issues": mine, "usd": _compose_later(scene_dir)}
    oid = str(req["id"])
    if op == "try":
        return {"issues": service.try_move(scene_dir, oid, _xy(req["position"]), _finite(req["yaw_deg"]))}
    with _edit_lock:
        tok = service.ACTOR.set("preview")
        try:
            if op == "move":
                pos = _xy(req["position"]) if req.get("position") is not None else None
                fd = _finite(req["facing_deg"]) % 360 if req.get("facing_deg") is not None else None
                if pos is not None:
                    _check_inside(scene_dir, pos)
                st = service.move_object(scene_dir, oid, position=pos, facing_deg=fd)
            elif op == "select":
                st = (service.select_asset(scene_dir, oid, uri=str(req["uri"])) if req.get("uri")
                      else service.select_asset(scene_dir, oid, int(req["index"])))
            else:
                raise ValueError(f"unknown op '{op}'")
        finally:
            service.ACTOR.reset(tok)
    # The page redraws from the save at once; the USD follows in the background (a drag kept "保存中…"
    # for seconds and the page jumped while the shop composed)
    usd = _compose_later(scene_dir)
    mine = [i for i in st["issues"] if any(x == oid or x.startswith(oid + ".") for x in i["objects"])]
    return {"ok": True, "issues": mine, "usd": usd}


_composing: dict[Path, threading.Thread] = {}
_pending: set[Path] = set()
_compose_lock = threading.Lock()  # guards _composing / _pending; composing itself does not hold _edit_lock


def _compose_later(scene_dir: Path) -> bool:
    """Rewrite scene.usda in a thread, after the edit's save. Edits that come while it composes are folded into
    one more compose of the latest save (compose only reads the scene, so edits go on meanwhile). False when there
    is no USD yet."""
    from agentic_sim_world_gen import service
    from agentic_sim_world_gen.preview import page

    if not (scene_dir / "scene.usda").exists():
        return False

    def run() -> None:
        while True:
            with _compose_lock:
                if scene_dir not in _pending:
                    _composing.pop(scene_dir, None)
                    return
                _pending.discard(scene_dir)
            tok = service.ACTOR.set("preview")
            try:
                service.compose_scene(scene_dir, log=False)
                page.mark_usd_error(scene_dir, None)
            except Exception as e:  # kept in preview.json, the page says it (the agent's compose_scene reports it too)
                traceback.print_exc()  # the detail goes to the server log; the page only says it failed
                page.mark_usd_error(scene_dir, f"{type(e).__name__}: {e}"[:200])
            finally:
                service.ACTOR.reset(tok)

    with _compose_lock:
        _pending.add(scene_dir)
        if scene_dir in _composing:
            return True
        t = threading.Thread(target=run, daemon=True)
        _composing[scene_dir] = t
    t.start()
    return True


def wait_composed(timeout: float | None = None) -> None:
    """Wait for every background USD (tests)."""
    for t in list(_composing.values()):
        t.join(timeout)


_PYDANTIC_JA = {  # pydantic error type -> sentence ({f} = the field)
    "greater_than": "{f}は0より大きい数にしてください",
    "greater_than_equal": "{f}が小さすぎます",
    "less_than": "{f}が大きすぎます",
    "less_than_equal": "{f}が大きすぎます",
    "literal_error": "{f}は選べる値の中から選んでください",
    "float_parsing": "{f}は数値で入れてください",
    "int_parsing": "{f}は整数で入れてください",
    "finite_number": "{f}は有限の数にしてください",
    "missing": "{f}がありません",
}
# (text in the original message, sentence); the first that matches wins
_TEXT_JA = (
    ("could not convert string to float", "数値で入れてください"),
    ("that spot is outside the room", "部屋の外には書き込めません"),  # write_note; before the move one
    ("empty note", "メモが空です"),
    ("no camera for that view", "この視点には書き込めません。上面図でダブルクリックしてください"),
    ("not on the floor or an object", "床か物の上をダブルクリックしてください"),
    ("outside the room", "部屋の外には置けません"),
    ("is not a finite number", "数値が正しくありません"),
    ("unknown object id", "その物体が見つかりません(ページを読み込み直してください)"),
    ("out of range", "その候補はありません"),
    ("is not kept", "その版は残っていません"),
    ("unknown op", "この操作には対応していません"),
    ("too many values to unpack", "位置は x と y の 2 つで送ってください"),
    ("not enough values to unpack", "位置は x と y の 2 つで送ってください"),
    ("object is not iterable", "位置の形式が正しくありません"),
    ("Expecting", "送られた内容を読み取れません"),
)


_FIELD_JA = {"width": "幅", "depth": "奥行", "height": "天井高",
            "lighting_scale": "明るさ", "light_kelvin": "色温度", "density": "小物の量"}


def _ja(e: BaseException) -> str:
    """The page's error line in Japanese. The service keeps its English (MCP and its tests read it); this
    maps what it says on the way to the page. Unknown ones show the first line of the original in brackets."""
    from pydantic import ValidationError

    if isinstance(e, ValidationError):
        errs = e.errors()
        if errs:
            f = ".".join(_FIELD_JA.get(str(x), str(x)) for x in errs[0]["loc"]) or "値"
            t = _PYDANTIC_JA.get(errs[0]["type"])
            return t.format(f=f) if t else f"{f}の値が正しくありません"
    if isinstance(e, json.JSONDecodeError):
        return "送られた内容を読み取れません"
    if isinstance(e, KeyError) and not str(e.args[0] if e.args else "").startswith("unknown object id"):
        return f"項目が足りません({e.args[0] if e.args else ''})"
    msg = str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)
    if msg.startswith("部屋の"):  # the page's own guard (_check_room_size) already speaks Japanese
        return msg
    for needle, ja in _TEXT_JA:
        if needle in msg:
            return ja
    lines = [x.strip() for x in msg.splitlines() if x.strip() and "http" not in x]
    return f"変更できません({(lines[0] if lines else '')[:80]})"


def _xy(v) -> tuple[float, float]:
    x, y = (float(a) for a in v)
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ValueError("position is not a finite number")
    return round(x, 3), round(y, 3)


def _finite(v) -> float:
    x = float(v)
    if not math.isfinite(x):
        raise ValueError("angle is not a finite number")
    return x


def _check_room_size(width: float | None, depth: float | None, height: float | None) -> None:
    """Saved room sizes from the page, with a Japanese message; service set_room enforces the same limits."""
    from agentic_sim_world_gen.service.edits import _MAX_ROOM_HEIGHT_M, _MAX_ROOM_M  # one limit, in the service

    for name, v, top in (("幅", width, _MAX_ROOM_M), ("奥行き", depth, _MAX_ROOM_M), ("天井高", height, _MAX_ROOM_HEIGHT_M)):
        if v is not None and (not math.isfinite(v) or v > top):
            raise ValueError(f"部屋の{name}は {top:g} m 以下にしてください")


_REACH = 0.05  # m: how far past the room's edge a saved position may be (an exact edge passes)


def _check_inside(scene_dir: Path, pos: tuple[float, float]) -> None:
    """Saved moves only: the widest extent of the room (slab, plan bounds, the site around it) plus _REACH.
    move_object itself stays open for the agent (MCP); this is the page's guard against 1e9."""
    from agentic_sim_world_gen import service
    from agentic_sim_world_gen.layout.room import RoomGeometry

    g = RoomGeometry(service.load(scene_dir).spec.room)
    boxes = [g.bounds, g.slab] + ([g.site_bounds] if g.site_bounds else [])
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    if not (x0 - _REACH <= pos[0] <= x1 + _REACH and y0 - _REACH <= pos[1] <= y1 + _REACH):
        raise ValueError(f"position {pos[0]:g}, {pos[1]:g} is outside the room")


def _address() -> tuple[str, int]:
    host, _, port = os.environ.get("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:8765").rpartition(":")
    return host or "127.0.0.1", int(port or 8765)


def _ports_file() -> Path:
    return Path(os.environ.get("AGENTIC_SIM_WORLD_GEN_CACHE", "~/.cache/agentic-sim-world-gen")).expanduser() / "preview_ports.json"


def _last_port(root: Path) -> int | None:
    try:
        return int(json.loads(_ports_file().read_text())[str(root)])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _remember_port(root: Path, port: int) -> None:
    f = _ports_file()
    try:
        ports = json.loads(f.read_text())
    except (OSError, ValueError):
        ports = {}
    if ports.get(str(root)) == port:
        return
    ports[str(root)] = port
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(ports))
    except OSError:
        pass


def serve(root: str | Path) -> ThreadingHTTPServer:
    """Start (once) a server for `root` in the background and return it."""
    root = Path(root).resolve()
    with _lock:
        if root in _servers:
            return _servers[root]
        host, port = _address()
        handler = partial(_Handler, directory=str(root))
        httpd = None
        # the configured port, then the one this folder had last time (an ssh -L tunnel keeps working across
        # Turns), then the next few, then any free port
        for p in dict.fromkeys([port, _last_port(root), *range(port + 1, port + 20), 0]):
            if p is None:
                continue
            try:
                httpd = ThreadingHTTPServer((host, p), handler)
                break
            except OSError:  # taken (another session)
                continue
        _remember_port(root, httpd.server_address[1])
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        _servers[root] = httpd
        return httpd


def url_for(scene_dir: str | Path) -> str:
    d = Path(scene_dir).resolve()
    httpd = serve(d.parent)
    host, port = httpd.server_address[:2]
    shown = "127.0.0.1" if host in ("0.0.0.0", "") else host
    return f"http://{shown}:{port}/{quote(d.name)}/{PAGE}"


def page_is_open(scene_dir: str | Path, within_s: float = 12.0) -> bool:
    # A page in a background tab polls every 5 s (page.py), and the browser may throttle timers further, so 3 s
    # would call a page that is open "closed" and open_preview would open a second tab.
    return time.time() - _polled.get(Path(scene_dir).resolve(), 0) < within_s


def can_open_browser() -> bool:
    if os.environ.get("AGENTIC_SIM_WORLD_GEN_BROWSER"):
        return True
    if sys.platform == "darwin":
        return not os.environ.get("SSH_CONNECTION")
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def open_browser(url: str) -> bool:
    """AGENTIC_SIM_WORLD_GEN_BROWSER or xdg-open / open, detached and silent (never a text browser on the MCP's stdio)."""
    if not can_open_browser():
        return False
    if custom := os.environ.get("AGENTIC_SIM_WORLD_GEN_BROWSER"):
        cmd = [a.replace("{url}", url) for a in shlex.split(custom)]
        if "{url}" not in custom:
            cmd.append(url)
    else:
        cmd = ["open", url] if sys.platform == "darwin" else ["xdg-open", url]
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        return False
    return True
