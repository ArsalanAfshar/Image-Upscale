"""تست‌های مخزن توکن: رمزنگاری، حذف تکراری، ذخیره/بارگذاری، بک‌اند محلی."""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot.config as cfg

# اطمینان از استفاده از بک‌اند محلی (بدون Dataset/GitHub)
for k in ("STORE_HF_TOKEN", "STORE_DATASET", "GITHUB_TOKEN", "GITHUB_REPO"):
    os.environ.pop(k, None)
os.environ["TOKEN_ENCRYPTION_KEY"] = "test-master-key-1234567890-secure"

import bot.token_store as ts


def _clear_local():
    path = os.path.join(tempfile.gettempdir(), ts.TokenStore.STORE_FILENAME)
    if os.path.exists(path):
        os.remove(path)


def test_add_and_persist_and_reload():
    _clear_local()
    store = ts.TokenStore()
    assert store.add("hf_aaaaaaaaaaaaaaaa") is True
    assert store.add("hf_bbbbbbbbbbbbbbbb") is True
    # تکراری نباید اضافه شود
    assert store.add("hf_aaaaaaaaaaaaaaaa") is False
    assert store.count() == 2

    # بارگذاری مجدد از دیسک (رمزگشایی صحیح)
    store2 = ts.TokenStore()
    assert store2.count() == 2
    plain = store2.plain_tokens()
    assert "hf_aaaaaaaaaaaaaaaa" in plain
    assert "hf_bbbbbbbbbbbbbbbb" in plain
    # متن توکن در فایل رمزگشایی‌نشده نباید دیده شود
    path = os.path.join(tempfile.gettempdir(), ts.TokenStore.STORE_FILENAME)
    with open(path, "r", encoding="utf-8") as fh:
        raw = fh.read()
    assert "hf_aaaaaaaaaaaaaaaa" not in raw
    _clear_local()


def test_masked_view_does_not_leak():
    _clear_local()
    store = ts.TokenStore()
    store.add("hf_abcdefghijklmnop")
    view = store.indexed_view()
    assert view[0]["id"] == 0
    assert view[0]["mask"].endswith("mnop")
    assert "hf_abcdefghijklmnop" not in view[0]["mask"]
    _clear_local()


def test_remove_by_index():
    _clear_local()
    store = ts.TokenStore()
    store.add("hf_token_one_1111")
    store.add("hf_token_two_2222")
    assert store.remove_by_index(0) is True
    assert store.count() == 1
    # ایندکس‌ها بازسازی می‌شوند
    assert store.indexed_view()[0]["id"] == 0
    _clear_local()


def test_add_many():
    _clear_local()
    store = ts.TokenStore()
    added, skipped = store.add_many(["hf_x1", "hf_x2", "hf_x1", ""])
    assert added == 2
    assert skipped == 1  # فقط توکن تکراری شمارش می‌شود؛ رشته خالی نادیده گرفته می‌شود
    _clear_local()


def test_admin_persists_across_instances():
    _clear_local()
    store = ts.TokenStore()
    store.add_admin(12345)
    store2 = ts.TokenStore()
    assert store2.is_admin_id(12345) is True
    assert store2.is_admin_id(999) is False
    _clear_local()


def test_wrong_key_does_not_silently_wipe():
    import pytest
    _clear_local()
    store = ts.TokenStore()
    store.add("hf_keep_me_0001")
    # کلید دیگری با همان فایل: نباید خاموش توکن‌ها را خالی کند
    original = cfg.TOKEN_ENCRYPTION_KEY
    try:
        cfg.TOKEN_ENCRYPTION_KEY = "another-key-entirely-different-xyz"
        with pytest.raises(ts.StoreError):
            ts.TokenStore()
    finally:
        cfg.TOKEN_ENCRYPTION_KEY = original
    # فایل اصلی دست‌نخورده مانده است
    assert ts.TokenStore().count() == 1
    _clear_local()


def test_legacy_list_format_is_read():
    import json
    _clear_local()
    store = ts.TokenStore()
    fk = store._fk
    legacy = [{"hash": ts._token_hash("hf_legacy_0001"),
               "enc": fk.encrypt(b"hf_legacy_0001").decode()}]
    path = os.path.join(tempfile.gettempdir(), ts.TokenStore.STORE_FILENAME)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(legacy, fh)
    assert ts.TokenStore().plain_tokens() == ["hf_legacy_0001"]
    _clear_local()
