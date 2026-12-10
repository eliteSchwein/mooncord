"""Slash command names and descriptions from the locale files.

The `[language] commands` locale provides the default names and descriptions,
as in the TypeScript version. Every other locale file is sent along as Discord
localizations, so users see the commands in their client's language.
Locale keys follow the command path: `commands.<key>.command`,
`commands.<key>.options.<sub>.name`, `commands.<key>.options.<param>.description`, ...
"""

import re

import discord
from discord import app_commands
from discord.app_commands import locale_str

from .config import LOCALES_DIR, section
from .locale import _load, lookup

NAME = re.compile(r"^[-_\w]{1,32}$")
# Locale files that are not the default become Discord localizations.
DISCORD_LOCALES = {"de": [discord.Locale.german], "nl": [discord.Locale.dutch]}


def available_languages() -> list[str]:
    return sorted(path.stem for path in LOCALES_DIR.glob("*.json"))


class CommandText:
    def __init__(self, sections: dict) -> None:
        self.language = section(sections, "language").get("commands") or "en"
        self.languages = {language: _load(language) for language in available_languages()}
        self.default = self.languages.get(self.language) or self.languages.get("en", {})
        self.fallback = self.languages.get("en", {})

    def get(self, key: str, fallback: str) -> str:
        for data in (self.default, self.fallback):
            value = lookup(data, key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return fallback

    def name(self, key: str, fallback: str) -> locale_str:
        value = self.get(key, fallback).lower()
        return locale_str(value if NAME.fullmatch(value) else fallback, key=key)

    def description(self, key: str, fallback: str) -> locale_str:
        return locale_str(self.get(key, fallback)[:100], key=key)


class LocaleTranslator(app_commands.Translator):
    def __init__(self, text: CommandText) -> None:
        self.text = text
        self.locales: dict[discord.Locale, dict] = {}
        for language, locales in DISCORD_LOCALES.items():
            if language != text.language and language in text.languages:
                for locale in locales:
                    self.locales[locale] = text.languages[language]
        if text.language != "en" and "en" in text.languages:
            for locale in (discord.Locale.american_english, discord.Locale.british_english):
                self.locales[locale] = text.languages["en"]

    async def translate(
        self, string: locale_str, locale: discord.Locale, context: app_commands.TranslationContextTypes
    ) -> str | None:
        data = self.locales.get(locale)
        key = string.extras.get("key")
        if data is None or not key:
            return None
        value = lookup(data, key)
        if not isinstance(value, str) or not value.strip():
            return None
        value = value.strip()
        if context.location in {
            app_commands.TranslationContextLocation.command_name,
            app_commands.TranslationContextLocation.group_name,
            app_commands.TranslationContextLocation.parameter_name,
        }:
            value = value.lower()
            return value if NAME.fullmatch(value) else None
        return value[:100]


def localize_parameters(text: CommandText, command: app_commands.Command, key: str) -> None:
    """Attach locale keys to a command's parameters (discord.py has no public setter after creation)."""
    for name, parameter in command._params.items():
        parameter_key = f"{key}.options.{name}"
        parameter._rename = text.name(f"{parameter_key}.name", parameter.display_name)
        current = parameter.description if isinstance(parameter.description, str) else "…"
        fallback = current if current != "…" else name.replace("_", " ").capitalize()
        parameter.description = text.description(f"{parameter_key}.description", fallback)
