#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""零成本 Token 聚合路由：把多家免费额度合成一个 OpenAI 兼容端点。

用法：
  python3 free_router.py --check            # 逐个试调，打印哪些渠道真的能出 token
  python3 free_router.py --port 8787        # 启动本地 OpenAI 兼容端点
"""
import argparse
import json
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path(
HERE = Path(__file__).resolve().parent
CFG = HERE / "channels.json"
TIMEOUT = 60


def channels():
    try:
        cfg = json.loads(CFG.read_text(encoding="utf-8"))
    except Exception as e:
        print("配置读取失败: %s" % e, file=sys.stderr)
        return []
    out = []
    for c in cfg.get("channels", []):
        k = str(c.get("api_key", ""))
        if c.get("enabled", True) and k and not k.startswith("{{"):
            out.append(c)
    return out


def req(c, path, body=None, timeout=TIMEOUT):
    url = c["base_url"].rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(
        url,
        data=data,
        method="POST" if data is not None else "GET",
        headers={
            "Authorization": "Bearer " + c["api_key"],
            "Content-Type": "application/json",
            "Accept": "*/*",
            "User-Agent": "free-router/1.0",
        },
    )
    return urllib.request.urlopen(r, timeout=timeout)


def check():
    cs = channels()
    if not cs:
        print("没有已填 Key 的渠道；先编辑 channels.json 的 api_key")
        return 2
    print("%-16s %-38s %-8s %s" % ("渠道", "模型", "结果", "回显/报错"))
    print("-" * 100)
    ok = 0
    for c in cs:
        payload = {"model": c["model"], "messages": [{"role": "user", "content": "say OK"}],
                   "max_tokens": 8, "stream": False}
        try:
            with req(c, "/chat/completions", payload, 25) as r:
                j = json.loads(r.read().decode("utf-8", "replace"))
                txt = j.get("choices", [{}])[0].get("message", {}).get("content", "")
                print("%-16s %-38s %-8s %s" % (c["name"], c["model"], "PASS", str(txt)[:32]))
                ok += 1
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")[:80].replace("\n", " ")
            print("%-16s %-38s %-8s %s" % (c["name"], c["model"], "FAIL", "%s %s" % (e.code, msg)))
        except Exception as e:
            print("%-16s %-38s %-8s %s" % (c["name"], c["model"], "FAIL",
                                           "%s %s" % (type(e).__name__, str(e)[:70])))
    print("-" * 100)
    print("可用 %d/%d" % (ok, len(cs)))
    return 0 if ok else 1


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.split("?")[0].rstrip("/").endswith("/models"):
            cs = channels()
            data = [{"id": "free-auto", "object": "model", "owned_by": "free-router",
                     "note": "聚合 %d 个免费渠道" % len(cs)}]
            data += [{"id": c["name"], "object": "model", "owned_by": "free-router"} for c in cs]
            self._json(200, {"object": "list", "data": data})
        else:
            self._json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        p = self.path.split("?")[0].rstrip("/")
        if not p.endswith("/chat/completions"):
            return self._json(404, {"error": {"message": "not found"}})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n))
        except Exception:
            return self._json(400, {"error": {"message": "bad json"}})
        cs = channels()
        want = body.get("model", "free-auto")
        if want != "free-auto":
            picked = [c for c in cs if c["name"] == want or want.endswith("/" + c["model"])]
            cs = picked or cs
        if not cs:
            return self._json(503, {"error": {"message": "没有已配置 Key 的渠道，编辑 channels.json"}})
        errs = []
        stream = bool(body.get("stream"))
        for c in cs:
            payload = dict(body)
            payload["model"] = c["model"]
            try:
                r = req(c, "/chat/completions", payload)
                if stream:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.close_connection = True
                    self.end_headers()
                    for line in r:
                        self.wfile.write(line)
                        self.wfile.flush()
                    r.close()
                    return
                raw = r.read()
                r.close()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
            except urllib.error.HTTPError as e:
                msg = e.read().decode("utf-8", "replace")[:150].replace("\n", " ")
                errs.append("%s:%d %s" % (c["name"], e.code, msg))
            except Exception as e:
                errs.append("%s:%s %s" % (c["name"], type(e).__name__, str(e)[:90]))
        self._json(502, {"error": {"message": "全部渠道失败，按 channels.json 顺序逐个降级", "detail": errs}})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--port", type=int, default=8787)
    a = ap.parse_args()
    if a.check:
        sys.exit(check())
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print("free-router http://127.0.0.1:%d/v1  已启用 %d 个渠道" % (a.port, len(channels())), flush=True)
    srv.serve_forever()
