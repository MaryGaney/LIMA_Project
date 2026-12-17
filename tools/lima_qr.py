#!/usr/bin/env python3
"""
Make printable QR codes for the LIMA web page (posters and table signs).

    python tools/lima_qr.py --address 10.12.34.56     # robot on a shared network (e.g. IU Guest)
    python tools/lima_qr.py --hotspot --name gigi-198 # robot's own Wi-Fi hotspot (fixed address)

Writes into data/lima_qr/ (git-ignored):
    student.png / .svg   opens http://<address>:5080/student (students type with LIMA)
    staff.png / .svg     opens http://<address>:5080/login   (Peer Mentors and staff)
    wifi.png / .svg      joins the robot's hotspot (with --hotspot only)
    sheet.html           all codes with their addresses, ready to print

On a shared network the robot's address comes from the network and can change after a
restart, so check the address in the Gigi app's LIMA tab (or the robot's Wi-Fi status)
and print new codes when it changes. The hotspot always uses 10.42.0.1, so its codes can
be printed once.
"""

from __future__ import annotations

import argparse
import html
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "lima_qr"
HOTSPOT_ADDRESS = "10.42.0.1"  # gigi.core.remote_access.DEFAULT_HOTSPOT_IP
HOTSPOT_PASSWORD = "gigi198420"  # gigi.core.remote_access.DEFAULT_HOTSPOT_PASSWORD


def page_urls(address: str, port: int = 5080) -> dict[str, str]:
    host = address.strip().removeprefix("http://").removeprefix("https://").split("/")[0]
    base = f"http://{host}" if ":" in host else f"http://{host}:{port}"
    return {"student": f"{base}/student", "staff": f"{base}/login"}


def wifi_payload(ssid: str, password: str) -> str:
    """The standard Wi-Fi QR format phone cameras understand (WPA/WPA2)."""
    def esc(value: str) -> str:
        for ch in "\\;,:\"":
            value = value.replace(ch, "\\" + ch)
        return value
    return f"WIFI:T:WPA;S:{esc(ssid)};P:{esc(password)};;"


def make_codes(urls: dict[str, str], wifi: tuple[str, str] | None, out_dir: Path = OUT_DIR) -> list[Path]:
    import segno

    out_dir.mkdir(parents=True, exist_ok=True)
    items = [("student", "Students: chat with LIMA", urls["student"]),
             ("staff", "Peer Mentors and staff: log in", urls["staff"])]
    if wifi:
        items.insert(0, ("wifi", f"1. Join LIMA's Wi-Fi ({wifi[0]})", wifi_payload(*wifi)))
        items[1] = ("student", "2. Students: chat with LIMA", urls["student"])
    written, cards = [], []
    for key, label, payload in items:
        qr = segno.make(payload, error="m")
        for ext in ("png", "svg"):
            path = out_dir / f"{key}.{ext}"
            qr.save(str(path), scale=12, border=2)
            written.append(path)
        shown = f"Wi-Fi: {wifi[0]}<br>Password: {html.escape(wifi[1])}" if key == "wifi" else html.escape(payload)
        cards.append(f'<div class="card"><h2>{html.escape(label)}</h2><img src="{key}.svg" alt="QR code">'
                     f'<p>{shown}</p></div>')
    sheet = out_dir / "sheet.html"
    sheet.write_text(
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>LIMA QR codes</title><style>"
        "body{font-family:system-ui,sans-serif;display:flex;flex-wrap:wrap;gap:24px;padding:24px}"
        ".card{border:2px solid #223;border-radius:16px;padding:16px;text-align:center;width:300px}"
        "img{width:260px;height:260px}p{font-size:15px;word-break:break-all}</style></head><body>"
        + "".join(cards) + "</body></html>", encoding="utf-8")
    written.append(sheet)
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--address", help="The robot's address on the shared network, e.g. 10.12.34.56")
    where.add_argument("--hotspot", action="store_true", help=f"The robot's own hotspot ({HOTSPOT_ADDRESS})")
    ap.add_argument("--name", default="gigi-198", help="Robot name; the hotspot's Wi-Fi name (default gigi-198)")
    ap.add_argument("--wifi-password", default=HOTSPOT_PASSWORD, help="Hotspot password")
    ap.add_argument("--port", type=int, default=5080)
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    args = ap.parse_args(argv)

    urls = page_urls(HOTSPOT_ADDRESS if args.hotspot else args.address, args.port)
    files = make_codes(urls, (args.name, args.wifi_password) if args.hotspot else None, args.out)
    print(f"Student page: {urls['student']}\nStaff login:  {urls['staff']}")
    print(f"Wrote {len(files)} files to {args.out} (open sheet.html to print)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
