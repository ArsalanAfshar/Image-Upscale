"""
app.py — نقطه ورود اصلی روی HuggingFace Space (ZeroGPU / Gradio SDK)

چه می‌کند:
  • یک رابط Gradio سبک (راهنما + ثانیه‌شمار زنده) در مسیر اصی («/») ارائه می‌دهد.
  • یک صفحه ساده «/counter» با ثانیه‌شمار JS زنده دارد که Heartbeat خارجی آن را پینگ می‌کند
    تا کانتینر به خواب نرود (۲۴/۷).
  • ربات تلگرام را در یک نخ پس‌زمینه با long-polling اجرا می‌کند.

نکته: از @spaces.GPU استفاده نمی‌کنیم (ربات CPU-only است؛ پردازش روی Space رسمی مدل انجام می‌شود).
"""

import os
import threading
import time
from typing import Optional

import gradio as gr

import spaces  # پکیج ZeroGPU (در requirements.txt است)


@spaces.GPU
def _zerogpu_placeholder():
    """
    فقط برای سازگاری با ZeroGPU: پلتفرم وجود حداقل یک تابع با @spaces.GPU را
    هنگام startup بررسی می‌کند. این تابع هرگز صدا زده نمی‌شود و GPU یا سهمیه مصرف نمی‌کند.
    پردازش واقعی روی Space رسمی Kandinsky انجام می‌شود.
    """
    return None
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

import bot.config as cfg

# زمان شروع فرآیند — مبنای ثانیه‌شمار (با هر راه‌اندازی/خواب کانتینر ریست می‌شود)
START_TS = time.time()


# ——————————————————— صفحه ثانیه‌شمار زنده (/counter) ———————————————————
def _counter_html() -> str:
    start_ms = int(START_TS * 1000)
    return f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Upscale Bot — Counter</title>
  <style>
    body {{ font-family: system-ui, sans-serif; background:#0b1020; color:#e6edf3;
           display:flex; align-items:center; justify-content:center; height:100vh; margin:0; }}
    .box {{ text-align:center; }}
    .num {{ font-size:72px; font-weight:700; font-variant-numeric:tabular-nums;
            letter-spacing:2px; color:#58a6ff; }}
    .lbl {{ opacity:.7; margin-top:8px; }}
  </style>
</head>
<body>
  <div class="box">
    <div class="num" id="c">0</div>
    <div class="lbl">ثانیه از آخرین راه‌اندازی سرویس (زنده)</div>
  </div>
  <script>
    // start_ts روی سرور (هنگام اجرا) ذخیره شده؛ تایمر کاملاً سمت کلاینت و بدون اعشار است
    const start = {start_ms};
    function tick() {{
      const s = Math.floor((Date.now() - start) / 1000);
      document.getElementById('c').textContent = s;
    }}
    tick();
    setInterval(tick, 1000);
  </script>
</body>
</html>"""


# ——————————————————— رابط Gradio ———————————————————
def build_demo():
    with gr.Blocks(title="ربات آپ‌اسکیل تصویر ۱k→۸k") as demo:
        gr.Markdown(
            """
            # 🤖 ربات آپ‌اسکیل تصویر ۱k→۸k (Kandinsky ImageSR 2.0)
            این صفحه فقط راهنما است؛ ربات از طریق **تلگرام** کار می‌کند.

            - عکس را به صورت **Document** (فایل) به ربات تلگرام بفرستید.
            - خروجی به صورت **JPG** (با کیفیت بالا) به شما بازگردانده می‌شود.
            - مدیریت نامحدود توکن‌های HF و مسیریابی هوشمند سهمیه از داخل ربات انجام می‌شود.

            ### دستورات اصلی
            `/start` · `/addtoken` · `/addtokens` · `/tokens` · `/status`
            `/creativity` · `/variant` · `/target` · `/counter`

            هزینه کل پروژه: **صفر** (Space رایگان ZeroGPU + Bot API رسمی + Heartbeat رایگان).
            """
        )
        gr.HTML(_counter_html())
    return demo


# ——————————————————— ساخت اپلیکیشن FastAPI ———————————————————
app = FastAPI()


@app.get("/healthz")
def healthz():
    return {"status": "ok", "uptime": int(time.time() - START_TS)}


@app.get("/counter")
def counter():
    return HTMLResponse(_counter_html())


# نصب Gradio روی مسیر اصی (بعد از مسیرهای بالا تا تداخلی نداشته باشند)
demo = build_demo()
app = gr.mount_gradio_app(app, demo, path="/")


# ——————————————————— راه‌اندازی ربات در نخ پس‌زمینه ———————————————————
def _start_bot():
    import bot.telegram as telegram_bot
    try:
        telegram_bot.run()
    except Exception as e:
        import logging
        logging.getLogger("bot").exception(f"ربات متوقف شد: {e}")


_bot_thread = threading.Thread(target=_start_bot, daemon=True)
_bot_thread.start()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=cfg.PORT)
