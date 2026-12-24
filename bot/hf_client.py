"""
hf_client.py — کلاینت ارتباط HTTP با دموی رسمی Kandinsky ImageSR 2.0 روی HuggingFace

آدرس Space: https://kandinskylab-kandinsky-imagesr-2-0-demo.hf.space  (ZeroGPU، در حال اجرا)

گام‌های هر آپ‌اسکیل:
  1) آپلود عکس:  POST /gradio_api/upload            (multipart files=@image)
  2) اجرا:        POST /gradio_api/call/v2/enhance   (JSON: source, scale, creativity, variant)
  3) دریافت نتیجه: GET  /gradio_api/call/enhance/<event_id>  (SSE)
  4) دانلود خروجی: GET  <image_url>                 (مسیر برگشتی از مرحله ۳)

نکته حیاتی: در هر سه گام (آپلود، اجرا، SSE) و همچنین هنگام دانلود image_url،
هدر «Authorization: Bearer <HF_TOKEN>» ارسال می‌شود تا مصرف از سهمیه همان اکانت
کسر شود؛ در غیر این صورت سهمیه ناشناس ۲ دقیقه‌ای اعمال می‌شود.
"""

import json
import os
import time
from typing import Optional, Tuple

import requests

# آدرس پایه دموی رسمی (قابل بازنویسی از طریق متغیر محیطی HF_DEMO_BASE)
DEMO_BASE = os.environ.get(
    "HF_DEMO_BASE", "https://kandinskylab-kandinsky-imagesr-2-0-demo.hf.space"
).rstrip("/")

# محدودیت اندازه آپلود تلگرام برای ارسال Document (۵۰MB) و دانلود (۲۰MB)
UPLOAD_TIMEOUT = 120
CALL_TIMEOUT = 30
SSE_TIMEOUT = 600  # حداکثر زمان انتظار برای تکمیل یک فراخوانی (ثانیه)

VALID_VARIANTS = ("flash", "original", "flash-taef1", "original-taef1")
VALID_SCALES = (1, 2, 4)


class HFClientError(Exception):
    """خطای عمومی کلاینت HF."""


class QuotaExceededError(HFClientError):
    """خطای اتمام/محدودیت سهمیه ZeroGPU — باعث چرخش به توکن بعدی می‌شود."""


def _is_quota_error(text: str) -> bool:
    t = (text or "").lower()
    return ("quota" in t) or ("illegal duration" in t) or ("over quota" in t)


def _is_quota_status(r) -> bool:
    """
    تشخیص خطای سهمیه فقط از روی پاسخ غیرموفق.
    توجه: پاسخ موفق (200) حتی اگر متنش کلمه‌ی quota داشته باشد، خطا محسوب نمی‌شود.
    در پاسخ‌های stream، متن را نمی‌خوانیم تا جریان SSE خراب نشود.
    """
    if r.status_code in (402, 429):
        return True
    if r.status_code == 200:
        return False
    try:
        return _is_quota_error(r.text[:500])
    except Exception:
        return False


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def upload_image(file_path: str, token: str) -> str:
    """
    آپلود عکس به Space. خروجی: مسیر gradio برگشتی مثل «/tmp/gradio/.../image.png».
    در صورت خطای سهمیه، QuotaExceededError پرتاب می‌شود.
    """
    with open(file_path, "rb") as fh:
        files = {"files": (os.path.basename(file_path), fh, "image/png")}
        r = requests.post(
            f"{DEMO_BASE}/gradio_api/upload",
            headers=_headers(token),
            files=files,
            timeout=UPLOAD_TIMEOUT,
        )
    if _is_quota_status(r):
        raise QuotaExceededError(f"upload: {r.status_code} {r.text[:200]}")
    if r.status_code != 200:
        raise HFClientError(f"upload failed: {r.status_code} {r.text[:200]}")
    data = r.json()
    # دمو لیستی از مسیرها برمی‌گرداند
    if isinstance(data, list) and data:
        return data[0]
    if isinstance(data, dict):
        return data.get("path") or data.get("files") or ""
    raise HFClientError(f"upload: پاسخ نامنتظره {data}")


def enhance_call(source_path: str, scale: int, creativity: int, variant: str, token: str) -> str:
    """
    فراخوانی enhance. خروجی: event_id.
    scale فقط ۱/۲/۴ است. variant یکی از VALID_VARIANTS.
    """
    if scale not in VALID_SCALES:
        raise HFClientError(f"scale نامعتبر: {scale}")
    if variant not in VALID_VARIANTS:
        variant = "flash"
    payload = {
        "source": source_path,
        "scale": int(scale),
        "creativity": int(creativity),
        "variant": variant,
    }
    r = requests.post(
        f"{DEMO_BASE}/gradio_api/call/v2/enhance",
        headers={**_headers(token), "Content-Type": "application/json"},
        json=payload,
        timeout=CALL_TIMEOUT,
    )
    if _is_quota_status(r):
        raise QuotaExceededError(f"enhance: {r.status_code} {r.text[:200]}")
    if r.status_code != 200:
        raise HFClientError(f"enhance failed: {r.status_code} {r.text[:200]}")
    data = r.json()
    event_id = data.get("event_id")
    if not event_id:
        raise HFClientError(f"enhance: event_id دریافت نشد: {data}")
    return event_id


def _parse_sse_line(buffer: str):
    """پردازش یک رویداد SSE کامل (event + data)."""
    event = None
    data_lines = []
    for line in buffer.split("\n"):
        line = line.strip()
        if line.startswith("event:"):
            event = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].strip())
    if not data_lines:
        return event, None
    raw = "\n".join(data_lines)
    try:
        return event, json.loads(raw)
    except json.JSONDecodeError:
        return event, {"raw": raw}


def _extract_output(data):
    """
    استخراج image_url و info از داده‌ی رویداد complete.
    Gradio معمولاً داده را به‌صورت لیست می‌فرستد؛ هر دو شکل (لیست و دیکشنری) پشتیبانی می‌شود.
    خروجی: (image_url:str|None, info:any)
    """
    def _url_of(v):
        if isinstance(v, str):
            return v
        if isinstance(v, dict):
            return v.get("url") or v.get("path") or v.get("image_url")
        return None

    image_url, info = None, None
    if isinstance(data, dict):
        out = data.get("output", data)
        if isinstance(out, list):
            return _extract_output(out)
        if isinstance(out, dict):
            image_url = _url_of(out.get("image_url")) or _url_of(out.get("image"))
            info = out.get("info")
    elif isinstance(data, list):
        for item in data:
            if image_url is None:
                cand = _url_of(item) if not isinstance(item, dict) or "url" in item or "path" in item else None
                if isinstance(item, dict) and ("image_url" in item):
                    image_url = _url_of(item.get("image_url"))
                    info = item.get("info", info)
                elif cand:
                    image_url = cand
            elif info is None and not isinstance(item, str):
                info = item
    return image_url, info


def read_result(event_id: str, token: str) -> Tuple[str, Optional[dict]]:
    """
    خواندن نتیجه از طریق SSE. خروجی: (image_url, info).
    رویدادهای «complete» حاوی خروجی هستند؛ رویداد «error» خطا پرتاب می‌کند.
    """
    url = f"{DEMO_BASE}/gradio_api/call/enhance/{event_id}"
    with requests.get(
        url, headers=_headers(token), stream=True, timeout=SSE_TIMEOUT
    ) as r:
        if _is_quota_status(r):
            raise QuotaExceededError(f"sse: {r.status_code}")
        if r.status_code != 200:
            raise HFClientError(f"sse failed: {r.status_code} {r.text[:200]}")

        buffer = ""
        for chunk in r.iter_lines(decode_unicode=True):
            if chunk is None:
                continue
            if chunk == "":
                # پایان یک رویداد SSE
                if buffer.strip():
                    event, data = _parse_sse_line(buffer)
                    if data is None:
                        buffer = ""
                        continue
                    if event == "error":
                        err = str(data)[:300]
                        if _is_quota_error(err):
                            raise QuotaExceededError(err)
                        raise HFClientError(f"error event: {err}")
                    if event == "complete" or (isinstance(data, dict) and data.get("msg") == "process_completed"):
                        image_url, info = _extract_output(data)
                        if image_url:
                            return image_url, info
                        raise HFClientError(f"complete بدون image_url: {str(data)[:300]}")
                    # رویدادهای heartbeat (generating) نادیده گرفته می‌شوند
                buffer = ""
                continue
            buffer += chunk + "\n"
    raise HFClientError("SSE زودتر از تکمیل بسته شد")


def download_image(image_url: str, token: str, dest_path: str) -> str:
    """دانلود خروجی نهایی (PNG) با ارسال هدر Bearer."""
    if image_url.startswith("/"):
        url = DEMO_BASE + image_url
    else:
        url = image_url
    r = requests.get(url, headers=_headers(token), stream=True, timeout=UPLOAD_TIMEOUT)
    if _is_quota_status(r):
        raise QuotaExceededError(f"download: {r.status_code}")
    if r.status_code != 200:
        raise HFClientError(f"download failed: {r.status_code}")
    with open(dest_path, "wb") as fh:
        for chunk in r.iter_content(8192):
            fh.write(chunk)
    return dest_path


def whoami(token: str) -> dict:
    """اعتبارسنجی توکن با فراخوانی whoami-v2."""
    r = requests.get(
        "https://huggingface.co/api/whoami-v2",
        headers=_headers(token),
        timeout=20,
    )
    if r.status_code != 200:
        raise HFClientError(f"whoami: {r.status_code} {r.text[:200]}")
    return r.json()


def quota(token: str, timeout: float = 20) -> dict:
    """
    خواندن سهمیه ZeroGPU: {base, current, resets_at, overquota_used, runs}.
    در صورت خطای سهمیه، QuotaExceededError پرتاب می‌شود.
    """
    r = requests.get(
        "https://huggingface.co/api/spaces/zero-gpu/quota",
        headers=_headers(token),
        timeout=timeout,
    )
    if _is_quota_status(r):
        raise QuotaExceededError(f"quota: {r.status_code} {r.text[:200]}")
    if r.status_code != 200:
        raise HFClientError(f"quota: {r.status_code} {r.text[:200]}")
    return r.json()


def remaining_seconds(quota_info: dict) -> int:
    """مقدار باقی‌مانده سهمیه بر حسب ثانیه (current)."""
    try:
        return int(quota_info.get("current", 0))
    except (TypeError, ValueError):
        return 0
