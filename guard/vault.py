"""A single device's encrypted Telegram authorizations. Never opened by the bot."""

import base64
import hashlib
import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .protocol import MAX_ACCOUNTS, is_password

_MAGIC = b"TGV1"


@dataclass
class Profile:
    user_id: int
    session: str = field(repr=False)


@dataclass
class Vault:
    path: Path
    salt: bytes = field(repr=False)
    cipher: Fernet = field(repr=False)
    bot_id: int
    owner_id: int | None = None
    profiles: list[Profile] = field(default_factory=list)
    sos_hash: str | None = field(default=None, repr=False)

    @staticmethod
    def _cipher(password: str, salt: bytes) -> Fernet:
        kdf = Scrypt(salt=salt, length=32, n=2**16, r=8, p=1)
        return Fernet(base64.urlsafe_b64encode(kdf.derive(password.encode())))

    @classmethod
    def create(cls, path: Path, password: str, bot_id: int) -> "Vault":
        if path.exists():
            raise ValueError("Хранилище уже создано. Для добавления используйте link.")
        if len(password) < 12:
            raise ValueError("Для хранилища нужен пароль длиной от 12 символов.")
        salt = secrets.token_bytes(16)
        return cls(path, salt, cls._cipher(password, salt), bot_id)

    @classmethod
    def unlock(cls, path: Path, password: str) -> "Vault":
        data = path.read_bytes()
        if not data.startswith(_MAGIC) or len(data) < 21:
            raise ValueError("Хранилище повреждено или имеет другую версию.")
        salt = data[4:20]
        cipher = cls._cipher(password, salt)
        try:
            info = json.loads(cipher.decrypt(data[20:]))
        except InvalidToken:
            raise ValueError("Неверный пароль хранилища или файл был изменён.") from None
        profiles = [Profile(**item) for item in info["profiles"]]
        return cls(path, salt, cipher, info["bot"], info["owner"], profiles, info["sos"])

    def save(self) -> None:
        data = json.dumps(
            {
                "bot": self.bot_id,
                "owner": self.owner_id,
                "profiles": [asdict(profile) for profile in self.profiles],
                "sos": self.sos_hash,
            }
        ).encode()
        blob = _MAGIC + self.salt + self.cipher.encrypt(data)
        with NamedTemporaryFile(dir=self.path.parent, delete=False) as temp:
            try:
                temp.write(blob)
                temp.flush()
                os.fsync(temp.fileno())
                temp.close()
                os.replace(temp.name, self.path)
            finally:
                Path(temp.name).unlink(missing_ok=True)

    def find(self, uid: int) -> Profile:
        for profile in self.profiles:
            if uid == profile.user_id:
                return profile
        raise ValueError("Такого аккаунта нет в хранилище.")

    def add(self, profile: Profile) -> None:
        if any(p.user_id == profile.user_id for p in self.profiles):
            raise ValueError("Аккаунт уже добавлен.")
        if len(self.profiles) >= MAX_ACCOUNTS:
            raise ValueError(f"В одном хранилище допускается до {MAX_ACCOUNTS} аккаунтов.")
        if not self.profiles:
            self.owner_id = profile.user_id
        self.profiles.append(profile)
        self.sos_hash = None
        self.save()

    def remove(self, profile: Profile) -> None:
        self.profiles.remove(profile)
        # Never promote another account implicitly if the controller disappears.
        if profile.user_id == self.owner_id:
            self.owner_id = None
        self.sos_hash = None
        self.save()

    def set_owner(self, uid: int) -> None:
        profile = self.find(uid)
        self.profiles.remove(profile)
        self.profiles.insert(0, profile)
        self.owner_id = uid
        self.sos_hash = None
        self.save()

    def sos_ready(self, live: bool) -> bool:
        return bool(self.sos_hash and self.sos_hash.startswith("SOS:" if live else "TEST:"))

    def issue_password(self, *, live: bool) -> str:
        if not self.owner_id:
            raise ValueError("Сначала назначьте управляющий аккаунт.")
        code = base64.b32encode(secrets.token_bytes(13)).decode("ascii")[:20]
        prefix = "SOS" if live else "TEST"
        password = prefix + "-" + "-".join(code[i : i + 5] for i in range(0, 20, 5))
        # This is a generated 100-bit random token, never a human-chosen PIN.
        self.sos_hash = prefix + ":" + hashlib.sha256(password.encode()).hexdigest()
        self.save()
        return password

    def consume_password(self, text: str, *, live: bool) -> bool:
        if not is_password(text, live=live) or not self.sos_ready(live):
            return False
        if not secrets.compare_digest(
            hashlib.sha256(text.encode()).hexdigest(), self.sos_hash.split(":")[1]
        ):
            return False
        # Persist consumption before the first request, including in test mode.
        self.sos_hash = None
        self.save()
        return True
