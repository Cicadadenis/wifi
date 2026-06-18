#!/usr/bin/env python3
import http.server
import os
import signal
import subprocess
import email.parser

PORT = 8080

try:
    result = subprocess.run(['fuser', f'{PORT}/tcp'], capture_output=True, text=True)
    pid = result.stdout.strip()
    if pid:
        os.kill(int(pid), signal.SIGKILL)
        print(f'РЈР±РёС‚ РїСЂРѕС†РµСЃСЃ {pid} РЅР° РїРѕСЂС‚Сѓ {PORT}')
except:
    pass

class Handler(http.server.BaseHTTPRequestHandler):

    def do_GET(self):
        if self.path == '/':
            files = [f for f in os.listdir('.') if os.path.isfile(f)]
            self.send_response(200)
            self.send_header('Content-type', 'text/html; charset=utf-8')
            self.end_headers()
            html = '<html><head><meta charset="utf-8"><style>body{background:#111;color:#0f0;font-family:monospace;padding:20px}a{color:#0ff}input,button{background:#222;color:#0f0;border:1px solid #0f0;padding:5px}</style></head><body>'
            html += '<h2>Р¤Р°Р№Р»С‹</h2><ul>'
            for f in sorted(files):
                html += f'<li><a href="/dl/{f}">{f}</a></li>'
            html += '</ul><hr><h2>Р—Р°РіСЂСѓР·РёС‚СЊ С„Р°Р№Р»</h2><form method="POST" enctype="multipart/form-data"><input type="file" name="f"><br><br><button type="submit">Р—Р°РіСЂСѓР·РёС‚СЊ</button></form></body></html>'
            self.wfile.write(html.encode())
        elif self.path.startswith('/dl/'):
            fname = self.path[4:]
            if os.path.exists(fname):
                self.send_response(200)
                self.send_header('Content-Disposition', f'attachment; filename="{fname}"')
                self.end_headers()
                with open(fname, 'rb') as f:
                    self.wfile.write(f.read())
            else:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        content_type = self.headers['Content-Type']
        content_length = int(self.headers['Content-Length'])
        body = self.rfile.read(content_length)
        msg = email.parser.BytesParser().parsebytes(
            f'Content-Type: {content_type}\r\n\r\n'.encode() + body
        )
        filename = None
        filedata = None
        for part in msg.walk():
            disp = part.get('Content-Disposition', '')
            if 'filename=' in disp:
                filename = part.get_filename()
                filedata = part.get_payload(decode=True)
                break
        if filename and filedata is not None:
            with open(filename, 'wb') as f:
                f.write(filedata)
            self.send_response(200)
            self.send_header('Content-type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(f'<meta charset="utf-8"><p style="color:#0f0">Р—Р°РіСЂСѓР¶РµРЅРѕ: {filename} <a href="/" style="color:#0ff">РќР°Р·Р°Рґ</a></p>'.encode())
        else:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'<p style="color:red">Error</p>')

    def log_message(self, *a):
        pass

print(f'РЎРµСЂРІРµСЂ: http://0.0.0.0:{PORT}')
http.server.HTTPServer(('', PORT), Handler).serve_forever()