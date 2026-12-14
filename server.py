#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Görsel Atölyesi sunucusu
- /workspace altındaki statik dosyaları sunar (index.html, models/, vendor/...)
- /cdn/<path>  -> https://cdn.jsdelivr.net/<path>   (diskte önbellekler)
- /hf/<path>   -> https://huggingface.co/<path>     (diskte önbellekler)

Böylece tarayıcı yalnızca bu sunucuyla (aynı origin) konuşur; model ve
kütüphane indirmeleri sunucu üzerinden yapılır ve tek seferliktir.
"""
import os
import sys
import json
import shutil
import mimetypes
import threading
import urllib.request
import urllib.error
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, ".cache")
LAMA = os.path.join(ROOT, "models", "lama_fp32.onnx")
# Model yerelde yoksa buradan otomatik indirilir (tek seferlik).
LAMA_URL = "https://huggingface.co/Carve/LaMa-ONNX/resolve/main/lama_fp32.onnx"
os.makedirs(CACHE, exist_ok=True)

PORT = 8080

UPSTREAM = {
    "/cdn": "https://cdn.jsdelivr.net",
    "/hf": "https://huggingface.co",
}

EXTRA_TYPES = {
    ".wasm": "application/wasm",
    ".mjs": "text/javascript",
    ".js": "text/javascript",
    ".onnx": "application/octet-stream",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".data": "application/octet-stream",
}
for _ext, _type in EXTRA_TYPES.items():
    mimetypes.add_type(_type, _ext)

CHUNK = 262144


class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def log_message(self, fmt, *args):
        sys.stderr.write("[srv] %s %s\n" % (self.address_string(), fmt % args))

    def guess_type(self, path):
        ext = os.path.splitext(str(path))[1].lower()
        if ext in EXTRA_TYPES:
            return EXTRA_TYPES[ext]
        return super().guess_type(path)

    # ---- yönlendirme ----
    def do_GET(self):
        self._route("GET")

    def do_HEAD(self):
        self._route("HEAD")

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/api/clear":
            return self._api_clear()
        return self._simple(404, "not found")

    def _route(self, method):
        path = self.path.split("?")[0]
        if path == "/api/status":
            return self._api_status()
        # IDE önizleme indirme düğmesi: /download?path=<mutlak yol>
        if path == "/download":
            return self._download_query()
        # IDE dosya istekleri: /workspace/<göreli yol>
        if path.startswith("/workspace/"):
            return self._serve_workspace(path)
        # Doğrudan indirme (önizleme tarayıcısından çalışır)
        if path.startswith("/indir/"):
            return self._download(path[len("/indir/"):])
        # LaMa modeli yerelde yoksa HF'den indirip models/ altına kaydeder.
        if path == "/models/lama_fp32.onnx" and not os.path.isfile(LAMA):
            return self._proxy_file(method, LAMA_URL, LAMA)
        for prefix, base in UPSTREAM.items():
            if self.path == prefix or self.path.startswith(prefix + "/") or self.path.startswith(prefix + "?"):
                return self._proxy(method, prefix, base)
        return self._static(method)

    def _static(self, method):
        # Kök dizin kontrol panelini gösterir; uygulamaya /index.html üzerinden gidilir.
        if self.path == "/" or self.path == "":
            panel = os.path.join(ROOT, "panel.html")
            if os.path.isfile(panel):
                return self._serve_cached(panel, method)
        if method == "HEAD":
            return super().do_HEAD()
        return super().do_GET()

    # ---- panel API ----
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _api_status(self):
        files = {}
        total = 0
        for dirpath, _dirs, names in os.walk(CACHE):
            for name in names:
                fp = os.path.join(dirpath, name)
                try:
                    sz = os.path.getsize(fp)
                except OSError:
                    continue
                total += sz
                rel = os.path.relpath(fp, CACHE).replace(os.sep, "/")
                files["/" + rel] = sz
        try:
            lama_size = os.path.getsize(LAMA)
        except OSError:
            lama_size = 0
        return self._json({
            "ok": True,
            "port": PORT,
            "lama": {"present": lama_size > 0, "size": lama_size},
            "cacheBytes": total,
            "files": files,
        })

    def _api_clear(self):
        try:
            for name in os.listdir(CACHE):
                p = os.path.join(CACHE, name)
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            return self._json({"ok": True})
        except Exception as e:  # noqa
            return self._json({"ok": False, "error": str(e)}, 500)

    # ---- doğrudan indirme ----
    ALLOW_DOWNLOAD = {
        "Gorsel-Atolyesi.html", "Gorsel-Atolyesi.zip",
        "index.html", "panel.html", "server.py", "basla.bat", "OKU-BENI.txt",
    }

    def _download(self, name):
        name = os.path.basename(name.split("?")[0])
        if name not in self.ALLOW_DOWNLOAD:
            return self._simple(404, "not found")
        fp = os.path.join(ROOT, name)
        if not os.path.isfile(fp):
            return self._simple(404, "not found")
        return self._send_as_file(fp)

    # ---- IDE önizleme indirmesi: /download?path=<mutlak yol> ----
    def _download_query(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        raw = (q.get("path") or [""])[0]
        if not raw:
            return self._simple(400, "missing path")
        target = os.path.abspath(urllib.parse.unquote(raw))
        root = os.path.abspath(ROOT)
        if target != root and not target.startswith(root + os.sep):
            return self._simple(403, "forbidden")
        if not os.path.isfile(target):
            return self._simple(404, "not found")
        return self._send_as_file(target)

    def _serve_workspace(self, path):
        rel = path[len("/workspace/"):]
        target = os.path.abspath(os.path.join(ROOT, rel))
        root = os.path.abspath(ROOT)
        if not target.startswith(root + os.sep) or not os.path.isfile(target):
            return self._simple(404, "not found")
        return self._serve_cached(target, self.command)

    def _send_as_file(self, fp):
        name = os.path.basename(fp)
        size = os.path.getsize(fp)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            with open(fp, "rb") as f:
                while True:
                    chunk = f.read(CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---- önbellekli proxy ----
    def _proxy(self, method, prefix, base):
        rel = self.path[len(prefix):].lstrip("/")
        url = base + "/" + rel
        clean = rel.split("?")[0]
        cache_path = os.path.join(CACHE, prefix.strip("/"), clean)
        rng = self.headers.get("Range")

        if os.path.isfile(cache_path) and not rng:
            return self._serve_cached(cache_path, method)

        headers = {"User-Agent": self.headers.get("User-Agent", "Mozilla/5.0")}
        for h in ("Range", "Accept"):
            if self.headers.get(h):
                headers[h] = self.headers.get(h)
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            resp = urllib.request.urlopen(req, timeout=300)
        except urllib.error.HTTPError as e:
            self._simple(e.code, "upstream %s" % e.code)
            return
        except Exception as e:  # noqa
            self._simple(502, "proxy error: %s" % e)
            return

        status = resp.status
        ctype = resp.headers.get("Content-Type", "application/octet-stream")
        clen = resp.headers.get("Content-Length")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if clen:
            self.send_header("Content-Length", clen)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "public, max-age=31536000")
        self.end_headers()
        if method == "HEAD":
            resp.close()
            return

        tmp = None
        f = None
        if not rng:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            tmp = cache_path + ".part-%d" % threading.get_ident()
            try:
                f = open(tmp, "wb")
            except OSError:
                f = None
        try:
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                self.wfile.write(chunk)
                if f:
                    f.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            resp.close()
            if f:
                f.close()
                try:
                    os.replace(tmp, cache_path)
                except OSError:
                    pass

    def _proxy_file(self, method, url, dest):
        """Bir uzak dosyayı indirip diske kaydeder; sonraki isteklerde yerelden sunar."""
        if os.path.isfile(dest):
            return self._serve_cached(dest, method)
        headers = {"User-Agent": self.headers.get("User-Agent", "Mozilla/5.0")}
        rng = self.headers.get("Range")
        if rng:
            headers["Range"] = rng
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            resp = urllib.request.urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            self._simple(e.code, "upstream %s" % e.code)
            return
        except Exception as e:  # noqa
            self._simple(502, "proxy error: %s" % e)
            return
        status = resp.status
        ctype = resp.headers.get("Content-Type", "application/octet-stream")
        clen = resp.headers.get("Content-Length")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if clen:
            self.send_header("Content-Length", clen)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "public, max-age=31536000")
        self.end_headers()
        if method == "HEAD":
            resp.close()
            return
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        f = open(dest + ".part", "wb") if not rng else None
        try:
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                self.wfile.write(chunk)
                if f:
                    f.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            resp.close()
            if f:
                f.close()
                try:
                    os.replace(dest + ".part", dest)
                except OSError:
                    pass

    def _serve_cached(self, path, method):
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Length", str(size))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "public, max-age=31536000")
        self.end_headers()
        if method == "HEAD":
            return
        with open(path, "rb") as f:
            while True:
                chunk = f.read(CHUNK)
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    break

    def _simple(self, code, msg):
        body = msg.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


def main():
    global PORT
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    PORT = int(args[0]) if args else 8080
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    httpd.daemon_threads = True
    url = "http://localhost:%d/" % PORT
    print("Görsel Atölyesi sunucusu: %s  (kök: %s)" % (url, ROOT), flush=True)
    print("Kontrol paneli: %s  —  Uygulama: %sindex.html" % (url, url), flush=True)
    if "--no-open" not in sys.argv:
        try:
            import webbrowser
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()
        except Exception:  # noqa
            pass
    httpd.serve_forever()


if __name__ == "__main__":
    main()
