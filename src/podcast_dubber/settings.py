from __future__ import annotations

import base64
import ctypes
import getpass
import json
import sys
import threading
from pathlib import Path
from typing import Any

from .core import WorkflowError, atomic_write_json


DEFAULT_SETTINGS: dict[str, Any] = {
    "qwen_host": "",
    "deepseek_host": "https://api.deepseek.com",
    "translation_provider": "deepseek",
    "translation_model": "deepseek-v4-flash",
    "speaker_diarization_enabled": True,
    "speaker_identity_enabled": True,
    "expected_speakers": 0,
    "voice_primary": "auto",
    "voice_secondary": "auto",
    "separation": "auto",
    "voice_volume": 1.10,
    "background_volume": 1.0,
    "limiter": 0.85,
    "voice_loudness_enabled": True,
    "voice_target_lufs": -18.0,
    "voice_true_peak_db": -1.5,
    "preserve_tts_speed": True,
    "tts_speech_rate": 1.0,
    "original_ducking_level": 0.10,
    "duck_fade_seconds": 0.35,
    "voice_clone_mode": "off",
    "voice_clone_authorized": False,
}

KEYCHAIN_SERVICES = {
    "qwen": "com.local.podcast-dubber.qwen",
    "deepseek": "com.local.podcast-dubber.deepseek",
}


def _validated_preferences(value: dict[str, Any]) -> dict[str, Any]:
    result = dict(DEFAULT_SETTINGS)
    result.update({key: value[key] for key in DEFAULT_SETTINGS if key in value})
    if result["translation_provider"] not in {"deepseek", "qwen"}:
        raise WorkflowError("无效的翻译供应商设置")
    allowed_models = {
        "deepseek": {"deepseek-v4-flash", "deepseek-v4-pro"},
        "qwen": {"qwen-plus"},
    }
    if result["translation_model"] not in allowed_models[result["translation_provider"]]:
        raise WorkflowError("翻译模型与供应商不匹配")
    if result["separation"] not in {"auto", "demucs", "center-cancel", "frequency-gate", "silence"}:
        raise WorkflowError("无效的人声分离设置")
    if not isinstance(result["voice_loudness_enabled"], bool):
        raise WorkflowError("响度统一开关必须是布尔值")
    if not isinstance(result["preserve_tts_speed"], bool):
        raise WorkflowError("保持中文原速开关必须是布尔值")
    if not isinstance(result["speaker_diarization_enabled"], bool):
        raise WorkflowError("说话人分离开关必须是布尔值")
    if not isinstance(result["speaker_identity_enabled"], bool):
        raise WorkflowError("跨期声纹匹配开关必须是布尔值")
    if result["voice_clone_mode"] not in {"off", "qwen", "local"}:
        raise WorkflowError("无效的声音克隆模式")
    if not isinstance(result["voice_clone_authorized"], bool):
        raise WorkflowError("声音克隆授权开关必须是布尔值")
    try:
        result["expected_speakers"] = int(result["expected_speakers"])
    except (TypeError, ValueError) as exc:
        raise WorkflowError("预计说话人数必须是整数") from exc
    if result["expected_speakers"] not in {0, *range(2, 101)}:
        raise WorkflowError("预计说话人数必须为自动或 2 到 100")
    for key in ("qwen_host", "deepseek_host", "voice_primary", "voice_secondary"):
        if not isinstance(result[key], str) or len(result[key]) > 500:
            raise WorkflowError("设置中包含无效文本")
    for key, low, high in (
        ("voice_volume", 0, 4),
        ("background_volume", 0, 4),
        ("limiter", 0.1, 1),
        ("voice_target_lufs", -30, -12),
        ("voice_true_peak_db", -9, 0),
        ("original_ducking_level", 0, 1),
        ("duck_fade_seconds", 0.05, 2),
        ("tts_speech_rate", 0.5, 2),
    ):
        try:
            result[key] = float(result[key])
        except (TypeError, ValueError) as exc:
            raise WorkflowError("混音设置必须是数字") from exc
        if not low <= result[key] <= high:
            raise WorkflowError("混音设置超出允许范围")
    return result


class MacOSKeychain:
    """Minimal Security.framework wrapper that keeps secrets out of process arguments."""

    ITEM_NOT_FOUND = -25300

    def __init__(self, account: str | None = None):
        if sys.platform != "darwin":
            raise WorkflowError("安全保存密钥需要 macOS 钥匙串")
        self.account = (account or getpass.getuser()).encode("utf-8")
        self.security = ctypes.CDLL(
            "/System/Library/Frameworks/Security.framework/Security"
        )
        self.core_foundation = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        self._configure()

    def _configure(self) -> None:
        c_u32 = ctypes.c_uint32
        c_void = ctypes.c_void_p
        c_char = ctypes.c_char_p
        self.security.SecKeychainFindGenericPassword.argtypes = [
            c_void, c_u32, c_char, c_u32, c_char,
            ctypes.POINTER(c_u32), ctypes.POINTER(c_void), ctypes.POINTER(c_void),
        ]
        self.security.SecKeychainFindGenericPassword.restype = ctypes.c_int32
        self.security.SecKeychainAddGenericPassword.argtypes = [
            c_void, c_u32, c_char, c_u32, c_char, c_u32, c_void,
            ctypes.POINTER(c_void),
        ]
        self.security.SecKeychainAddGenericPassword.restype = ctypes.c_int32
        self.security.SecKeychainItemModifyAttributesAndData.argtypes = [
            c_void, c_void, c_u32, c_void,
        ]
        self.security.SecKeychainItemModifyAttributesAndData.restype = ctypes.c_int32
        self.security.SecKeychainItemDelete.argtypes = [c_void]
        self.security.SecKeychainItemDelete.restype = ctypes.c_int32
        self.security.SecKeychainItemFreeContent.argtypes = [c_void, c_void]
        self.security.SecKeychainItemFreeContent.restype = ctypes.c_int32
        self.core_foundation.CFRelease.argtypes = [c_void]
        self.core_foundation.CFRelease.restype = None

    def _find(self, service: str) -> tuple[int, bytes | None, ctypes.c_void_p]:
        service_bytes = service.encode("utf-8")
        password_length = ctypes.c_uint32()
        password_data = ctypes.c_void_p()
        item = ctypes.c_void_p()
        status = self.security.SecKeychainFindGenericPassword(
            None,
            len(service_bytes),
            service_bytes,
            len(self.account),
            self.account,
            ctypes.byref(password_length),
            ctypes.byref(password_data),
            ctypes.byref(item),
        )
        if status != 0:
            return status, None, item
        try:
            value = ctypes.string_at(password_data, password_length.value)
        finally:
            self.security.SecKeychainItemFreeContent(None, password_data)
        return status, value, item

    def get(self, service: str) -> str | None:
        status, value, item = self._find(service)
        try:
            if status == self.ITEM_NOT_FOUND:
                return None
            if status != 0 or value is None:
                raise WorkflowError(f"无法读取 macOS 钥匙串（状态 {status}）")
            return value.decode("utf-8")
        finally:
            if item:
                self.core_foundation.CFRelease(item)

    def set(self, service: str, value: str) -> None:
        if not value:
            raise WorkflowError("不能保存空密钥")
        status, _, item = self._find(service)
        value_bytes = value.encode("utf-8")
        try:
            if status == 0 and item:
                result = self.security.SecKeychainItemModifyAttributesAndData(
                    item,
                    None,
                    len(value_bytes),
                    ctypes.cast(ctypes.c_char_p(value_bytes), ctypes.c_void_p),
                )
            elif status == self.ITEM_NOT_FOUND:
                service_bytes = service.encode("utf-8")
                created_item = ctypes.c_void_p()
                result = self.security.SecKeychainAddGenericPassword(
                    None,
                    len(service_bytes),
                    service_bytes,
                    len(self.account),
                    self.account,
                    len(value_bytes),
                    ctypes.cast(ctypes.c_char_p(value_bytes), ctypes.c_void_p),
                    ctypes.byref(created_item),
                )
                if created_item:
                    self.core_foundation.CFRelease(created_item)
            else:
                raise WorkflowError(f"无法访问 macOS 钥匙串（状态 {status}）")
            if result != 0:
                raise WorkflowError(f"无法保存到 macOS 钥匙串（状态 {result}）")
        finally:
            if item:
                self.core_foundation.CFRelease(item)

    def delete(self, service: str) -> None:
        status, _, item = self._find(service)
        try:
            if status == self.ITEM_NOT_FOUND:
                return
            if status != 0 or not item:
                raise WorkflowError(f"无法访问 macOS 钥匙串（状态 {status}）")
            result = self.security.SecKeychainItemDelete(item)
            if result != 0:
                raise WorkflowError(f"无法从 macOS 钥匙串删除密钥（状态 {result}）")
        finally:
            if item:
                self.core_foundation.CFRelease(item)


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_ulong),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(data: bytes) -> bytes:
    blob_in = _DATA_BLOB(
        len(data),
        ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)),
    )
    blob_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise WorkflowError("Windows DPAPI 加密失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    blob_in = _DATA_BLOB(
        len(data),
        ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)),
    )
    blob_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise WorkflowError("Windows DPAPI 解密失败（密文可能属于其他 Windows 用户）")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


class WindowsSecretStore:
    """DPAPI-backed secret store: values are encrypted for the current Windows user.

    Ciphertext is base64-encoded into a small JSON file next to the regular
    settings file, mirroring the MacOSKeychain get/set/delete interface.
    """

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()

    def _load(self) -> dict[str, str]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return {key: str(item) for key, item in value.items()} if isinstance(value, dict) else {}

    def get(self, service: str) -> str | None:
        with self._lock:
            encoded = self._load().get(service)
            if not encoded:
                return None
            try:
                return _dpapi_unprotect(base64.b64decode(encoded)).decode("utf-8")
            except (ValueError, OSError, UnicodeDecodeError, WorkflowError):
                return None

    def set(self, service: str, value: str) -> None:
        with self._lock:
            data = self._load()
            data[service] = base64.b64encode(_dpapi_protect(value.encode("utf-8"))).decode("ascii")
            atomic_write_json(self.path, data)

    def delete(self, service: str) -> None:
        with self._lock:
            data = self._load()
            if service in data:
                data.pop(service)
                atomic_write_json(self.path, data)


class SessionOnlySecretStore:
    """Fallback for platforms without a supported secure store."""

    def get(self, service: str) -> str | None:
        return None

    def set(self, service: str, value: str) -> None:
        raise WorkflowError("当前系统不支持安全保存密钥，密钥仅保留在本次运行的内存中")

    def delete(self, service: str) -> None:
        return None


class SettingsStore:
    def __init__(self, root: Path, keychain: Any | None = None):
        self.path = root.resolve() / "work" / ".podcast-dubber-settings.json"
        if keychain is not None:
            self.keychain = keychain
        elif sys.platform == "darwin":
            self.keychain = MacOSKeychain()
        elif sys.platform == "win32":
            self.keychain = WindowsSecretStore(self.path.with_name(".podcast-dubber-secrets.json"))
        else:
            self.keychain = SessionOnlySecretStore()
        self.session_keys: dict[str, str] = {}
        self._lock = threading.RLock()

    def preferences(self) -> dict[str, Any]:
        with self._lock:
            value = dict(DEFAULT_SETTINGS)
            if self.path.exists():
                try:
                    stored = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(stored, dict):
                        value.update({key: stored[key] for key in DEFAULT_SETTINGS if key in stored})
                except (OSError, json.JSONDecodeError):
                    pass
            return value

    def get_key(self, provider: str) -> str | None:
        if provider not in KEYCHAIN_SERVICES:
            raise WorkflowError("未知的密钥供应商")
        with self._lock:
            if self.session_keys.get(provider):
                return self.session_keys[provider]
        return self.keychain.get(KEYCHAIN_SERVICES[provider])

    def public(self) -> dict[str, Any]:
        result = self.preferences()
        keys = {}
        with self._lock:
            for provider, service in KEYCHAIN_SERVICES.items():
                persisted = bool(self.keychain.get(service))
                session = bool(self.session_keys.get(provider))
                keys[provider] = {
                    "configured": persisted or session,
                    "storage": "keychain" if persisted else "session" if session else "none",
                }
        result["keys"] = keys
        result["keychain_available"] = sys.platform in {"darwin", "win32"}
        return result

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        preferences = self.preferences()
        incoming = payload.get("preferences")
        if isinstance(incoming, dict):
            preferences = _validated_preferences({**preferences, **incoming})
            atomic_write_json(self.path, preferences)
        save_to_keychain = payload.get("save_to_keychain") is True
        with self._lock:
            for provider in KEYCHAIN_SERVICES:
                value = str(payload.get(f"{provider}_api_key", "")).strip()
                if value:
                    self.session_keys[provider] = value
                    if save_to_keychain:
                        self.keychain.set(KEYCHAIN_SERVICES[provider], value)
                if payload.get(f"clear_{provider}_key") is True:
                    self.session_keys.pop(provider, None)
                    self.keychain.delete(KEYCHAIN_SERVICES[provider])
        return self.public()
