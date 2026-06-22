"""
Python ReAct Agent HTTP 服务。

启动方式：
    python react_server.py
    python react_server.py --port 8002
    python react_server.py --self-test --text "明天牙疼挂口腔科"

端点：
    GET  /health           → {"status": "ok"}
    POST /react-agent/chat → AgentChatResponse JSON
"""
from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from hospital_nlu.react_agent import ReactAgent, reset_stats, get_stats  # noqa: E402
from hospital_nlu.report_parser import analyze_report  # noqa: E402


agent = ReactAgent(llm_enabled=True)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json({"status": "ok"})
            return
        if self.path == "/react-agent/stats":
            self._send_json(get_stats())
            return
        self._send_json({"error": "not_found"}, status=404)

    def do_POST(self) -> None:
        if self.path == "/react-agent/chat":
            self._handle_chat()
            return
        if self.path == "/report/analyze":
            self._handle_report()
            return
        if self.path == "/react-agent/reset":
            reset_stats()
            self._send_json({"status": "reset"})
            return
        self._send_json({"error": "not_found"}, status=404)

    def _handle_chat(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                body = raw.decode("utf-8")
            except UnicodeDecodeError:
                body = raw.decode("gbk")
            payload = json.loads(body) if body else {}
            message = str(payload.get("message", "")).strip()
            session_id = str(payload.get("sessionId", ""))
            context = payload.get("context") if isinstance(payload.get("context"), dict) else None
            if not message:
                self._send_json({"error": "message is required"}, status=400)
                return
            result = agent.chat(message, session_id, context)
            print(f"[react] message={message[:60]}... state={result.get('state')} "
                  f"tools={len(result.get('toolLogs', []))} "
                  f"latency={result.get('_latencyMs')}ms")
            self._send_json(result)
        except json.JSONDecodeError:
            self._send_json({"error": "invalid_json"}, status=400)

    def _handle_report(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                body = raw.decode("utf-8")
            except UnicodeDecodeError:
                body = raw.decode("gbk")
            payload = json.loads(body) if body else {}
            image_base64 = str(payload.get("image", "")).strip()
            if not image_base64:
                self._send_json({"error": "image is required (base64)"}, status=400)
                return
            print(f"[report] analyzing image, size={len(image_base64)} chars")
            result = analyze_report(image_base64)
            print(f"[report] success={result.get('success')} indicators={len(result.get('indicators',[]))} "
                  f"abnormal={result.get('abnormalCount')} latency={result.get('_latencyMs')}ms")
            self._send_json(result)
        except json.JSONDecodeError:
            self._send_json({"error": "invalid_json"}, status=400)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> None:
    args = parse_args()
    if args.self_test:
        result = agent.chat(args.text, "test-session")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print(f"\nStats: {json.dumps(get_stats(), ensure_ascii=False)}")
        return

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"ReAct Agent serving at http://{args.host}:{args.port}")
    print(f"  POST /react-agent/chat")
    print(f"  GET  /health")
    server.serve_forever()


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Python ReAct Agent HTTP Server")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8002)
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--text", default="明天牙疼挂口腔科")
    return p.parse_args()


if __name__ == "__main__":
    main()
