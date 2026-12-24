"""تست‌های مسیریاب هوشمند سهمیه: انتخاب بهترین توکن و چرخش."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["TOKEN_ENCRYPTION_KEY"] = "test-master-key-1234567890-secure"
for k in ("STORE_HF_TOKEN", "STORE_DATASET", "GITHUB_TOKEN", "GITHUB_REPO"):
    os.environ.pop(k, None)

import asyncio
import tempfile

import bot.token_store as ts
from bot.router import TokenRouter, select_best


def _clear_local():
    path = os.path.join(tempfile.gettempdir(), ts.TokenStore.STORE_FILENAME)
    if os.path.exists(path):
        os.remove(path)


def _make_store(tokens):
    _clear_local()
    store = ts.TokenStore()
    for t in tokens:
        store.add(t)
    return store


def test_select_best_picks_highest_remaining():
    rows = [(0, 10), (1, 50), (2, 30), (3, -1)]  # ایندکس ۳ نامعتبر
    assert select_best(rows) == 1


def test_select_best_empty():
    assert select_best([]) == -1
    assert select_best([(0, -1), (1, -1)]) == -1


def _fake_quota(remap):
    def _q(token, timeout=15):
        return {"current": remap.get(token, -1), "base": 1000}
    return _q


def test_router_picks_max_remaining():
    store = _make_store(["hf_A", "hf_B", "hf_C"])
    router = TokenRouter(store)
    remap = {"hf_A": 10, "hf_B": 90, "hf_C": 40}
    qf = _fake_quota(remap)
    token, idx = asyncio.run(router.best_token(quota_fn=qf))
    assert token == "hf_B"
    assert idx == 1


def test_router_rotates_on_excluded():
    store = _make_store(["hf_A", "hf_B", "hf_C"])
    router = TokenRouter(store)
    remap = {"hf_A": 10, "hf_B": 90, "hf_C": 40}
    qf = _fake_quota(remap)
    # حذف ایندکس ۱ (بیشترین سهمیه) → باید ایندکس ۲ (۴۰) انتخاب شود
    token, idx = asyncio.run(router.best_token(exclude={1}, quota_fn=qf))
    assert token == "hf_C"
    assert idx == 2


def test_router_fallback_when_all_excluded():
    store = _make_store(["hf_A", "hf_B"])
    router = TokenRouter(store)
    remap = {"hf_A": 10, "hf_B": 20}
    qf = _fake_quota(remap)
    # همه توکن‌ها exclude شده‌اند → توکن معتبری باقی نمانده، باید None برگردد
    token, idx = asyncio.run(router.best_token(exclude={0, 1}, quota_fn=qf))
    assert token is None
    assert idx == -1


def test_pick_for_step_best_fit_keeps_big_accounts():
    from bot.router import NoQuotaError
    store = _make_store(["hf_A", "hf_B", "hf_C"])
    router = TokenRouter(store)
    # need=30 → حداقل ۳۵ لازم است؛ از بین کافی‌ها کمترین باقی‌مانده
    remap = {"hf_A": 300, "hf_B": 40, "hf_C": 36}
    t, idx, rem = asyncio.run(router.pick_for_step(30, quota_fn=_fake_quota(remap)))
    assert t == "hf_C" and idx == 2 and rem == 36


def test_pick_for_step_respects_safety_margin():
    store = _make_store(["hf_A"])
    router = TokenRouter(store)
    # need=30 با حاشیه‌ی ۵ → باقی‌مانده‌ی ۳۴ کافی نیست
    import pytest
    from bot.router import NoQuotaError
    with pytest.raises(NoQuotaError):
        asyncio.run(router.pick_for_step(30, quota_fn=_fake_quota({"hf_A": 34})))


def test_pick_for_step_fails_fast_when_no_account_fits():
    import pytest
    from bot.router import NoQuotaError
    store = _make_store(["hf_A", "hf_B"])
    router = TokenRouter(store)
    with pytest.raises(NoQuotaError):
        asyncio.run(router.pick_for_step(106, quota_fn=_fake_quota({"hf_A": 50, "hf_B": 90})))
