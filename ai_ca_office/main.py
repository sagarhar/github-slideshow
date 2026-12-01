"""AI CA Office — start everything.

    python main.py            # normal (config.yaml)
    python main.py --demo     # Tally ke bina demo mode (fake ledgers)
    python main.py --port 8080
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core import config as config_mod  # noqa: E402
from core.config import cfg  # noqa: E402
from core.db import init_db  # noqa: E402


def lan_ip() -> str:
    """LAN IP via UDP socket trick (no packet is actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def banner(host: str, port: int, demo: bool) -> None:
    ip = lan_ip()
    pin = str(cfg("app.app_pin", ""))
    print("=" * 62)
    print("  🧾 AI CA Office chal raha hai" + ("  [DEMO MODE — Tally off]" if demo else ""))
    print(f"  Laptop par:      http://localhost:{port}")
    if host in ("0.0.0.0", "::") and ip != "127.0.0.1":
        print(f"  Phone (same WiFi): http://{ip}:{port}")
    print("  App install: Chrome/Edge -> menu -> 'Install app' / phone par 'Add to Home screen'")
    print("  QR: phone camera se upar wala LAN URL kholne ke liye koi bhi QR generator use karein")
    if pin in ("", "1234"):
        print("  ⚠️  PIN default hai (1234) — config.yaml mein app.app_pin badlein")
    if not cfg("tally.enabled", False):
        print("  ℹ️  Tally demo mode — asli Tally ke liye tally.enabled: true + Tally Prime port 9000 ON")
    if cfg("whatsapp.enabled", False):
        print(f"  WhatsApp webhook: https://<your-tunnel>/webhook/whatsapp  (verify token config mein)")
    else:
        print("  WhatsApp off — config.yaml mein whatsapp.enabled + Cloud API keys daalein")
    print("  Phone se bahar se kholna / WhatsApp webhook: cloudflared tunnel --url http://localhost:%d" % port)
    keys = cfg("ai.keys", {}) or {}
    if not any(keys.values()):
        print("  ℹ️  Koi AI key nahi — rule-based fallback chalega (config.yaml -> ai.keys)")
    print("  Band karne ke liye: Ctrl+C")
    print("=" * 62, flush=True)


async def run(host: str, port: int) -> None:
    import uvicorn

    from core import scheduler
    from server import app

    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="info"))
    stop = asyncio.Event()
    tasks = [asyncio.create_task(scheduler.run_forever(stop), name="scheduler")]
    if cfg("telegram.enabled", False):
        from channels import telegram
        tasks.append(asyncio.create_task(telegram.run_polling(stop), name="telegram"))
    try:
        await server.serve()
    finally:
        stop.set()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows console + emojis
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="AI CA Office server")
    ap.add_argument("--demo", action="store_true", help="Tally ke bina demo mode")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--host", default=None)
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    conf = config_mod.load_config()
    if args.demo:
        os.environ["AICA_DEMO"] = "1"   # server re-applies after settings reload
        conf.setdefault("tally", {})["enabled"] = False
        config_mod.set_config(conf)
    host = args.host or str(cfg("app.host", "0.0.0.0"))
    port = int(args.port or cfg("app.port", 8000))
    init_db()
    banner(host, port, demo=not cfg("tally.enabled", False))
    try:
        asyncio.run(run(host, port))
    except KeyboardInterrupt:
        print("Band ho gaya. 🙏")


if __name__ == "__main__":
    main()
