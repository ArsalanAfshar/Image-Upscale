"""تست‌های ماژول planner: زنجیره بهینه و هزینه سهمیه."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot import planner as p


def test_1k_to_8k_is_2_then_4_and_136_seconds():
    factors, cost, final = p.estimate_total(1024, 1024, 8192)
    assert factors == [2, 4], factors
    assert cost == 136, cost
    assert final == (8192, 8192)


def test_1k_to_4k_is_single_4():
    factors, cost, final = p.estimate_total(1024, 1024, 4096)
    assert factors == [4], factors
    assert cost == 34, cost


def test_1k_to_2k_is_single_2():
    factors, cost, _ = p.estimate_total(1024, 1024, 2048)
    assert factors == [2], factors
    assert cost == 30, cost


def test_no_chain_when_input_already_large():
    assert p.estimate_total(9000, 9000, 8192)[0] == []
    assert p.estimate_total(8192, 4096, 8192)[0] == []


def test_4_then_2_is_more_expensive_than_2_then_4():
    # هر دو به ۸۱۹۲ می‌رسند اما [2,4] ارزان‌تر است
    f_24, c_24, _ = p.estimate_total(1024, 1024, 8192)
    assert c_24 == 136
    # بررسی مستقیم [4,2]
    c_42 = p.estimate_cost(1024, 1024, [4, 2])
    assert c_42 == 140
    assert c_24 < c_42


def test_non_square_image():
    # تصویر غیرمربعی: ۱۰۲۴×۵۱۲ → ۸۱۹۲ روی ضلع بلند
    factors, cost, final = p.estimate_total(1024, 512, 8192)
    assert factors == [2, 4], factors
    assert final[0] == 8192


def test_step_duration_formula():
    assert p.step_duration(1024, 1024, 2) == 30
    assert p.step_duration(2048, 2048, 4) == 106
    assert p.step_duration(1024, 1024, 4) == 34
    assert p.step_duration(4096, 4096, 2) == 106


def test_plan_pipeline_1k_unchanged():
    resize, factors, cost, final = p.plan_pipeline(1024, 1024, 8192)
    assert resize is None and factors == [2, 4] and cost == 136 and final == (8192, 8192)


def test_plan_pipeline_2560_resizes_then_reaches_8k():
    # مسیر مستقیم (×۲ → ۵۱۲۰) به ۸k نمی‌رسد؛ باید ابتدا کوچک شود
    resize, factors, cost, final = p.plan_pipeline(2560, 2560, 8192)
    assert resize is not None
    assert final[0] == 8192
    assert factors and factors[-1] in (2, 4)


def test_plan_pipeline_non_square_reaches_long_side_8k():
    resize, factors, cost, final = p.plan_pipeline(3000, 2000, 8192)
    assert max(final) == 8192 or max(final) >= 8192


def test_plan_pipeline_already_big_enough():
    assert p.plan_pipeline(9000, 9000, 8192)[1] == []
