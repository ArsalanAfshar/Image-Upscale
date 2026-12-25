"""تست دسترسی: کاربر عادی هیچ امکان مدیریتی را نمی‌بیند."""

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["TOKEN_ENCRYPTION_KEY"] = "test-master-key-1234567890-secure"
os.environ["ADMIN_SECRET"] = "secret-for-test-only"

import bot.config as cfg
import bot.telegram as tg


def test_non_admin_help_has_no_admin_commands():
    out = asyncio.run(tg.handle_command("/help", 999999))
    for word in ("/tokens", "/addtoken", "/deltoken", "/counter", "/status"):
        assert word not in out


def test_non_admin_admin_command_gets_plain_help():
    out = asyncio.run(tg.handle_command("/tokens", 999999))
    assert out == tg.HELP_TEXT


def test_no_admin_secret_means_nobody_is_admin():
    original = cfg.ADMIN_SECRET
    try:
        cfg.ADMIN_SECRET = ""
        assert tg.is_admin(123) is False
    finally:
        cfg.ADMIN_SECRET = original
