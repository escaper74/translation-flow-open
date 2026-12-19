"""Translation profiles are policy, not separate translation engines."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path


@dataclass(frozen=True, slots=True)
class TranslationProfile:
    profile_id: str
    style_instruction: str
    context: str = ""
    translation: str = ""
    polish: str = ""

    def instruction(self, phase: str) -> str:
        extra = getattr(self, phase)
        return self.style_instruction + ("\n" + extra if extra else "")

    @classmethod
    def from_snapshot(cls, base: str, value: object) -> "TranslationProfile":
        """A task owns its exact text. Editing a local preset cannot change a resume."""
        if (not isinstance(value, dict) or set(value) != {"style", "context", "translation", "polish"}
                or not all(isinstance(item, str) for item in value.values()) or not value["style"].strip()):
            raise ValueError("提示词必须包含通用风格、语境、初译与精修四个文本字段，通用风格不能为空")
        text = json.dumps([base, value], ensure_ascii=False, sort_keys=True)
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        return cls(f"custom_{key}", value["style"], value["context"], value["translation"], value["polish"])


# v1 tasks without a snapshot retain their original profile and cache identity.
PROFILES = {
    name: TranslationProfile(name, values["style"], values["context"], values["translation"], values["polish"])
    for name, values in json.loads(Path(__file__).with_name("prompts.v1.json").read_text(encoding="utf-8")).items()
}


def get_profile(profile_id: str) -> TranslationProfile:
    try:
        return PROFILES[profile_id]
    except KeyError as exc:
        raise ValueError(
            f"unknown translation profile {profile_id!r}; choose one of {sorted(PROFILES)}"
        ) from exc
