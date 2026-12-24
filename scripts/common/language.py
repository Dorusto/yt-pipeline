# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one place that decides which language a tool reads and writes.

``language.clip`` in the config is the language spoken in the clip (default
``ro``). ``language.publish`` lists the languages of the publish texts, the
first one being the main one; unset, it is the clip language followed by
English. A flag such as ``--language`` beats ``language.clip``.
"""

import re

from common.config import load_config
from common.wordlists import WORDLISTS

DEFAULT_CLIP = "ro"
DEFAULT_SECOND = "en"

NAMES = {
    "ar": "Arabic", "bg": "Bulgarian", "cs": "Czech", "da": "Danish", "de": "German",
    "el": "Greek", "en": "English", "es": "Spanish", "fi": "Finnish", "fr": "French",
    "he": "Hebrew", "hi": "Hindi", "hr": "Croatian", "hu": "Hungarian", "it": "Italian",
    "ja": "Japanese", "ko": "Korean", "nl": "Dutch", "no": "Norwegian", "pl": "Polish",
    "pt": "Portuguese", "ro": "Romanian", "ru": "Russian", "sk": "Slovak",
    "sr": "Serbian", "sv": "Swedish", "th": "Thai", "tr": "Turkish", "uk": "Ukrainian",
    "zh": "Chinese",
}


def language_name(code):
    """The English name of a language code, as prompts and sheets write it."""
    return NAMES.get(code, f"the language with ISO 639 code '{code}'")


def _with_article(name):
    return f"an {name}" if name[0] in "AEIOU" else f"a {name}"


def clip_language(cli_value=None, config=None):
    """The clip's language: the flag, else ``language.clip``, else ``ro``."""
    if cli_value and cli_value != "auto":
        return cli_value
    data = config if config is not None else load_config()
    return (data.get("language") or {}).get("clip") or DEFAULT_CLIP


def publish_languages(config=None):
    """The languages of the publish texts, main one first."""
    data = config if config is not None else load_config()
    configured = (data.get("language") or {}).get("publish")
    if configured:
        return list(configured)
    return list(dict.fromkeys([clip_language(config=data), DEFAULT_SECOND]))


def translation_languages(config=None):
    """The publish languages the subtitles have to be translated into."""
    data = config if config is not None else load_config()
    clip = clip_language(config=data)
    return [code for code in publish_languages(data) if code != clip]


def prompt_values(config=None):
    """The inputs every prompt may name as ``{{key}}``."""
    data = config if config is not None else load_config()
    publish = publish_languages(data)
    main = publish[0]
    second = publish[1] if len(publish) > 1 else ""
    localized = ", ".join(f'"{code}": "…"' for code in publish)
    examples = WORDLISTS.get(main, {}).get("examples") or WORDLISTS["en"]["examples"]
    return {
        **examples,
        "clip_language": language_name(clip_language(config=data)),
        "language": language_name(main),
        "a_language": _with_article(language_name(main)),
        "code": main,
        "code_upper": main.upper(),
        "two": bool(second),
        "second_language": language_name(second) if second else "",
        "second_code": second,
        "second_code_upper": second.upper(),
        "localized_fields": localized,
    }


def render_prompt(text, values):
    """Fill ``{{key}}`` and keep ``{{#key}}...{{/key}}`` blocks only when the key is set."""
    text = re.sub(
        r"\{\{#(\w+)\}\}(.*?)\{\{/\1\}\}",
        lambda match: match.group(2) if values.get(match.group(1)) else "",
        text,
        flags=re.DOTALL,
    )
    return re.sub(
        r"\{\{(\w+)\}\}",
        lambda match: str(values[match.group(1)]) if match.group(1) in values else match.group(0),
        text,
    )


def labels(language):
    """The file labels of a language, English when it has none."""
    return WORDLISTS.get(language, {}).get("labels") or WORDLISTS["en"]["labels"]
