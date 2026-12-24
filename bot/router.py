"""
router.py — مسیریاب هوشمند مصرف سهمیه ZeroGPU

استراتژی:
  • قبل از هر کار، سهمیه‌ی همه توکن‌ها را (با همزمانی محدود) می‌خواند.
  • توکنی را انتخاب می‌کند که بیشترین مقدار «remaining» (current) را دارد.
  • در صورت بروز خطای سهمیه/مدت‌زمان غیرمجاز، به توکن بعدی می‌چرخد.
  • نرخ همزمانی را محدود نگه می‌دارد تا سهمیه رزرو‌شده هدر نرود.

توابع خالص (مانند select_best) برای تست جداگانه در دسترس‌اند.
"""

import asyncio
from typing import Callable, List, Optional, Tuple

import bot.hf_client as hf
from bot.token_store import TokenStore

# حاشیه‌ی امن بالای سقف رزرو هر گام (ثانیه) تا لبه‌ی دقت اندازه‌گیری خطا نخوریم
SAFETY_MARGIN = 5


class NoQuotaError(RuntimeError):
    """هیچ اکانتی سهمیه‌ی کافی برای یک گام ندارد (بدون درخواست بی‌فایده)."""


async def read_quota_safe(token: str, quota_fn: Callable = hf.quota, timeout: float = 15) -> Tuple[int, Optional[dict]]:
    """
    خواندن سهمیه یک توکن به صورت ایمن (در thread جداگانه چون requests مسدودکننده است).
    خروجی: (remaining_seconds, info) یا (-1, None) در صورت خطا.
    """
    try:
        info = await asyncio.to_thread(quota_fn, token, timeout)
        return hf.remaining_seconds(info), info
    except Exception:
        return -1, None


def select_best(rows: List[Tuple[int, int]]) -> int:
    """
    تابع خالص: از لیست (index, remaining)، ایندکس توکن با بیشترین remaining را برمی‌گرداند.
    توکن‌های نامعتبر (remaining < 0) نادیده گرفته می‌شوند. در صورت خالی بودن -1.
    """
    valid = [(i, r) for (i, r) in rows if r >= 0]
    if not valid:
        return -1
    valid.sort(key=lambda x: x[1], reverse=True)
    return valid[0][0]


class TokenRouter:
    """مسیریاب مصرف سهمیه روی یک TokenStore."""

    def __init__(self, store: TokenStore, concurrency: int = 4):
        self.store = store
        self.concurrency = max(1, min(concurrency, 8))

    async def rank_tokens(
        self, exclude: Optional[set] = None, quota_fn: Callable = hf.quota
    ) -> List[Tuple[int, int, str]]:
        """
        خواندن و رتبه‌بندی توکن‌ها. خروجی: لیست مرتب‌شده (index, remaining, token)
        به ترتیب نزولی remaining. توکن‌های exclude‌شده و خطادارده حذف می‌شوند.
        """
        exclude = exclude or set()
        tokens = self.store.plain_tokens()
        sem = asyncio.Semaphore(self.concurrency)

        async def _one(i: int, t: str):
            async with sem:
                rem, _ = await read_quota_safe(t, quota_fn)
                return (i, rem, t)

        results = await asyncio.gather(*[_one(i, t) for i, t in enumerate(tokens)])
        ranked = [(i, rem, t) for (i, rem, t) in results if rem >= 0 and i not in exclude]
        ranked.sort(key=lambda x: x[1], reverse=True)
        return ranked

    async def best_token(
        self, exclude: Optional[set] = None, quota_fn: Callable = hf.quota
    ) -> Tuple[Optional[str], int]:
        """
        انتخاب بهترین توکن. خروجی: (token, index).
        در صورت نبود توکن معتبر، تلاش می‌کند یک توکن در دسترس (هرچند خطادار در خواندن سهمیه)
        را برگرداند؛ وگرنه (None, -1).
        """
        exclude = exclude or set()
        ranked = await self.rank_tokens(exclude=exclude, quota_fn=quota_fn)
        if ranked:
            i, _, t = ranked[0]
            return t, i
        # بازگشت: اولین توکنی که exclude نشده (حتی اگر سهمیه‌خوانی خطا داده)
        tokens = self.store.plain_tokens()
        for i, t in enumerate(tokens):
            if i not in exclude:
                return t, i
        return None, -1

    async def quota_report(self, quota_fn: Callable = hf.quota) -> dict:
        """
        گزارش سهمیه‌ی همه‌ی توکن‌ها برای نمایش در /tokens.
        خروجی: {index: (remaining, error_text)}؛ اگر خطا باشد remaining=-1 و error_text پر است.
        """
        tokens = self.store.plain_tokens()
        sem = asyncio.Semaphore(self.concurrency)

        async def _one(i: int, t: str):
            async with sem:
                try:
                    info = await asyncio.to_thread(quota_fn, t, 15)
                    return i, (hf.remaining_seconds(info), "")
                except Exception as e:
                    return i, (-1, f"{type(e).__name__}: {str(e)[:90]}")

        results = await asyncio.gather(*[_one(i, t) for i, t in enumerate(tokens)])
        return dict(results)

    async def pick_for_step(self, need: int, exclude: Optional[set] = None,
                            quota_fn: Callable = hf.quota) -> Tuple[str, int, int]:
        """
        انتخاب اکانت برای یک گام با سقف رزرو «need» ثانیه.
        قانون: باقی‌مانده >= need + SAFETY_MARGIN، و از بین کافی‌ها «کمترین باقی‌مانده»
        (بهترین تطبیق) تا اکانت‌های بزرگ برای گام‌های بزرگ بمانند.
        خروجی: (token, index, remaining_before)
        """
        required = int(need) + SAFETY_MARGIN
        ranked = await self.rank_tokens(exclude=exclude, quota_fn=quota_fn)
        eligible = [x for x in ranked if x[1] >= required]
        if not eligible:
            best = ranked[0][1] if ranked else 0
            raise NoQuotaError(
                f"هیچ اکانتی سهمیه‌ی کافی ({required}s) ندارد؛ "
                f"بیشترین باقی‌مانده: {best}s. تا ریست سهمیه صبر کنید یا توکن اضافه کنید."
            )
        i, rem, t = min(eligible, key=lambda x: x[1])
        return t, i, rem

    async def remaining_of(self, token: str, quota_fn: Callable = hf.quota) -> int:
        """خواندن باقی‌مانده‌ی یک توکن (برای اندازه‌گیری مصرف واقعی). -1 در صورت خطا."""
        rem, _ = await read_quota_safe(token, quota_fn)
        return rem
