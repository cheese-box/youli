import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    model_name: str = ""
    api_key: str = field(default="", repr=False)
    base_url: str = "https://api.openai.com/v1"
    model_timeout: float = 60
    json_mode: bool = True
    max_steps: int = 16
    cdp_url: str = "http://127.0.0.1:9222"
    target_url: str = "http://127.0.0.1:8000/demo/merchant"
    auto_platform: bool = False
    autonomous_contact: bool = False
    vision: bool = False
    extra_urls: tuple[str, ...] = ()
    navigation_selector: str = ""
    search_selector: str = ""
    input_selector: str = "[data-youli-chat-input]"
    send_selector: str = "[data-youli-send]"

    @classmethod
    def load(cls, config_path=None):
        values = {**dotenv_values(ROOT / ".env"), **os.environ}
        saved = {}
        if config_path is not None:
            path = Path(config_path)
            try:
                saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            except (OSError, ValueError, TypeError):
                saved = {}
        # 老版本的演示地址不应继续接管正式案件。保留显式配置的专用站点。
        target = values.get("YOULI_TARGET_URL") or cls.target_url
        mode = values.get("YOULI_PLATFORM_MODE", "").strip().lower()
        if mode not in {"auto", "fixed", ""}:
            raise ValueError("YOULI_PLATFORM_MODE 必须为 auto 或 fixed")
        return cls(
            autonomous_contact=values.get("YOULI_AUTONOMOUS_CONTACT", "false").lower() == "true",
            auto_platform=mode == "auto" or (not mode and target == cls.target_url),
            model_name=saved.get("model_name") or values.get("YOULI_MODEL_NAME", values.get("OPENAI_MODEL", "")),
            api_key=saved.get("api_key") or values.get("YOULI_MODEL_API_KEY", values.get("OPENAI_API_KEY", "")),
            base_url=(saved.get("base_url") or values.get("YOULI_MODEL_BASE_URL", "https://api.openai.com/v1")).rstrip("/"),
            model_timeout=float(values.get("YOULI_MODEL_TIMEOUT", "60")),
            json_mode=values.get("YOULI_MODEL_JSON_MODE", "true").lower() != "false",
            vision=values.get("YOULI_MODEL_VISION", "false").lower() == "true",
            max_steps=max(1, min(32, int(values.get("YOULI_MAX_STEPS", "16")))),
            cdp_url=values.get("YOULI_CDP_URL", "http://127.0.0.1:9222"),
            target_url=target,
            extra_urls=tuple(values.get("YOULI_EXTRA_URLS", "").split()),
            navigation_selector=values.get("YOULI_NAVIGATION_SELECTOR", ""),
            search_selector=values.get("YOULI_SEARCH_SELECTOR", ""),
            input_selector=values.get("YOULI_CHAT_INPUT_SELECTOR", "[data-youli-chat-input]"),
            send_selector=values.get("YOULI_CHAT_SEND_SELECTOR", "[data-youli-send]"),
        )

    @property
    def missing(self):
        missing = []
        if not self.model_name:
            missing.append("YOULI_MODEL_NAME")
        local = urlsplit(self.base_url).hostname in {"localhost", "127.0.0.1", "::1"}
        if not self.api_key and not local:
            missing.append("YOULI_MODEL_API_KEY")
        return missing

    def public(self):
        return {
            "model_configured": not self.missing,
            "model_name": self.model_name,
            "model_service": urlsplit(self.base_url).hostname,
            "base_url": self.base_url,
            "api_key_set": bool(self.api_key),
            "api_key_hint": ("••••" + self.api_key[-4:]) if self.api_key else "",
            "missing": self.missing,
            "target_url": "" if self.auto_platform else self.target_url,
            "auto_platform": self.auto_platform,
            "cdp_url": self.cdp_url,
            "max_steps": self.max_steps,
            "browser_provider": "browser-use",
            "message_confirmation": "plan_scoped" if self.autonomous_contact else "disabled",
            "model_planning": True,
            "order_surface": False,
            "vision": self.vision,
        }

    @staticmethod
    def save_model_config(path, *, model_name, base_url, api_key):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {"model_name": model_name, "base_url": base_url.rstrip("/"), "api_key": api_key},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    def approved_urls(self):
        base = urlsplit(self.target_url)
        for raw in self.extra_urls:
            u = urlsplit(raw)
            if (
                (u.scheme, u.netloc) != (base.scheme, base.netloc)
                or u.fragment
                or u.username
                or u.password
                or "\\" in raw
            ):
                raise ValueError("只允许入口同源的完整页面地址")
        return list(dict.fromkeys([self.target_url, *self.extra_urls]))

    def validate_browser(self):
        self.approved_urls()
        cdp = urlsplit(self.cdp_url)
        if (
            cdp.scheme not in {"http", "https", "ws", "wss"}
            or cdp.hostname not in {"localhost", "127.0.0.1", "::1"}
            or cdp.username
            or cdp.password
        ):
            raise ValueError("CDP 必须是本机地址，不允许远程调试端点")
        target = urlsplit(self.target_url)
        if target.scheme not in {"http", "https"} or not target.hostname:
            raise ValueError("目标页面必须是完整的 HTTP(S) 地址")
        if target.username or target.password or target.fragment:
            raise ValueError("目标地址不能包含登录凭据或片段")
