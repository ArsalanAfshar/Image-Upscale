"""
planner.py — برنامه‌ریز آپ‌اسکیل و محاسبه هزینه سهمیه ZeroGPU

این ماژول هیچ وابستگی شبکه‌ای ندارد و کاملاً قابل تست است.

فرمول هزینه‌ی رزرو (برگرفته از app.py دموی رسمی Kandinsky ImageSR 2.0):
    tile    = 1024 // scale
    stride  = tile * 3 // 4
    tiles   = 1 + ceil(max(0, side - tile) / stride)        # برای هر ضلع
    duration= max(30, 15 + ceil(0.75 * tiles_x * tiles_y))  # بر حسب ثانیه GPU

نکته مهم: طبق تست، «side» در فرمول بالا، اندازه‌ی ورودیِ همان مرحله است
(پیش از بزرگ‌نمایی)، نه خروجی. به همین دلیل زنجیره [×2، ×4] برای ۱۰۲۴²→۸۱۹۲²
برابر ۱۳۶ ثانیه رزرو می‌شود (۳۰ + ۱۰۶) و ارزان‌تر از [×4، ×2] (۱۴۰ ثانیه) است.
"""

import math
from dataclasses import dataclass
from typing import List, Tuple

# محدودیت‌های دمو: برای scale=4 ورودی حداکثر ۲۰۴۸px و برای scale=2 حداکثر ۴۰۹۶px
# (بیشتر از آن دمو تصویر را resize می‌کند و خروجی کوچک‌تر از انتظار تولید می‌شود).
SCALE_INPUT_LIMIT = {1: 16384, 2: 4096, 4: 2048}

# فاکتورهای مجاز آپ‌اسکیل (۱ یعنی بدون تغییر — فقط در صورت نیاز به عبور استفاده می‌شود)
UPSCALE_FACTORS = (2, 4)

# سقف اندازه برای جلوگیری از انفجار جستجو در برنامه‌ریز
MAX_LONG_SIDE = 16384


@dataclass
class PlanStep:
    """یک گام از زنجیره آپ‌اسکیل."""
    scale: int          # فاکتور این گام (۲ یا ۴)
    in_size: Tuple[int, int]   # ابعاد ورودی به این گام (پیش از بزرگ‌نمایی)
    out_size: Tuple[int, int]  # ابعاد خروجی این گام
    duration: int      # هزینه رزرو بر حسب ثانیه GPU


def step_duration(width: int, height: int, scale: int) -> int:
    """
    محاسبه هزینه رزرو (ثانیه GPU) برای یک فراخوانی enhance با فاکتور scale
    روی تصویر ورودی به ابعاد (width, height).
    """
    tile = 1024 // scale
    stride = tile * 3 // 4

    def tiles(side: int) -> int:
        return 1 + math.ceil(max(0, side - tile) / stride)

    tiles_x = tiles(width)
    tiles_y = tiles(height)
    return max(30, 15 + math.ceil(0.75 * tiles_x * tiles_y))


def long_side(size: Tuple[int, int]) -> int:
    return max(size)


def plan_chain(width: int, height: int, target_long: int = 8192) -> List[int]:
    """
    پیدا کردن بهینه‌ترین دنباله فاکتورها از {۲، ۴} برای رسیدن به هدف
    (پیش‌فرض: ضلع بلند ۸۱۹۲ پیکسل) با کمترین هزینه رزرو کل.

    خروجی: لیستی از فاکتورها، مثلاً [2, 4].
    اگر تصویر ورودی از هدف بزرگ‌تر یا مساوی باشد، لیست خالی برمی‌گرداند
    (نیازی به آپ‌اسکیل نیست و ربات تصویر اصلی را برمی‌گرداند).
    """
    start = (int(width), int(height))
    if long_side(start) >= target_long:
        return []

    # جستجو با الگوریتم دایجسترا روی فضای (عرض، ارتفاع).
    # هزینه‌ی هر یال = step_duration گام مربوطه.
    import heapq

    best_cost = {}            # state -> کمترین هزینه رسیده
    prev = {}                 # state -> (state قبلی، فاکتور)
    start_state = start
    best_cost[start_state] = 0
    heap = [(0, start_state)]

    goal_states = []          # (cost, long_side, state)

    while heap:
        cost, state = heapq.heappop(heap)
        if cost > best_cost.get(state, float("inf")):
            continue

        if long_side(state) >= target_long:
            goal_states.append((cost, long_side(state), state))
            # ادامه نمی‌دهیم چون به هدف رسیدیم (گسترش بی‌فایده است)
            continue

        w, h = state
        for f in UPSCALE_FACTORS:
            # رعایت محدودیت ورودی دمو برای این فاکتور
            if long_side(state) > SCALE_INPUT_LIMIT.get(f, 0):
                continue
            nw, nh = w * f, h * f
            if long_side((nw, nh)) > MAX_LONG_SIDE:
                continue
            nstate = (nw, nh)
            ncost = cost + step_duration(w, h, f)
            if ncost < best_cost.get(nstate, float("inf")):
                best_cost[nstate] = ncost
                prev[nstate] = (state, f)
                heapq.heappush(heap, (ncost, nstate))

    if not goal_states:
        # مسیر معتبری پیدا نشد (مثلاً محدودیت ورودی اجازه نمی‌دهد)؛
        # بازگشت به روش حریصانه: بزرگ‌ترین فاکتور مجاز را تا رسیدن به هدف تکرار کن.
        return _greedy_chain(start, target_long)

    # انتخاب بهترین هدف: کمترین هزینه، و در صورت تساوی نزدیک‌ترین به هدف
    goal_states.sort(key=lambda t: (t[0], t[1]))
    _, _, goal_state = goal_states[0]

    # بازسازی دنباله فاکتورها از انتها به ابتدا
    factors: List[int] = []
    s = goal_state
    while s != start_state:
        pstate, f = prev[s]
        factors.append(f)
        s = pstate
    factors.reverse()
    return factors


def _greedy_chain(start: Tuple[int, int], target_long: int) -> List[int]:
    factors: List[int] = []
    w, h = start
    guard = 0
    while long_side((w, h)) < target_long and guard < 8:
        guard += 1
        # بزرگ‌ترین فاکتور مجاز را انتخاب کن
        chosen = None
        for f in sorted(UPSCALE_FACTORS, reverse=True):
            if long_side((w, h)) <= SCALE_INPUT_LIMIT.get(f, 0):
                chosen = f
                break
        if chosen is None:
            break
        factors.append(chosen)
        w, h = w * chosen, h * chosen
    return factors


def build_steps(width: int, height: int, factors: List[int]) -> List[PlanStep]:
    """ساخت لیست گام‌ها با ابعاد و هزینه هر کدام (برای نمایش به کاربر)."""
    steps: List[PlanStep] = []
    w, h = int(width), int(height)
    for f in factors:
        dur = step_duration(w, h, f)
        ow, oh = w * f, h * f
        steps.append(PlanStep(scale=f, in_size=(w, h), out_size=(ow, oh), duration=dur))
        w, h = ow, oh
    return steps


def estimate_cost(width: int, height: int, factors: List[int]) -> int:
    """مجموع ثانیه‌های رزرو برای کل زنجیره."""
    return sum(s.duration for s in build_steps(width, height, factors))


def estimate_total(width: int, height: int, target_long: int = 8192) -> Tuple[List[int], int, Tuple[int, int]]:
    """
    خلاصه‌ی کامل: (فاکتورها، مجموع هزینه ثانیه، ابعاد نهایی).
    برای نمایش در ربات و تست ظرفیت استفاده می‌شود.
    """
    factors = plan_chain(width, height, target_long)
    cost = estimate_cost(width, height, factors)
    w, h = int(width), int(height)
    for f in factors:
        w, h = w * f, h * f
    return factors, cost, (w, h)


def _reaches(width: int, height: int, factors: List[int], target_long: int) -> bool:
    w, h = int(width), int(height)
    for f in factors:
        if long_side((w, h)) > SCALE_INPUT_LIMIT.get(f, 0):
            return False
        w, h = w * f, h * f
    return long_side((w, h)) >= target_long


def plan_pipeline(width: int, height: int, target_long: int = 8192):
    """
    برنامه‌ی کامل پردازش، شامل کوچک‌کردن احتمالی ورودی.

    خروجی: (resize_to, factors, cost, final)
      • resize_to: None یا (w, h) — اگر ورودی قبل از آپ‌اسکیل باید کوچک شود.
      • factors:  زنجیره‌ی فاکتورها (مثلاً [2, 4]).
      • cost:     مجموع ثانیه‌های رزرو سهمیه.
      • final:    ابعاد نهایی خروجی.

    اگر مسیر مستقیم به هدف برسد، resize_to=None است. در غیر این صورت، بهترین
    کوچک‌کردن (کم‌هزینه‌ترین، و در صورت تساوی بزرگ‌ترین ابعاد) انتخاب می‌شود.
    """
    w, h = int(width), int(height)
    if long_side((w, h)) >= target_long:
        return None, [], 0, (w, h)

    factors = plan_chain(w, h, target_long)
    if _reaches(w, h, factors, target_long):
        cost = estimate_cost(w, h, factors)
        return None, factors, cost, _final_size(w, h, factors)

    # مسیر مستقیم نمی‌رسد: کوچک‌کردن ورودی به سقف هر فاکتور و بررسی دوباره
    candidates = []
    for f in UPSCALE_FACTORS:
        limit = SCALE_INPUT_LIMIT.get(f, 0)
        L = long_side((w, h))
        if L <= limit:
            continue
        ratio = limit / L
        nw, nh = max(1, round(w * ratio)), max(1, round(h * ratio))
        fac = plan_chain(nw, nh, target_long)
        if _reaches(nw, nh, fac, target_long):
            cost = estimate_cost(nw, nh, fac)
            candidates.append((cost, -long_side((nw, nh)), (nw, nh), fac))

    if not candidates:
        # هیچ مسیری پیدا نشد؛ همان مسیر حریصانه را برمی‌گردانیم
        cost = estimate_cost(w, h, factors)
        return None, factors, cost, _final_size(w, h, factors)

    candidates.sort(key=lambda t: (t[0], t[1]))
    cost, _, (nw, nh), fac = candidates[0]
    resize_to = (nw, nh) if (nw, nh) != (w, h) else None
    return resize_to, fac, cost, _final_size(nw, nh, fac)


def _final_size(width: int, height: int, factors: List[int]) -> Tuple[int, int]:
    w, h = int(width), int(height)
    for f in factors:
        w, h = w * f, h * f
    return w, h
