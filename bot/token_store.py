"""
token_store.py — مدیریت نامحدود توکن‌های HuggingFace با ذخیره‌سازی پایدار و رمزنگاری‌شده

نکته امنیتی کلیدی: دیسک یک HF Space موقت است و پس از هر restart/sleep پاک می‌شود.
بنابراین توکن‌ها و فهرست ادمین‌ها را در حافظه‌ی Space نگه نمی‌داریم؛ بلکه آن‌ها را
رمزنگاری‌شده در یک **Dataset خصوصی HF** (یا جایگزین: فایل رمزنگاری‌شده در مخزن گیت‌هاب)
ذخیره می‌کنیم و هنگام اجرا بارگذاری می‌کنیم.

قوانین ایمنی این ماژول:
  • اگر بارگذاری از Dataset با خطای شبکه/دسترسی شکست بخورد، ذخیره‌ای انجام نمی‌شود
    (تا فایل سالم با یک مخزن خالی بازنویسی نشود).
  • اگر کلید رمزنگاری با داده‌ها نخواند، خطای صریح داده می‌شود (نه سکوت).
  • متن توکن هرگز در لاگ، پیام یا رابط کاربری نشان داده نمی‌شود (فقط ایندکس + ۴ رقم آخر).

فرمت فایل ذخیره‌شده (نسخه ۲):
    {"v": 2, "admins": [telegram_user_id, ...], "tokens": [{"hash": "...", "enc": "..."}, ...]}
فرمت قدیمی (لیست ساده‌ی توکن‌ها) هم خوانده می‌شود.
"""

import base64
import hashlib
import json
import os
import tempfile
from typing import List, Optional

from cryptography.fernet import Fernet, InvalidToken

import bot.config as cfg


class StoreError(RuntimeError):
    """خطای مربوط به ذخیره‌سازی توکن‌ها (با پیام قابل نمایش به کاربر)."""


def _derive_fernet_key(master: str) -> bytes:
    """استخراج کلید Fernet (۳۲ بایت، base64 url-safe) از رشته‌ی مستر."""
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
    مخزن توکن‌ها و ادمین‌ها با پشتیبان پایدار (HF Dataset / GitHub / فایل محلی).

    در حافظه (فقط RAM):
        self._plain  : لیست توکن‌های رمزگشایی‌شده
        self._hashes : هش هر توکن (هم‌ترتیب با _plain)
        self._admins : مجموعه‌ی شناسه‌های تلگرام ادمین‌ها
    """

    STORE_FILENAME = "tokens.enc.json"

    def __init__(self):
        if not cfg.TOKEN_ENCRYPTION_KEY:
            raise StoreError(
                "TOKEN_ENCRYPTION_KEY تنظیم نشده است. یک رشته‌ی تصادفی امن بسازید "
                "و در Secrets قرار دهید."
            )
        self._fk = Fernet(_derive_fernet_key(cfg.TOKEN_ENCRYPTION_KEY))
        self._load_raw, self._save_raw = self._choose_backend()
        self._plain: List[str] = []
        self._hashes: List[str] = []
        self._admins: set = set()
        self._load()

    # ———————————————————— بک‌اند ذخیره‌سازی ————————————————————
    def _choose_backend(self):
        if cfg.STORE_HF_TOKEN and cfg.STORE_DATASET:
            return self._hf_backend(cfg.STORE_HF_TOKEN, cfg.STORE_DATASET)
        if cfg.GITHUB_TOKEN and cfg.GITHUB_REPO:
            return self._github_backend(cfg.GITHUB_TOKEN, cfg.GITHUB_REPO, cfg.GITHUB_PATH)
        # فقط برای توسعه/تست: فایل محلی (روی Space موقت است و برای تولید مناسب نیست)
        local_path = os.path.join(tempfile.gettempdir(), self.STORE_FILENAME)
        return self._local_backend(local_path)

    def _hf_backend(self, token: str, repo_id: str):
        from huggingface_hub import hf_hub_download, upload_file
        from huggingface_hub.utils import EntryNotFoundError

        def load_raw() -> Optional[str]:
            try:
                p = hf_hub_download(
                    repo_id=repo_id,
                    filename=self.STORE_FILENAME,
                    repo_type="dataset",
                    token=token,
                    force_download=True,  # همیشه نسخه‌ی تازه، نه کش قدیمی
                )
            except EntryNotFoundError:
                # فایل هنوز ساخته نشده: مخزن تازه است
                return None
            except Exception as e:
                # هر خطای دیگر (دسترسی، شبکه، نام Dataset اشتباه) باید دیده شود
                raise StoreError(
                    f"خواندن Dataset «{repo_id}» ممکن نشد: {type(e).__name__}. "
                    "نام Dataset و دسترسی STORE_HF_TOKEN را بررسی کنید."
                ) from e
            with open(p, "r", encoding="utf-8") as fh:
                return fh.read()

        def save_raw(data: str):
            with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False, encoding="utf-8"
            ) as tmp:
                tmp.write(data)
                tmp_path = tmp.name
            try:
                upload_file(
                    repo_id=repo_id,
                    repo_type="dataset",
                    path_in_repo=self.STORE_FILENAME,
                    path_or_fileobj=tmp_path,
                    token=token,
                    commit_message="update encrypted store",
                )
            except Exception as e:
                raise StoreError(
                    f"ذخیره در Dataset «{repo_id}» ناموفق بود: {type(e).__name__}. "
                    "دسترسی Write توکن STORE_HF_TOKEN را بررسی کنید."
                ) from e
            finally:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

        return load_raw, save_raw

    def _github_backend(self, token: str, repo: str, path: str):
        import requests

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        }
        url = f"https://api.github.com/repos/{repo}/contents/{path}"

        def load_raw() -> Optional[str]:
            r = requests.get(url, headers=headers, timeout=20)
            if r.status_code == 404:
                return None
            if r.status_code != 200:
                raise StoreError(f"خواندن GitHub ناموفق بود (HTTP {r.status_code}).")
            return base64.b64decode(r.json()["content"]).decode("utf-8")

        def save_raw(data: str):
            content = base64.b64encode(data.encode("utf-8")).decode("ascii")
            sha = None
            r = requests.get(url, headers=headers, timeout=20)
            if r.status_code == 200:
                sha = r.json().get("sha")
            body = {"message": "update encrypted store", "content": content}
            if sha:
                body["sha"] = sha
            resp = requests.put(url, headers=headers, json=body, timeout=20)
            if resp.status_code not in (200, 201):
                raise StoreError(f"ذخیره در GitHub ناموفق بود (HTTP {resp.status_code}).")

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
        raw = self._load_raw()
        self._plain, self._hashes, self._admins = [], [], set()
        if not raw or not raw.strip():
            return
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError as e:
            raise StoreError("فایل ذخیره‌ی توکن خراب است (JSON نامعتبر).") from e

        if isinstance(doc, list):  # فرمت قدیمی
            items, admins = doc, []
        else:
            items = doc.get("tokens", [])
            admins = doc.get("admins", [])

        failed = 0
        for item in items:
            try:
                plain = self._fk.decrypt(item["enc"].encode("utf-8")).decode("utf-8")
            except (InvalidToken, KeyError, TypeError, ValueError):
                failed += 1
                continue
            self._plain.append(plain)
            self._hashes.append(item.get("hash") or _token_hash(plain))

        if items and failed == len(items):
            raise StoreError(
                "هیچ توکنی با TOKEN_ENCRYPTION_KEY فعلی باز نشد. "
                "اگر کلید را عوض کرده‌اید، کلید قبلی را برگردانید."
            )
        if failed:
            raise StoreError(
                f"{failed} توکن با کلید فعلی باز نشد. ذخیره تا رفع مشکل متوقف شد "
                "تا داده‌ها بازنویسی نشوند."
            )
        self._admins = {int(x) for x in admins}

    def _save(self):
        doc = {
            "v": 2,
            "admins": sorted(self._admins),
            "tokens": [
                {"hash": h, "enc": self._fk.encrypt(t.encode("utf-8")).decode("utf-8")}
                for t, h in zip(self._plain, self._hashes)
            ],
        }
        self._save_raw(json.dumps(doc, ensure_ascii=False))

    # ———————————————————— ادمین‌ها ————————————————————
    def is_admin_id(self, user_id: int) -> bool:
        return int(user_id) in self._admins

    def add_admin(self, user_id: int):
        self._admins.add(int(user_id))
        self._save()

    # ———————————————————— عملیات توکن ————————————————————
    def reload(self):
        self._load()

    def add(self, token: str) -> bool:
        """افزودن توکن. در صورت تکراری بودن (بر اساس هش) False برمی‌گرداند."""
        token = (token or "").strip()
        if not token:
            return False
        h = _token_hash(token)
        if h in self._hashes:
            return False
        self._plain.append(token)
        self._hashes.append(h)
        self._save()
        return True

    def add_many(self, tokens: List[str]) -> tuple:
        """افزودن چند توکن. خروجی: (تعداد افزوده‌شده، تعداد تکراری)."""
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
        """حذف توکن بر اساس ایندکس (همان شماره‌ی نمایش‌داده‌شده در /tokens)."""
        if index < 0 or index >= len(self._plain):
            return False
        del self._plain[index]
        del self._hashes[index]
        self._save()
        return True

    def count(self) -> int:
        return len(self._plain)

    def plain_tokens(self) -> List[str]:
        """توکن‌های رمزگشایی‌شده (فقط برای استفاده‌ی داخلی)."""
        return list(self._plain)

    def indexed_view(self) -> List[dict]:
        """نمای امن برای نمایش: ایندکس + ۴ رقم آخر (بدون متن توکن)."""
        return [{"id": i, "mask": _mask(t)} for i, t in enumerate(self._plain)]
