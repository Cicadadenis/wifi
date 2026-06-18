#!/usr/bin/env python3
"""HTTP file manager: browse, multi upload/download, create and extract archives."""

from __future__ import annotations

import email.parser
import html
import http.server
import io
import os
import signal
import socketserver
import subprocess
import sys
import tarfile
import urllib.parse
import zipfile
from pathlib import Path

DEFAULT_PORT = 8080
ROOT = Path.cwd().resolve()
ARCHIVE_SUFFIXES = {".zip", ".tar", ".tgz", ".tar.gz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz"}


def kill_port_process(port: int) -> None:
    try:
        result = subprocess.run(
            ["fuser", f"{port}/tcp"],
            capture_output=True,
            text=True,
            check=False,
        )
        pid = result.stdout.strip().split()[-1] if result.stdout.strip() else ""
        if pid.isdigit():
            os.kill(int(pid), signal.SIGKILL)
            print(f"Остановлен процесс {pid} на порту {port}")
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def safe_rel_path(raw: str) -> Path:
    raw = raw.replace("\\", "/").strip("/")
    candidate = (ROOT / raw).resolve()
    if candidate != ROOT and ROOT not in candidate.parents:
        raise ValueError("invalid path")
    return candidate


def is_archive(path: Path) -> bool:
    name = path.name.lower()
    return any(name.endswith(suffix) for suffix in ARCHIVE_SUFFIXES)


def human_size(num: int) -> str:
    units = ("B", "KB", "MB", "GB", "TB")
    size = float(num)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def parse_multipart(content_type: str, body: bytes) -> list[tuple[str, bytes]]:
    header = f"Content-Type: {content_type}\r\n\r\n".encode()
    message = email.parser.BytesParser().parsebytes(header + body)
    items: list[tuple[str, bytes]] = []
    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue
        disp = part.get("Content-Disposition", "")
        if "form-data" not in disp:
            continue
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        key = filename if filename else (name or "")
        items.append((key, payload))
    return items


def parse_form_fields(content_type: str, body: bytes) -> dict[str, list[str]]:
    fields: dict[str, list[str]] = {}
    for key, payload in parse_multipart(content_type, body):
        if not key:
            continue
        try:
            value = payload.decode("utf-8", errors="replace")
        except AttributeError:
            continue
        fields.setdefault(key, []).append(value)
    return fields


def parse_upload_files(content_type: str, body: bytes) -> list[tuple[str, bytes]]:
    header = f"Content-Type: {content_type}\r\n\r\n".encode()
    message = email.parser.BytesParser().parsebytes(header + body)
    files: list[tuple[str, bytes]] = []
    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue
        disp = part.get("Content-Disposition", "")
        if "filename=" not in disp:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True)
        if not filename or payload is None:
            continue
        files.append((Path(filename).name, payload))
    return files


def list_directory(directory: Path) -> tuple[list[Path], list[Path]]:
    entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
    dirs = [p for p in entries if p.is_dir()]
    files = [p for p in entries if p.is_file()]
    return dirs, files


def rel_to_root(path: Path) -> str:
    rel = path.relative_to(ROOT)
    return "" if str(rel) == "." else str(rel).replace("\\", "/")


def build_breadcrumbs(rel_dir: str) -> str:
    crumbs = ['<a href="/">/</a>']
    if rel_dir:
        cumulative: list[str] = []
        for segment in rel_dir.split("/"):
            if not segment:
                continue
            cumulative.append(segment)
            path = "/".join(cumulative)
            crumbs.append(
                f'<a href="/?dir={urllib.parse.quote(path)}">{html.escape(segment)}</a>'
            )
    return f'<div class="breadcrumbs">Путь: {" / ".join(crumbs)}</div>'


def browser_url(rel_dir: str = "") -> str:
    if not rel_dir:
        return "/"
    return f"/?dir={urllib.parse.quote(rel_dir)}"


def build_zip(paths: list[Path]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in paths:
            rel = rel_to_root(path)
            if path.is_dir():
                for root, _, files in os.walk(path):
                    root_path = Path(root)
                    for filename in files:
                        file_path = root_path / filename
                        arcname = rel_to_root(file_path)
                        zf.write(file_path, arcname)
            else:
                zf.write(path, rel)
    buffer.seek(0)
    return buffer.read()


def create_zip_archive(target_dir: Path, paths: list[Path], archive_name: str) -> Path:
    if not archive_name.lower().endswith(".zip"):
        archive_name += ".zip"
    archive_path = (target_dir / archive_name).resolve()
    if archive_path != target_dir and ROOT not in archive_path.parents and archive_path != ROOT:
        raise ValueError("invalid archive path")
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in paths:
            rel = rel_to_root(path)
            if path.is_dir():
                for root, _, files in os.walk(path):
                    root_path = Path(root)
                    for filename in files:
                        file_path = root_path / filename
                        zf.write(file_path, rel_to_root(file_path))
            else:
                zf.write(path, rel)
    return archive_path


def extract_archive(archive_path: Path, target_dir: Path) -> None:
    name = archive_path.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for member in zf.namelist():
                dest = (target_dir / member).resolve()
                if dest != target_dir and ROOT not in dest.parents and dest != ROOT:
                    raise ValueError("unsafe archive entry")
            zf.extractall(target_dir)
        return

    mode = "r"
    if name.endswith((".tar.gz", ".tgz")):
        mode = "r:gz"
    elif name.endswith((".tar.bz2", ".tbz2")):
        mode = "r:bz2"
    elif name.endswith((".tar.xz", ".txz")):
        mode = "r:xz"
    elif name.endswith(".tar"):
        mode = "r:"

    with tarfile.open(archive_path, mode) as tf:
        for member in tf.getmembers():
            dest = (target_dir / member.name).resolve()
            if dest != target_dir and ROOT not in dest.parents and dest != ROOT:
                raise ValueError("unsafe archive entry")
        try:
            tf.extractall(target_dir, filter="data")
        except TypeError:
            tf.extractall(target_dir)


def page_shell(title: str, body: str, notice: str = "", rel_dir: str | None = "") -> bytes:
    notice_html = f'<div class="notice">{html.escape(notice)}</div>' if notice else ""
    nav_html = build_breadcrumbs(rel_dir or "") if rel_dir is not None else ""
    page = f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root {{
  --bg: #0b0f0c;
  --panel: #121812;
  --line: #1f3d1f;
  --text: #7dff7d;
  --muted: #4fa84f;
  --link: #6fe8ff;
  --warn: #ffd166;
  --danger: #ff6b6b;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font: 14px/1.5 Consolas, "Courier New", monospace;
}}
.wrap {{ max-width: 1200px; margin: 0 auto; padding: 20px; }}
h1, h2 {{ margin: 0 0 12px; font-size: 20px; }}
.panel {{
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 16px;
  margin-bottom: 16px;
}}
.toolbar {{
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 12px;
}}
a {{ color: var(--link); text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
button, .btn {{
  background: #182418;
  color: var(--text);
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 8px 12px;
  cursor: pointer;
}}
button:hover, .btn:hover {{ border-color: var(--text); }}
input[type=file], input[type=text] {{
  background: #101510;
  color: var(--text);
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 8px;
}}
table {{
  width: 100%;
  border-collapse: collapse;
}}
th, td {{
  border-bottom: 1px solid var(--line);
  padding: 8px;
  text-align: left;
  vertical-align: top;
}}
th {{ color: var(--muted); font-weight: normal; }}
.size {{ color: var(--muted); white-space: nowrap; }}
.notice {{
  background: #1a241a;
  border: 1px solid var(--line);
  border-left: 4px solid var(--warn);
  padding: 10px 12px;
  margin-bottom: 16px;
}}
.path {{ color: var(--muted); word-break: break-all; }}
.breadcrumbs {{
  margin-bottom: 12px;
  word-break: break-all;
}}
.breadcrumbs a {{
  color: var(--link);
  font-weight: bold;
}}
.breadcrumbs a:hover {{
  text-decoration: underline;
}}
.folder-link {{
  color: var(--link);
  font-weight: bold;
}}
.folder-link:hover {{
  text-decoration: underline;
}}
tr.dir-row:hover td {{
  background: #152015;
}}
td.row-actions {{
  white-space: nowrap;
}}
td.row-actions a {{
  margin-right: 10px;
}}
.actions {{ display: flex; flex-wrap: wrap; gap: 8px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>{html.escape(title)}</h1>
  {nav_html}
  {notice_html}
  {body}
</div>
<script>
function toggleAll(source) {{
  document.querySelectorAll('input[name="selected"]').forEach(cb => cb.checked = source.checked);
}}
function openFolder(event, url) {{
  if (event.target.closest('input, a, button, label')) {{
    return;
  }}
  window.location.href = url;
}}
</script>
</body>
</html>"""
    return page.encode("utf-8")


class FileManagerHandler(http.server.BaseHTTPRequestHandler):
    server_version = "FileManagerHTTP/1.0"

    def log_message(self, format: str, *args) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

    def send_html(self, status: int, content: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def send_bytes(self, status: int, data: bytes, content_type: str, filename: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location: str, notice: str = "") -> None:
        if notice:
            location = f"{location}&msg={urllib.parse.quote(notice)}" if "?" in location else f"{location}?msg={urllib.parse.quote(notice)}"
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def current_dir(self) -> Path:
        query = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(query)
        rel = params.get("dir", [""])[0]
        return safe_rel_path(rel)

    def read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(length)

    def render_browser(self, directory: Path, notice: str = "") -> bytes:
        rel_dir = rel_to_root(directory)
        dirs, files = list_directory(directory)

        rows = []
        if directory != ROOT:
            parent = rel_to_root(directory.parent) if directory.parent != ROOT else ""
            parent_href = browser_url(parent)
            rows.append(
                f'<tr class="dir-row" onclick="openFolder(event, \'{parent_href}\')" style="cursor:pointer">'
                f'<td></td>'
                f'<td colspan="2"><a class="folder-link" href="{parent_href}">..</a> '
                f'<span class="path">(на уровень выше)</span></td>'
                f'<td class="row-actions"><a href="{parent_href}">открыть</a></td>'
                "</tr>"
            )

        for item in dirs:
            item_rel = rel_to_root(item)
            href = browser_url(item_rel)
            rows.append(
                f'<tr class="dir-row" onclick="openFolder(event, \'{href}\')" style="cursor:pointer">'
                f'<td><input type="checkbox" name="selected" value="{html.escape(item_rel)}"></td>'
                f'<td><a class="folder-link" href="{href}">{html.escape(item.name)}/</a></td>'
                '<td class="size">—</td>'
                f'<td class="row-actions">'
                f'<a href="{href}">открыть</a>'
                f'<a href="/download?path={urllib.parse.quote(item_rel)}">скачать</a>'
                "</td>"
                "</tr>"
            )

        for item in files:
            item_rel = rel_to_root(item)
            size = human_size(item.stat().st_size)
            archive_mark = " 📦" if is_archive(item) else ""
            rows.append(
                "<tr>"
                f'<td><input type="checkbox" name="selected" value="{html.escape(item_rel)}"></td>'
                f'<td><a href="/download?path={urllib.parse.quote(item_rel)}">{html.escape(item.name)}</a>{archive_mark}</td>'
                f'<td class="size">{size}</td>'
                f'<td class="row-actions"><a href="/download?path={urllib.parse.quote(item_rel)}">скачать</a></td>'
                "</tr>"
            )

        dir_label = "/" if not rel_dir else f"/{rel_dir}"
        body = f"""
<div class="panel">
  <div class="path">Текущая папка: <strong>{html.escape(dir_label)}</strong></div>
  <form method="post" action="/action">
    <input type="hidden" name="dir" value="{html.escape(rel_dir)}">
    <div class="toolbar actions">
      <label><input type="checkbox" onclick="toggleAll(this)"> выбрать все</label>
      <button type="submit" name="action" value="download">Скачать выбранное (ZIP)</button>
      <button type="submit" name="action" value="archive">Создать ZIP-архив</button>
      <button type="submit" name="action" value="extract">Распаковать выбранное</button>
    </div>
    <table>
      <thead><tr><th></th><th>Имя</th><th>Размер</th><th>Действия</th></tr></thead>
      <tbody>{''.join(rows) if rows else '<tr><td colspan="4">Папка пуста</td></tr>'}</tbody>
    </table>
    <div class="toolbar" style="margin-top:12px">
      <input type="text" name="archive_name" placeholder="имя_архива.zip">
    </div>
  </form>
</div>
<div class="panel">
  <h2>Загрузить файлы</h2>
  <form method="post" action="/upload" enctype="multipart/form-data">
    <input type="hidden" name="dir" value="{html.escape(rel_dir)}">
    <input type="file" name="files" multiple required>
    <button type="submit">Загрузить</button>
  </form>
</div>
"""
        return page_shell("Файловый менеджер", body, notice, rel_dir)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        notice = params.get("msg", [""])[0]
        rel_dir = params.get("dir", [""])[0]

        try:
            if parsed.path in ("", "/"):
                directory = self.current_dir()
                if not directory.exists():
                    self.send_html(
                        404,
                        page_shell(
                            "Ошибка",
                            "<div class='panel'>Папка не найдена</div>",
                            rel_dir=rel_dir,
                        ),
                    )
                    return
                if not directory.is_dir():
                    self.send_html(
                        400,
                        page_shell(
                            "Ошибка",
                            "<div class='panel'>Указанный путь не является папкой</div>",
                            rel_dir=rel_dir,
                        ),
                    )
                    return
                self.send_html(200, self.render_browser(directory, notice))
                return

            if parsed.path == "/download":
                rel = params.get("path", [""])[0]
                target = safe_rel_path(rel)
                parent_dir = rel_to_root(target.parent) if target.parent != ROOT else ""
                if not target.exists():
                    self.send_html(
                        404,
                        page_shell(
                            "Ошибка",
                            "<div class='panel'>Файл не найден</div>",
                            rel_dir=parent_dir,
                        ),
                    )
                    return
                if target.is_dir():
                    data = build_zip([target])
                    filename = f"{target.name}.zip"
                    self.send_bytes(200, data, "application/zip", filename)
                    return
                data = target.read_bytes()
                content_type = "application/octet-stream"
                self.send_bytes(200, data, content_type, target.name)
                return

            self.send_html(
                404,
                page_shell(
                    "Ошибка",
                    "<div class='panel'>Страница не найдена</div>",
                    rel_dir=rel_dir,
                ),
            )
        except ValueError:
            self.send_html(
                400,
                page_shell(
                    "Ошибка",
                    "<div class='panel'>Недопустимый путь</div>",
                    rel_dir=rel_dir,
                ),
            )
        except Exception as exc:
            self.send_html(
                500,
                page_shell(
                    "Ошибка",
                    f"<div class='panel'>{html.escape(str(exc))}</div>",
                    rel_dir=rel_dir,
                ),
            )

    def do_POST(self) -> None:
        content_type = self.headers.get("Content-Type", "")
        body = self.read_body()

        try:
            if self.path == "/upload":
                fields = parse_form_fields(content_type, body)
                rel_dir = fields.get("dir", [""])[0]
                directory = safe_rel_path(rel_dir)
                uploaded = parse_upload_files(content_type, body)
                if not uploaded:
                    self.redirect(self.location_for_dir(rel_dir), "Файлы не выбраны")
                    return
                saved = []
                for filename, payload in uploaded:
                    dest = directory / filename
                    dest.write_bytes(payload)
                    saved.append(filename)
                self.redirect(self.location_for_dir(rel_dir), f"Загружено: {', '.join(saved)}")
                return

            if self.path == "/action":
                fields = parse_form_fields(content_type, body)
                rel_dir = fields.get("dir", [""])[0]
                directory = safe_rel_path(rel_dir)
                action = fields.get("action", [""])[0]
                selected = fields.get("selected", [])
                archive_name = fields.get("archive_name", ["archive.zip"])[0].strip() or "archive.zip"

                if not selected:
                    self.redirect(self.location_for_dir(rel_dir), "Ничего не выбрано")
                    return

                paths = [safe_rel_path(item) for item in selected]

                if action == "download":
                    data = build_zip(paths)
                    filename = "download.zip" if len(paths) > 1 else f"{paths[0].name}.zip"
                    self.send_bytes(200, data, "application/zip", filename)
                    return

                if action == "archive":
                    archive_path = create_zip_archive(directory, paths, archive_name)
                    self.redirect(
                        self.location_for_dir(rel_dir),
                        f"Создан архив: {archive_path.name}",
                    )
                    return

                if action == "extract":
                    extracted = []
                    for path in paths:
                        if not path.is_file() or not is_archive(path):
                            continue
                        extract_archive(path, directory)
                        extracted.append(path.name)
                    if not extracted:
                        self.redirect(self.location_for_dir(rel_dir), "Нет архивов для распаковки")
                        return
                    self.redirect(
                        self.location_for_dir(rel_dir),
                        f"Распаковано: {', '.join(extracted)}",
                    )
                    return

                self.redirect(self.location_for_dir(rel_dir), "Неизвестное действие")
                return

            self.send_html(
                404,
                page_shell(
                    "Ошибка",
                    "<div class='panel'>Страница не найдена</div>",
                ),
            )
        except ValueError:
            rel_dir = ""
            if content_type.startswith("multipart/form-data"):
                try:
                    fields = parse_form_fields(content_type, body)
                    rel_dir = fields.get("dir", [""])[0]
                except Exception:
                    rel_dir = ""
            self.redirect(self.location_for_dir(rel_dir), "Недопустимый путь")
        except Exception as exc:
            rel_dir = ""
            if content_type.startswith("multipart/form-data"):
                try:
                    fields = parse_form_fields(content_type, body)
                    rel_dir = fields.get("dir", [""])[0]
                except Exception:
                    rel_dir = ""
            self.send_html(
                500,
                page_shell(
                    "Ошибка",
                    f"<div class='panel'>{html.escape(str(exc))}</div>",
                    rel_dir=rel_dir,
                ),
            )

    @staticmethod
    def location_for_dir(rel_dir: str) -> str:
        return browser_url(rel_dir)


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT
    kill_port_process(port)
    os.chdir(ROOT)
    print(f"Корневая папка: {ROOT}")
    print(f"Сервер: http://0.0.0.0:{port}")
    with ThreadingHTTPServer(("", port), FileManagerHandler) as httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nСервер остановлен")


if __name__ == "__main__":
    main()
