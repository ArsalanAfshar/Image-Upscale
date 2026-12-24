"""
heartbeat.py — ابزار نگه‌داشتن سرویس بیدار (Alive) از بیرون

این اسکریپت یک GET ساده به نشانی /counter می‌زند تا کانتینر Space به خواب نرود
(ساعت ۴۸ ساعته خواب HF با هر درخواست ورودی ریست می‌شود).

روش اجرا:
    python -m bot.heartbeat --url https://<space>.hf.space/counter

در محیط تولید، این کار را یک زمان‌بند خارجی رایگان انجام می‌دهد:
  • Cloudflare Worker (پوشه heartbeat/ با Cron Trigger)
  • UptimeRobot یا cron-job.org (هر ۱۰–۱۵ دقیقه)
"""

import argparse
import sys

import requests


def ping(url: str, timeout: float = 15) -> int:
    """یک درخواست GET به url می‌زند. خروجی: کد وضعیت HTTP (یا -1 در صورت خطا)."""
    try:
        r = requests.get(url, timeout=timeout)
        return r.status_code
    except Exception as e:
        print(f"[heartbeat] خطا در تماس با {url}: {e}", file=sys.stderr)
        return -1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Heartbeat پینگ‌کننده برای Space")
    parser.add_argument("--url", required=True, help="نشانی کامل /counter مثلاً https://x.hf.space/counter")
    parser.add_argument("--timeout", type=float, default=15)
    args = parser.parse_args(argv)

    code = ping(args.url, args.timeout)
    if code == 200:
        print(f"[heartbeat] OK ({code}) -> {args.url}")
        return 0
    print(f"[heartbeat] پاسخ غیرمنتظره ({code}) -> {args.url}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
