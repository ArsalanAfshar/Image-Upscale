"""
telegram.py — لایه تلگرام ربات آپ‌اسکیل تصویر

ویژگی‌ها:
  • حالت پیش‌فرض (مطابق ToS): Bot API رسمی با aiogram و long-polling در یک نخ پس‌زمینه.
  • حالت اختیاری MTProto (Userbot) با Telethon — فقط در صورت تنظیم TG_API_ID/API_HASH/SESSION
    و TELEGRAM_MODE=user فعال می‌شود (تا ۲GB آپلود). توجه: اتوماسیون اکانت کاربری طبق ToS
    تلگرام ممنوع است و ریسک محدودیت دارد — در README توضیح داده شده.
  • مدیریت نامحدود توکن HF از داخل خود ربات (مسیریاب هوشمند سهمیه).
  • خروجی همیشه به صورت PNG→JPG (quality=90) و ارسال با sendDocument (بدون فشرده‌سازی تلگرام).

هسته‌ی منطق (handle_command / process_image) از کتابخانه‌های تلگرام مستقل است تا هم با
aiogram و هم با Telethon قابل استفاده باشد و هم قابل تست باشد.
"""

import asyncio
import os
import time
from typing import Awaitable, Callable, Optional

import bot.config as cfg
import bot.planner as planner
import bot.hf_client as hf
from bot.hf_client import HFClientError, QuotaExceededError
from bot.router import NoQuotaError, TokenRouter
from bot.token_store import TokenStore

# ——————————————————— وضعیت سراسری در حافظه ———————————————————
STORE: Optional[TokenStore] = None
ROUTER: Optional[TokenRouter] = None

# تنظیمات پیش‌فرض هر کاربر (در حافظه؛ روی Space موقت است)
DEFAULT_SETTINGS = {"creativity": 4, "variant": "flash", "target": 8192}
VALID_TARGETS = (8192, 4096, 2048)

user_settings: dict = {}          # user_id -> dict
pending_addtokens: dict = {}       # user_id -> True (در انتظار دریافت چند توکن)

PROCESS_START = time.time()       # زمان شروع فرآیند (برای ثانیه‌شمار /counter و /status)

# محدودیت همزمانی کارها (endpoints enhance دارای concurrency_limit=1 است)
MAX_CONCURRENT_JOBS = cfg.env_int("MAX_CONCURRENT_JOBS", 1)
JOB_SEM = asyncio.Semaphore(max(1, MAX_CONCURRENT_JOBS))

ProgressCB = Callable[[str], Awaitable[None]]


# ——————————————————— راه‌اندازی مخزن توکن ———————————————————
def _ensure_store() -> TokenStore:
    global STORE, ROUTER
    if STORE is None:
        STORE = TokenStore()
        ROUTER = TokenRouter(STORE)
    return STORE


def is_admin(user_id: int) -> bool:
    # بدون ADMIN_SECRET هیچ‌کس ادمین نیست (امنیت پیش‌فرض)
    if not cfg.ADMIN_SECRET:
        return False
    # فهرست ادمین‌ها در Dataset رمزنگاری‌شده ذخیره می‌شود تا بعد از restart حفظ شود
    try:
        return _ensure_store().is_admin_id(user_id)
    except Exception:
        return False


# ——————————————————— توابع کمکی ———————————————————
def _settings(user_id: int) -> dict:
    if user_id not in user_settings:
        user_settings[user_id] = dict(DEFAULT_SETTINGS)
    return user_settings[user_id]


def convert_to_jpg(png_path: str) -> str:
    """تبدیل PNG (خروجی مدل) به JPG با کیفیت بالا و بدون زیرنمونه‌برداری رنگ."""
    from PIL import Image
    base = os.path.splitext(png_path)[0]
    out_path = base + ".jpg"
    with Image.open(png_path) as im:
        if im.mode in ("RGBA", "P", "LA"):
            im = im.convert("RGB")
        im.save(out_path, "JPEG", quality=90, optimize=True, subsampling=0)
    return out_path


async def _validate_token(token: str) -> tuple:
    """اعتبارسنجی توکن با whoami و خواندن سهمیه. خروجی: (ok, message)."""
    try:
        info = await asyncio.to_thread(hf.whoami, token)
        name = info.get("name") or info.get("id") or "?"
    except HFClientError as e:
        return False, f"توکن نامعتبر یا خطای شبکه: {str(e)[:120]}"
    try:
        q = await asyncio.to_thread(hf.quota, token, 15)
        rem = hf.remaining_seconds(q)
        return True, f"معتبر (حساب: {name}) — سهمیه باقی‌مانده: {rem}s"
    except QuotaExceededError:
        return True, f"معتبر (حساب: {name}) — اما سهمیه فعلاً پر است"
    except HFClientError:
        # توکن معتبر است ولی خواندن سهمیه ممکن است به دسترسی نیاز داشته باشد
        return True, f"معتبر (حساب: {name}) — سهمیه خوانده نشد (احتمالاً مجوز کافی نیست)"


# ——————————————————— هسته پردازش تصویر ———————————————————
async def _enhance_step(current_path: str, factor: int, settings: dict, need: int) -> dict:
    """
    یک گام آپ‌اسکیل با انتخاب هوشمند اکانت بر اساس سقف رزرو «need».
    خروجی: dict با کلیدهای path, token_index, reserved, used (مصرف واقعی یا None).
    خطای سهمیه‌ی یک اکانت فقط برای همین گام آن اکانت را کنار می‌گذارد.
    """
    store = _ensure_store()
    excluded: set = set()
    max_attempts = max(1, store.count())
    last_err = "ناشناخته"
    for attempt in range(1, max_attempts + 1):
        # NoQuotaError بی‌درنگ بالا می‌آید و درخواست بی‌فایده فرستاده نمی‌شود
        token, idx, rem_before = await ROUTER.pick_for_step(need, exclude=excluded)
        try:
            src = await asyncio.to_thread(hf.upload_image, current_path, token)
            ev = await asyncio.to_thread(
                hf.enhance_call, src, factor, settings["creativity"], settings["variant"], token
            )
            url, _info = await asyncio.to_thread(hf.read_result, ev, token)
            out_p = current_path.rsplit(".", 1)[0] + f".step{attempt}.png"
            await asyncio.to_thread(hf.download_image, url, token, out_p)
        except QuotaExceededError as e:
            excluded.add(idx)
            last_err = str(e)
            continue
        except HFClientError as e:
            excluded.add(idx)
            last_err = str(e)
            continue
        rem_after = await ROUTER.remaining_of(token)
        used = (rem_before - rem_after) if rem_after >= 0 else None
        return {"path": out_p, "token_index": idx, "reserved": need, "used": used}
    raise HFClientError(f"تمام تلاش‌ها با خطا مواجه شدند (آخرین خطا: {last_err[:120]})")


async def process_image(
    user_id: int, file_path: str, progress: Optional[ProgressCB] = None
) -> str:
    """
    آپ‌اسکیل کامل یک تصویر و برگرداندن مسیر فایل JPG نهایی.
    progress: تابع نگاشت متن برای به‌روزرسانی وضعیت.
    """
    if progress is None:
        progress = lambda _t: asyncio.sleep(0)

    settings = _settings(user_id)
    target = settings["target"]

    from PIL import Image
    with Image.open(file_path) as im:
        w, h = im.size

    # تعیین خودکار: اندازه‌ی ورودی → کم‌هزینه‌ترین برنامه (شامل کوچک‌کردن میانی در صورت نیاز)
    ops, cost, final = planner.plan_ops(w, h, target)

    if not ops:
        await progress(
            f"تصویر ورودی ({w}×{h}) از هدف ({target}px) بزرگ‌تر یا مساوی است؛ "
            f"بدون آپ‌اسکیل به JPG تبدیل می‌شود."
        )
        return convert_to_jpg(file_path)

    lines = [f"تصویر ورودی: {w}×{h}", f"برنامه تا هدف {target}px (خروجی نهایی {final[0]}×{final[1]}):"]
    cw, ch = w, h
    up_count = 0
    for kind, val in ops:
        if kind == "up":
            up_count += 1
            ow, oh = cw * val, ch * val
            lines.append(f"  • آپ‌اسکیل ×{val}: {cw}×{ch} → {ow}×{oh}")
            cw, ch = ow, oh
        else:
            lines.append(f"  • کوچک‌کردن میانی به {val[0]}×{val[1]} (سقف ورودی دمو)")
            cw, ch = val
    lines.append(f"مجموع رزرو سهمیه: {cost} ثانیه GPU. شروع…")
    await progress("\n".join(lines))

    current = file_path
    done_up = 0
    cw, ch = w, h
    for kind, val in ops:
        if kind == "resize":
            await progress(f"کوچک‌کردن میانی به {val[0]}×{val[1]} …")
            current = await asyncio.to_thread(_resize_file, current, val)
            cw, ch = val
        else:
            done_up += 1
            need = planner.step_duration(cw, ch, val)
            await progress(f"گام {done_up}/{up_count}: ×{val} (رزرو {need}s) — انتخاب اکانت …")
            res = await _enhance_step(current, val, settings, need)
            current = res["path"]
            used = "نامشخص" if res["used"] is None else f"{res['used']}s"
            await progress(
                f"گام {done_up}/{up_count} انجام شد: رزرو {res['reserved']}s، "
                f"مصرف واقعی {used}، اکانت #{res['token_index']}"
            )
            cw, ch = cw * val, ch * val

    await progress("تبدیل خروجی نهایی به JPG (quality=90) …")
    return convert_to_jpg(current)


def _resize_file(path: str, size: tuple) -> str:
    """کوچک‌کردن PNG به ابعاد مشخص و برگرداندن مسیر فایل جدید."""
    from PIL import Image
    out = os.path.splitext(path)[0] + f".r{size[0]}x{size[1]}.png"
    with Image.open(path) as im:
        im = im.convert("RGB").resize(size, Image.LANCZOS)
        im.save(out, "PNG")
    return out


# ——————————————————— هسته دستورات ———————————————————
HELP_TEXT = (
    "\u200fسلام! 👋\n"
    "\u200fعکس خود را بفرستید تا کیفیتش تا ۸K ارتقا پیدا کند.\n"
    "\u200fخروجی به‌صورت فایل JPG برای شما ارسال می‌شود."
)

HELP_TEXT_ADMIN = HELP_TEXT + "\n\n" + "\n".join(
    "\u200f" + line for line in [
        "بخش مدیریت:",
        "/tokens  لیست توکن‌ها و سهمیه",
        "/addtoken <توکن>  افزودن یک توکن",
        "/addtokens  افزودن چند توکن (هر خط یکی)",
        "/deltoken <شماره>  حذف توکن",
        "/status  وضعیت سرویس",
        "/counter  ثانیه‌شمار سرویس",
        "/creativity <0-8>  میزان خلاقیت",
        "/variant <نام>  حالت مدل",
        "/target <8192|4096|2048>  هدف",
    ]
)

USER_COMMANDS = [("start", "شروع"), ("help", "راهنما")]
ADMIN_COMMANDS = USER_COMMANDS + [
    ("tokens", "لیست توکن‌ها و سهمیه"),
    ("addtoken", "افزودن توکن"),
    ("addtokens", "افزودن چند توکن"),
    ("deltoken", "حذف توکن"),
    ("status", "وضعیت سرویس"),
    ("counter", "ثانیه‌شمار سرویس"),
    ("creativity", "تنظیم خلاقیت"),
    ("variant", "تنظیم حالت"),
    ("target", "تنظیم هدف"),
    ("admin", "ورود ادمین"),
]
ADMIN_ONLY_CMDS = {"addtoken", "addtokens", "tokens", "deltoken", "status",
                   "counter", "creativity", "variant", "target"}


async def handle_command(text: str, user_id: int, reply_text: Optional[str] = None) -> str:
    """پردازش یک دستور و برگرداندن متن پاسخ. reply_text: متن پیامی که به آن پاسخ داده شده."""
    text = (text or "").strip()
    if not text:
        return HELP_TEXT_ADMIN if is_admin(user_id) else HELP_TEXT

    # حالت در انتظار دریافت چند توکن (پس از /addtokens بدون آرگومان)
    # دستورات (شروع‌شده با /) همیشه اولویت دارند و حالت انتظار را پاک می‌کنند.
    if user_id in pending_addtokens:
        if text.startswith("/"):
            pending_addtokens.pop(user_id, None)
        else:
            if text.lower() in ("/cancel", "cancel", "لغو"):
                pending_addtokens.pop(user_id, None)
                return "افزودن توکن لغو شد."
            return await _do_addtokens(text, user_id, clear_pending=True)

    parts = text.split()
    cmd = parts[0].lstrip("/").lower()
    args = text[len(parts[0]):].strip() if len(parts) > 1 else ""

    if cmd in ("start", "help"):
        return HELP_TEXT_ADMIN if is_admin(user_id) else HELP_TEXT

    if cmd == "admin":
        if not cfg.ADMIN_SECRET:
            return "این قابلیت فعال نیست."
        if args.strip() == cfg.ADMIN_SECRET:
            try:
                _ensure_store().add_admin(user_id)
            except Exception as e:
                return f"خطا در ذخیره‌ی دسترسی: {str(e)[:160]}"
            return "✅ دسترسی مدیریت فعال شد.\n\n" + HELP_TEXT_ADMIN
        return "رمز نادرست است."

    # دستورات مدیریتی: برای غیرادمین اصلاً پاسخ جداگانه داده نمی‌شود
    if cmd in ADMIN_ONLY_CMDS and not is_admin(user_id):
        return HELP_TEXT

    if cmd == "counter":  # فقط ادمین
        base = cfg.HF_SPACE_URL or "(آدرس Space در HF_SPACE_URL تنظیم نشده)"
        up = int(time.time() - PROCESS_START)
        return (
            f"⏱ ثانیه‌شمار سرویس: {up} ثانیه از آخرین راه‌اندازی.\n"
            f"🔗 صفحه زنده: {base}/counter\n"
            f"(برای ۲۴/۷ ماندن، یک Heartbeat خارجی هر ۱۰–۱۵ دقیقه به /counter درخواست بزند.)"
        )

    if cmd == "status":
        s = _settings(user_id)
        try:
            store = _ensure_store()
            n = store.count()
            ranked = await ROUTER.rank_tokens() if n else []
            best = ranked[0][1] if ranked else 0
        except Exception as e:
            n, best = 0, 0
        up = int(time.time() - PROCESS_START)
        return (
            f"📊 وضعیت:\n"
            f"• توکن‌های فعال: {n}\n"
            f"• بیشترین سهمیه باقی‌مانده: {best}s\n"
            f"• هدف: {s['target']}px  • creativity: {s['creativity']}  • variant: {s['variant']}\n"
            f"• زمان فعال بودن سرویس: {up}s"
        )

    if cmd == "creativity":
        try:
            v = int(args)
        except ValueError:
            return "مقدار creativity باید عدد صحیح بین ۰ تا ۸ باشد."
        if not (0 <= v <= 8):
            return "creativity فقط بین ۰ تا ۸ مجاز است."
        _settings(user_id)["creativity"] = v
        return f"✅ creativity روی {v} تنظیم شد."

    if cmd == "variant":
        v = args.strip().lower()
        if v not in hf.VALID_VARIANTS:
            return "variant معتبر نیست. یکی از: " + ", ".join(hf.VALID_VARIANTS)
        _settings(user_id)["variant"] = v
        return f"✅ variant روی «{v}» تنظیم شد."

    if cmd == "target":
        try:
            t = int(args)
        except ValueError:
            return "target باید یکی از ۸۱۹۲، ۴۰۹۶ یا ۲۰۴۸ باشد."
        if t not in VALID_TARGETS:
            return "target فقط یکی از ۸۱۹۲، ۴۰۹۶ یا ۲۰۴۸ مجاز است."
        _settings(user_id)["target"] = t
        return f"✅ هدف ضلع بلند روی {t}px تنظیم شد."

    # دستورات مدیریتی (نیاز به ادمین)
    if cmd in ("addtoken", "addtokens", "tokens", "deltoken"):
        if not is_admin(user_id):
            return "❌ دسترسی مدیریت توکن ندارید. ادمین باید ابتدا /admin <رمز> را بزند."
        try:
            _ensure_store()
        except Exception as e:
            return f"❌ خطا در دسترسی به مخزن توکن: {str(e)[:160]}"

        if cmd == "addtoken":
            return await _do_addtoken(args.strip(), user_id)
        if cmd == "addtokens":
            content = args.strip()
            if not content and reply_text:
                content = reply_text.strip()
            if not content:
                pending_addtokens[user_id] = True
                return "لطفاً توکن‌ها را (هر خط یک توکن) بفرستید، یا /cancel را بزنید."
            return await _do_addtokens(content, user_id)
        if cmd == "tokens":
            return await _do_tokens()
        if cmd == "deltoken":
            return _do_deltoken(args.strip())

    return HELP_TEXT


async def _do_addtoken(token: str, user_id: int) -> str:
    token = (token or "").strip()
    if not token:
        return "استفاده: /addtoken <توکن_HF>"
    ok, msg = await _validate_token(token)
    if not ok:
        return f"❌ {msg}"
    added = STORE.add(token)
    if added:
        return f"✅ توکن افزوده شد. {msg}\nتعداد کل توکن‌ها: {STORE.count()}"
    return "⚠️ این توکن قبلاً اضافه شده است (تکراری)."


async def _do_addtokens(content: str, user_id: int, clear_pending: bool = False) -> str:
    if clear_pending:
        pending_addtokens.pop(user_id, None)
    lines = [t.strip() for t in content.replace(",", "\n").splitlines() if t.strip()]
    # فقط خطوطی که شبیه توکن HF هستند پذیرفته می‌شوند (hf_ + حداقل ۲۰ کاراکتر)
    tokens = [t for t in lines if t.startswith("hf_") and len(t) >= 20 and " " not in t]
    rejected = len(lines) - len(tokens)
    if not tokens:
        return (
            "هیچ توکن معتبری یافت نشد. هر توکن باید با hf_ شروع شود و در یک خط جدا باشد.\n"
            f"خطوط رد‌شده: {rejected}"
        )
    added, skipped = STORE.add_many(tokens)
    return (
        f"✅ {added} توکن افزوده شد، {skipped} تکراری نادیده گرفته شد، "
        f"{rejected} خط به‌خاطر فرمت نامعتبر رد شد."
        f"\nتوجه: توکن‌ها در این مرحله اعتبارسنجی نمی‌شوند؛ با /tokens بررسی کنید."
        f"\nتعداد کل توکن‌ها: {STORE.count()}"
    )


async def _do_tokens() -> str:
    view = STORE.indexed_view()
    if not view:
        return "هیچ توکنی ثبت نشده است. با /addtoken یا /addtokens شروع کنید."
    report = await ROUTER.quota_report()
    lines = [f"🔑 تعداد توکن‌ها: {len(view)}\n"]
    for item in view:
        rem, err = report.get(item["id"], (-1, "گزارش نشد"))
        if rem >= 0:
            status = f"سهمیه: {rem}s"
        else:
            status = f"خطا در خواندن سهمیه ({err})"
        lines.append(f"  #{item['id']}  {item['mask']}  —  {status}")
    return "\n".join(lines)


def _do_deltoken(arg: str) -> str:
    try:
        idx = int(arg)
    except ValueError:
        return "استفاده: /deltoken <شماره>"
    ok = STORE.remove_by_index(idx)
    if ok:
        return f"✅ توکن #{idx} حذف شد. تعداد کل: {STORE.count()}"
    return "❌ شماره توکن نامعتبر است. با /tokens شماره‌ها را ببینید."


# ——————————————————— راه‌اندازی Bot API (aiogram) ———————————————————
async def _aiogram_progress(message, text: str):
    try:
        await message.edit_text(text)
    except Exception:
        pass


def start_bot_aiogram():
    """راه‌اندازی ربات با aiogram و long-polling در نخ فعلی (داخل نخ پس‌زمینه اجرا شود)."""
    from aiogram import Bot, Dispatcher
    from aiogram.filters import Command
    from aiogram.types import BotCommand, BotCommandScopeChat, FSInputFile, Message

    bot = Bot(token=cfg.BOT_TOKEN)
    dp = Dispatcher()

    @dp.message(Command("start", "help"))
    async def cmd_help(m: Message):
        out = await handle_command(m.text, m.from_user.id)
        await m.answer(out)

    @dp.message(Command(*[c for c, _ in ADMIN_COMMANDS if c not in ("start", "help")]))
    async def cmd_general(m: Message):
        reply_text = None
        if m.reply_to_message and m.reply_to_message.text:
            reply_text = m.reply_to_message.text
        cmd = (m.text or "").split()[0].lstrip("/").lower().split("@")[0]
        out = await handle_command(m.text, m.from_user.id, reply_text)
        await m.answer(out)
        # منوی کامل دستورات فقط در چت خودِ ادمین نمایش داده شود
        if cmd == "admin" and is_admin(m.from_user.id):
            try:
                await bot.set_my_commands(
                    [BotCommand(command=c, description=d) for c, d in ADMIN_COMMANDS],
                    scope=BotCommandScopeChat(chat_id=m.chat.id),
                )
            except Exception as e:
                print(f"[bot] set_my_commands ادمین ناموفق: {type(e).__name__}", flush=True)

    @dp.message(lambda m: bool(m.text) and not m.text.startswith("/"))
    async def cmd_plain_text(m: Message):
        # متن معمولی فقط وقتی معنی دارد که ادمین در حالت دریافت توکن باشد
        if m.from_user.id in pending_addtokens and is_admin(m.from_user.id):
            out = await handle_command(m.text, m.from_user.id)
            await m.answer(out)

    @dp.message(lambda m: bool(m.photo) or (bool(m.document) and bool(m.document.mime_type)
                and m.document.mime_type.startswith("image")))
    async def cmd_image(m: Message):
        import tempfile, os
        admin = is_admin(m.from_user.id)
        if m.document:
            file_id = m.document.file_id
            suffix = ".png" if m.document.mime_type == "image/png" else ".img"
        else:
            # بزرگ‌ترین نسخه‌ی عکس که تلگرام نگه می‌دارد
            file_id = m.photo[-1].file_id
            suffix = ".jpg"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        tmp_path = tmp.name
        tmp.close()
        await bot.download(file_id, destination=tmp_path)

        status = await m.answer("\u200fدر حال پردازش تصویر شما…")
        # کاربر عادی فقط پیام کلی می‌بیند؛ ادمین جزئیات را هم می‌بیند
        progress_cb = (lambda t: _aiogram_progress(status, t)) if admin else (lambda t: asyncio.sleep(0))
        async with JOB_SEM:
            try:
                jpg = await process_image(m.from_user.id, tmp_path, progress=progress_cb)
            except NoQuotaError as e:
                msg = ("ظرفیت امروز ربات تمام شده است. لطفاً بعداً دوباره امتحان کنید."
                       if not admin else f"سهمیه کافی نیست: {str(e)[:200]}")
                await status.edit_text(msg)
                return
            except Exception as e:
                print(f"[bot] خطای پردازش: {type(e).__name__}: {str(e)[:300]}", flush=True)
                msg = ("پردازش انجام نشد. لطفاً دوباره تلاش کنید."
                       if not admin else f"خطا در پردازش: {str(e)[:300]}")
                await status.edit_text(msg)
                return
            finally:
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
        await bot.send_document(
            m.chat.id,
            FSInputFile(jpg, filename="upscaled_8k.jpg"),
            caption="\u200fتصویر شما آماده است ✅",
        )
        try:
            os.remove(jpg)
        except Exception:
            pass

    async def _run():
        # این تابع داخل نخ پس‌زمینه اجرا می‌شود؛ مدیریت سیگنال فقط در نخ اصلی مجاز است
        me = await bot.get_me()
        print(f"[bot] ربات تلگرام متصل شد: @{me.username}", flush=True)
        # منوی پیش‌فرض برای همه‌ی کاربران (فقط دو دستور ساده)
        await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in USER_COMMANDS])
        await dp.start_polling(bot, handle_signals=False)

    try:
        asyncio.run(_run())
    except Exception as e:
        print(f"[bot] خطا در اتصال یا polling: {type(e).__name__}: {e}", flush=True)
        raise

# ——————————————————— راه‌اندازی MTProto (Telethon، اختیاری) ———————————————————
def start_bot_telethon():
    """راه‌اندازی حالت Userbot با Telethon (فقط اگر تنظیمات موجود باشد)."""
    from telethon import TelegramClient, events

    client = TelegramClient(
        "bot_session", int(cfg.TG_API_ID), cfg.TG_API_HASH,
        loop=asyncio.new_event_loop(),
    )

    @client.on(events.NewMessage(pattern=r"^/(start|help|admin|counter|status|creativity|variant|target|addtoken|addtokens|tokens|deltoken)\b"))
    async def on_cmd(event):
        out = await handle_command(event.message.message, event.sender_id)
        await event.reply(out)

    @client.on(events.NewMessage(func=lambda e: (e.photo) or
                                 (e.document and e.document.mime_type and e.document.mime_type.startswith("image"))))
    async def on_img(event):
        import os, tempfile
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
        tmp_path = tmp.name
        tmp.close()
        await event.download_media(file=tmp_path)
        status = await event.reply("📥 دریافت شد. در صف…")
        async with JOB_SEM:
            try:
                jpg = await process_image(
                    event.sender_id, tmp_path,
                    progress=lambda t: status.edit(text=t),
                )
            except Exception as e:
                await status.edit(text=f"❌ خطا: {str(e)[:300]}")
                return
            finally:
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
        await client.send_file(event.sender_id, jpg, caption="✅ آپ‌اسکیل انجام شد.")
        try:
            os.remove(jpg)
        except Exception:
            pass

    client.start()
    client.run_until_disconnected()


# ——————————————————— نقطه ورود ———————————————————
def run():
    """انتخاب و اجرای حالت تلگرام مناسب (در یک نخ پس‌زمینه فراخوانی شود)."""
    mode = (cfg.TELEGRAM_MODE or "bot").lower()
    print(f"[bot] حالت تلگرام: {mode}, BOT_TOKEN تنظیم شده: {bool(cfg.BOT_TOKEN)}", flush=True)
    if mode == "user" and cfg.TG_API_ID and cfg.TG_API_HASH and cfg.TG_SESSION:
        # TELEGRAM_MODE=user نیاز به نشست از پیش ساخته‌شده دارد؛ session رشته‌ای را می‌پذیرد
        import os as _os
        _os.environ.setdefault("TELETHON_SESSION", cfg.TG_SESSION)
        start_bot_telethon()
    elif cfg.BOT_TOKEN:
        start_bot_aiogram()
    else:
        # هیچ توکن رباتی تنظیم نشده — فقط رابط وب/ثانیه‌شمار فعال است
        import logging
        logging.getLogger("telegram").warning(
            "BOT_TOKEN تنظیم نشده؛ ربات تلگرام اجرا نمی‌شود (رابط وب فعال می‌ماند)."
        )
