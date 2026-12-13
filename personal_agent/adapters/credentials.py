"""Per-workspace credentials. Only ciphertext goes to SQLite, never to events."""

import asyncio
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..runtime.store import Conflict, require, uid
from .imap import Mailbox
from .tools import list_repos

HOSTS = {
    "qq.com": "imap.qq.com",
    "foxmail.com": "imap.qq.com",
    "163.com": "imap.163.com",
    "126.com": "imap.126.com",
    "yeah.net": "imap.yeah.net",
    "sina.com": "imap.sina.com",
    "139.com": "imap.139.com",
    "aliyun.com": "imap.aliyun.com",
    "gmail.com": "imap.gmail.com",
}
SERVICES = ("mail", "personal_github")


class Vault:
    def __init__(self, db, account):
        self.db = db
        self.account = account or "agent"
        path = db.execute("PRAGMA database_list").fetchone()[2]
        self.path = Path(path + ".key") if path else None
        self.memory_key = os.urandom(32)
        db.execute(
            "CREATE TABLE IF NOT EXISTS credentials(service TEXT PRIMARY KEY, payload BLOB NOT NULL)"
        )

    def cipher(self, create=False):
        if not self.path:
            return AESGCM(self.memory_key)
        if create and not self.path.exists():
            with os.fdopen(
                os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "wb"
            ) as f:
                f.write(os.urandom(32))
                f.flush()
                os.fsync(f.fileno())
        if self.path.stat().st_mode & 0o077:
            raise PermissionError
        return AESGCM(self.path.read_bytes())

    def load(self, key):
        row = self.db.execute(
            "SELECT payload FROM credentials WHERE service=?", (key,)
        ).fetchone()
        if not row:
            return None
        try:
            data = row[0]
            return json.loads(
                self.cipher().decrypt(
                    data[:12], data[12:], f"{self.account}/{key}".encode()
                )
            )
        except Exception:
            # Never silently substitute a legacy identity for an unreadable binding.
            return {"locked": True}

    def save(self, key, values):
        if values is None:
            self.db.execute("DELETE FROM credentials WHERE service=?", (key,))
            return
        nonce = os.urandom(12)
        try:
            cipher = self.cipher(
                create=not self.db.execute("SELECT 1 FROM credentials").fetchone()
            )
            payload = nonce + cipher.encrypt(
                nonce,
                json.dumps(dict(values, scope=uid())).encode(),
                f"{self.account}/{key}".encode(),
            )
        except Exception:
            raise Conflict("无法加密凭据，请检查服务器密钥及权限") from None
        self.db.execute(
            "INSERT OR REPLACE INTO credentials VALUES(?,?)", (key, payload)
        )


async def verify(key, user, secret):
    require(
        key in SERVICES and secret and secret.isascii() and secret.isprintable(),
        "请检查授权码或令牌",
    )
    if key == "mail":
        host = HOSTS.get(user.rpartition("@")[2].lower())
        require(
            host
            and user.count("@") == 1
            and user.isascii()
            and user.isprintable()
            and not user.startswith("@")
            and " " not in user,
            "请输入支持的邮箱地址",
        )
    try:
        async with asyncio.timeout(25):
            if key == "mail":
                await Mailbox(host, user, secret).sync(None)
                return dict(host=host, user=user, password=secret)
            await list_repos(secret)
            return dict(token=secret)
    except Exception:
        raise Conflict(
            "连接失败，请检查 IMAP 服务和客户端授权码"
            if key == "mail"
            else "连接失败，请检查 GitHub 令牌与仓库读取权限"
        ) from None
