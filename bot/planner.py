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



def _resize_to_limit(w: int, h: int, limit: int) -> Tuple[int, int]:
    """کوچک‌کردن (حفظ نسبت ابعاد) تا ضلع بلند به limit برسد."""
    r = limit / max(w, h)
    return max(1, round(w * r)), max(1, round(h * r))


def plan_ops(width: int, height: int, target_long: int = 8192):
    """
    برنامه‌ی کامل پردازش به‌صورت دنباله‌ی عملیات، با جستجوی کم‌هزینه‌ترین مسیر.

    هر عملیات یکی از این دو است:
      ("up", f)            آپ‌اسکیل با فاکتور f ∈ {2, 4}
      ("resize", (w, h))   کوچک‌کردن میانی تا ابعاد مشخص (برای عبور از سقف ورودی دمو)

    خروجی: (ops, cost_seconds, (final_w, final_h))
    هزینه‌ی سهمیه فقط از گام‌های "up" محاسبه می‌شود. در تساوی هزینه، مسیری که
    کمترین کوچک‌کردن را دارد انتخاب می‌شود (کیفیت بیشتر).
    """
    import heapq

    start = (int(width), int(height))
    if max(start) >= target_long:
        return [], 0, start

    INF = (float("inf"), float("inf"))
    best = {start: (0, 0)}           # state -> (ثانیه GPU، تعداد کوچک‌کردن)
    prev = {}                        # state -> (state قبلی، عملیات)
    heap = [((0, 0), start)]

    goal = None
    while heap:
        cost, state = heapq.heappop(heap)
        if cost > best.get(state, INF):
            continue
        if max(state) >= target_long:
            goal = state             # اولین هدفی که از هیپ خارج شود، بهینه است
            break

        w, h = state
        L = max(state)
        for f in UPSCALE_FACTORS:
            limit = SCALE_INPUT_LIMIT.get(f, 0)
            if L <= limit:
                ns = (w * f, h * f)
                if max(ns) > MAX_LONG_SIDE:
                    continue
                nc = (cost[0] + step_duration(w, h, f), cost[1])
                op = ("up", f)
            else:
                ns = _resize_to_limit(w, h, limit)
                nc = (cost[0], cost[1] + 1)
                op = ("resize", ns)
            if nc < best.get(ns, INF):
                best[ns] = nc
                prev[ns] = (state, op)
                heapq.heappush(heap, (nc, ns))

    if goal is None:
        raise ValueError(
            f"برای رسیدن از {start[0]}×{start[1]} به {target_long}px مسیر معتبری پیدا نشد."
        )

    ops = []
    s_ = goal
    while s_ != start:
        pstate, op = prev[s_]
        ops.append(op)
        s_ = pstate
    ops.reverse()

    cost_sec = 0
    w, h = start
    for kind, val in ops:
        if kind == "up":
            cost_sec += step_duration(w, h, val)
            w, h = w * val, h * val
        else:
            w, h = val
    return ops, cost_sec, (w, h)
