"""
token_store.py — مدیریت نامحدود توکن‌های HuggingFace با ذخیره‌سازی پایدار و رمزنگاری‌شده

نکته امنیتی کلیدی: دیسک یک HF Space موقت است و پس از هر restart/sleep پاک می‌شود.
بنابراین توکن‌ها را در دیسک Space نگه نمی‌داریم؛ بلکه آن‌ها را رمزنگاری‌شده در یک
**Dataset خصوصی HF** (یا به‌عنوان جایگزین، فایل رمزنگاری‌شده در مخزن گیت‌هاب) ذخیره
می‌کنیم و هنگام اجرا در حافظه باز می‌کنیم.

رمزنگاری: از Fernet (AES-128-GCM + HMAC) با کلیدی که از متغیر محیطی
TOKEN_ENCRYPTION_KEY (یک رشته تصادفی مستر) استخراج می‌شود استفاده می‌کنیم.
هرگز متنِ توکن در لاگ، پیام یا رابط کاربری نشان داده نمی‌شود (فقط ایندکس + ۴ رقم آخر).
"""

import base64
import hashlib
import json
import os
import tempfile
from typing import List, Optional

from cryptography.fernet import Fernet, InvalidToken

import bot.config as cfg


def _derive_fernet_key(master: str) -> bytes:
    """
    استخراج یک کلید ۳۲ بایتی (base64 url-safe) از رشته مستر.
    هر رشته‌ای را می‌پذیرد، پس کاربر لازم نیست فرمت دقیق Fernet را رعایت کند.
    """
    digest = hashlib.sha256(master.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _token_hash(token: str) -> str:
    """هش توکن برای حذف تکراری (بدون نگه‌داشتن متن توکن)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _mask(token: str) -> str:
    """نمایش امن: فقط ۴ رقم آخر توکن."""
    t = token.strip()
    return "…" + t[-4:] if len(t) >= 4 else "…" + t


class TokenStore:
    """
    مخزن توکن‌های رمزنگاری‌شده با پشتیبان پایدار (HF Dataset / GitHub / فایل محلی).

    در حافظه:
        self._plain : لیست توکن‌های رمزگشایی‌شده (فقط در RAM، هرگز در دیسک Space)
        self._meta  : نگاشت توکن -> {id, hash}
    """

    STORE_FILENAME = "tokens.enc.json"

    def __init__(self):
        if not cfg.TOKEN_ENCRYPTION_KEY:
            raise RuntimeError(
                "TOKEN_ENCRYPTION_KEY تنظیم نشده است. یک رشته تصادفی امن بسازید "
                "و در Secrets Space قرار دهید."
            )
        self._fk = Fernet(_derive_fernet_key(cfg.TOKEN_ENCRYPTION_KEY))
        self._backend = self._choose_backend()
        self._plain: List[str] = []
        self._meta: dict = {}  # token -> {"id": int, "hash": str}
        self._load()

    # ———————————————————— بک‌اند ذخیره‌سازی ————————————————————
    def _choose_backend(self):
        if cfg.STORE_HF_TOKEN and cfg.STORE_DATASET:
            return self._hf_backend(cfg.STORE_HF_TOKEN, cfg.STORE_DATASET)
        if cfg.GITHUB_TOKEN and cfg.GITHUB_REPO:
            return self._github_backend(cfg.GITHUB_TOKEN, cfg.GITHUB_REPO, cfg.GITHUB_PATH)
        # بازگشت برای محیط توسعه/تست: فایل محلی (اپیمرال روی Space)
        local_path = os.path.join(tempfile.gettempdir(), self.STORE_FILENAME)
        return self._local_backend(local_path)

    def _hf_backend(self, token: str, repo_id: str):
        from huggingface_hub import HfApi
        api = HfApi(token=token)

        def load_raw() -> Optional[str]:
            try:
                p = api.hf_hub_download(
                    repo_id=repo_id, filename=self.STORE_FILENAME, token=token
                )
                with open(p, "r", encoding="utf-8") as fh:
                    return fh.read()
            except Exception:
                return None

        def save_raw(data: str):
            with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False, encoding="utf-8"
            ) as tmp:
                tmp.write(data)
                tmp_path = tmp.name
            api.upload_file(
                repo_id=repo_id,
                path_in_repo=self.STORE_FILENAME,
                path_or_fileobj=tmp_path,
                token=token,
            )
            os.remove(tmp_path)

        return load_raw, save_raw

    def _github_backend(self, token: str, repo: str, path: str):
        import requests

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        }
        url = f"https://api.github.com/repos/{repo}/contents/{path}"

        def load_raw() -> Optional[str]:
            try:
                r = requests.get(url, headers=headers, timeout=20)
                if r.status_code == 200:
                    return base64.b64decode(r.json()["content"]).decode("utf-8")
            except Exception:
                pass
            return None

        def save_raw(data: str):
            content = base64.b64encode(data.encode("utf-8")).decode("ascii")
            sha = None
            try:
                r = requests.get(url, headers=headers, timeout=20)
                if r.status_code == 200:
                    sha = r.json().get("sha")
            except Exception:
                pass
            body = {"message": "update encrypted tokens", "content": content}
            if sha:
                body["sha"] = sha
            requests.put(url, headers=headers, json=body, timeout=20)

        return load_raw, save_raw

    def _local_backend(self, path: str):
        def load_raw() -> Optional[str]:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as fh:
                    return fh.read()
            return None

        def save_raw(data: str):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(data)

        return load_raw, save_raw

    # ———————————————————— بارگذاری و ذخیره ————————————————————
    def _load(self):
        raw = self._backend[0]()
        self._plain = []
        self._meta = {}
        if not raw:
            return
        try:
            items = json.loads(raw)
        except Exception:
            return
        for item in items:
            try:
                plain = self._fk.decrypt(item["enc"].encode("utf-8")).decode("utf-8")
            except (InvalidToken, KeyError, Exception):
                # توکنی که با کلید فعلی باز نمی‌شود نادیده گرفته می‌شود
                continue
            self._plain.append(plain)
            self._meta[plain] = {"id": len(self._plain) - 1, "hash": item.get("hash", _token_hash(plain))}

    def _save(self):
        items = [
            {"hash": self._meta[t]["hash"], "enc": self._fk.encrypt(t.encode("utf-8")).decode("utf-8")}
            for t in self._plain
        ]
        self._backend[1](json.dumps(items, ensure_ascii=False))

    # ———————————————————— عملیات رابط ————————————————————
    def reload(self):
        """بازخوانی از بک‌اند پایدار (مثلاً پس از تغییر در جایی دیگر)."""
        self._load()

    def add(self, token: str) -> bool:
        """
        افزودن توکن جدید. در صورت تکراری بودن (بر اساس هش) False برمی‌گرداند.
        هرگز متن توکن را برنمی‌گرداند.
        """
        token = token.strip()
        if not token:
            return False
        h = _token_hash(token)
        if any(m["hash"] == h for m in self._meta.values()):
            return False
        self._plain.append(token)
        self._meta[token] = {"id": len(self._plain) - 1, "hash": h}
        self._save()
        return True

    def add_many(self, tokens: List[str]) -> tuple:
        """افزودن چند توکن هم‌زمان. خروجی: (تعداد افزوده‌شده، تعداد تکراری/نامعتبر)."""
        added = 0
        skipped = 0
        for t in tokens:
            t = (t or "").strip()
            if not t:
                continue
            if self.add(t):
                added += 1
            else:
                skipped += 1
        return added, skipped

    def remove_by_index(self, index: int) -> bool:
        """حذف توکن بر اساس شماره ایندکس (همان شماره‌ای که در /tokens نشان داده می‌شود)."""
        if index < 0 or index >= len(self._plain):
            return False
        token = self._plain[index]
        del self._plain[index]
        self._meta.pop(token, None)
        # ایندکس‌ها را بازسازی می‌کنیم
        self._meta = {t: {"id": i, "hash": self._meta.get(t, {}).get("hash", _token_hash(t))}
                      for i, t in enumerate(self._plain)}
        self._save()
        return True

    def count(self) -> int:
        return len(self._plain)

    def plain_tokens(self) -> List[str]:
        """لیست توکن‌های رمزگشایی‌شده در حافظه (فقط برای استفاده داخلی)."""
        return list(self._plain)

    def indexed_view(self) -> List[dict]:
        """نمای امن برای نمایش: ایندکس + ۴ رقم آخر (بدون متن توکن)."""
        return [{"id": i, "mask": _mask(t)} for i, t in enumerate(self._plain)]
