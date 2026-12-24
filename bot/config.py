"""
config.py — خواندن تنظیمات از متغیرهای محیطی (Space Secrets / .env).

در HF Space، این مقادیر از بخش «Settings → Secrets» خوانده می‌شوند.
در محیط توسعه محلی می‌توانید فایل .env را با python-dotenv بارگذاری کنید.
"""

import os


def env(name: str, default=None):
    """خواندن یک متغیر محیطی (مقدار پیش‌فرض در صورت عدم وجود)."""
    return os.environ.get(name, default)


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def env_bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


# ——— تنظیمات اصلی ———
BOT_TOKEN = env("BOT_TOKEN")                     # توکن ربات تلگرام (@BotFather)
ADMIN_SECRET = env("ADMIN_SECRET")               # رمز عبور ادمین برای مدیریت توکن‌ها
TOKEN_ENCRYPTION_KEY = env("TOKEN_ENCRYPTION_KEY")  # کلید مستر رمزنگاری توکن‌ها

# ——— ذخیره‌گاه پایدار توکن‌ها ———
# مسیر پیش‌فرض: یک Dataset خصوصی HF (توصیه‌شده). جایگزین: مخزن گیت‌هاب.
STORE_HF_TOKEN = env("STORE_HF_TOKEN")           # توکن با دسترسی write به Dataset
STORE_DATASET = env("STORE_DATASET")             # مثال: "username/upscale-tokens"
# جایگزین اختیاری (گیت‌هاب):
GITHUB_TOKEN = env("GITHUB_TOKEN")
GITHUB_REPO = env("GITHUB_REPO")                 # مثال: "user/Image-Upscale"
GITHUB_PATH = env("GITHUB_PATH", "tokens.enc.json")

# ——— تنظیمات اختیاری MTProto / Userbot ———
TG_API_ID = env("TG_API_ID")
TG_API_HASH = env("TG_API_HASH")
TG_SESSION = env("TG_SESSION")
TELEGRAM_MODE = env("TELEGRAM_MODE", "bot")      # "bot" یا "user"

# ——— تنظیمات عمومی ———
HF_SPACE_URL = env("HF_SPACE_URL", "")           # مثال: https://user-space.hf.space
PORT = env_int("PORT", 7860)
LOG_LEVEL = env("LOG_LEVEL", "INFO")
