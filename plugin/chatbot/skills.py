# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Minimal skills support, starting with the humanizer (inspired by Hermes-agent).

The primary delivery mechanism is **ambient prompt injection** (see get_chat_system_prompt_for_document),
exactly like memory injection. This gives the model the rules "for free"
during any writing or document work without a separate tool call.

Users can turn the skill on/off via Settings; the guidance always uses the built-in default.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import re
import time

from plugin.framework import config as framework_config
from plugin.framework.prompts import fenced_data_block

log = logging.getLogger(__name__)

# Compact, high-signal default for WriterAgent / office documents.
# Derived from the Hermes humanizer patterns (MIT) but trimmed and tuned for
# professional writing, apply_content workflows, and avoiding AI slop
# while preserving meaning and document intent.
HUMANIZER_GUIDANCE = """Core goal: Remove common AI tells and give the prose natural rhythm and specific, concrete wording.

Key rules (prioritized for office/professional writing; apply silently):
- Vary sentence length and structure naturally. Mix short punchy sentences with longer ones.
- Be specific and concrete. Replace vague claims ("vibrant", "crucial", "testament to") with real details.
- Use simple verbs: prefer "is", "has", "shows" over "serves as", "functions as", "underscores", "highlights its importance".
- Remove promotional / inflated language and "AI vocabulary": pivotal, enduring, landscape (abstract), fostering, showcasing, groundbreaking (when figurative), etc.
- Eliminate formulaic structures: reflexive three-item lists, "not only X but Y", excessive em-dashes, bolded inline headers, emojis in body text.
- Drop chatbot artifacts: "Great question!", "I hope this helps", "Let me know if...", "In conclusion, the future looks bright".
- Avoid hedging and weasel words when you have evidence. Say what you mean directly.
- Preserve the user's intended meaning and any existing document style. Do not over-polish or change voice unless asked.

If the user provides a personal writing sample or style preference, match that rhythm and word choice instead of the generic "natural" voice.
"""

# Scope rules sit on the heading rather than in HUMANIZER_GUIDANCE so the guidance body stays a
# generic style list; the heading decides where it applies (document prose, not chat replies).
HUMANIZER_PROMPT_HEADING = (
    "[HUMANIZER GUIDANCE — user-enabled; for prose you write or rewrite in the document (body, cell, slide, or shape); "
    "not chat replies or minimal \"fix this\" corrections (spelling/grammar in the current sentence).]"
)


def format_humanizer_guidance_prompt_block() -> str:
    """Return fenced humanizer guidance if enabled in settings, else empty string."""
    try:
        if framework_config.get_config("chatbot.humanizer_enabled"):
            return fenced_data_block(
                HUMANIZER_PROMPT_HEADING,
                HUMANIZER_GUIDANCE.strip(),
                tag="humanizer",
            )
    except Exception:
        log.exception("Failed to inject humanizer guidance")
    return ""


# ── Agent skills (@mentions) ─────────────────────────────────────────
# Skills live in ~/.agent/skills (and the plural ~/.agents/skills dirs other
# harnesses use), one directory per skill with a SKILL.md whose YAML
# frontmatter carries name/description. Typing "@" in the Ask box completes
# skill names; at send time each @mention expands to the skill body.


@dataclass(frozen=True)
class AgentSkill:
    """One discovered agent skill (name/description from SKILL.md frontmatter)."""

    name: str
    description: str
    path: Path


_SKILL_RELATIVE_DIRS = (".agent/skills", ".agents/skills")
_SKILL_CACHE_TTL_SEC = 30.0
_skills_cache: tuple[float, tuple[AgentSkill, ...]] | None = None

_MENTION_RE = re.compile(r"(^|\s)@([\w.-]+)")
_MENTION_AT_END_RE = re.compile(r"(?:^|\s)@([\w.-]*)$")


def _parse_skill_md(path: Path) -> AgentSkill | None:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    name = path.parent.name
    description = ""
    lines = text.splitlines()
    body_start = 0
    if lines and lines[0].strip() == "---":
        for idx, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                body_start = idx + 1
                break
            key, sep, value = line.partition(":")
            if not sep:
                continue
            value = value.strip().strip('"').strip("'")
            if key.strip() == "name" and value:
                name = value
            elif key.strip() == "description":
                description = value
    if not description:
        for line in lines[body_start:]:
            stripped = line.strip().lstrip("#").strip()
            if stripped:
                description = stripped
                break
    return AgentSkill(name=name, description=description, path=path)


def discover_agent_skills(dirs: list[Path] | tuple[Path, ...] | None = None) -> list[AgentSkill]:
    """All skills under the user skill dirs (first dir wins per name), cached briefly."""
    global _skills_cache
    if dirs is None:
        now = time.monotonic()
        if _skills_cache is not None and now - _skills_cache[0] < _SKILL_CACHE_TTL_SEC:
            return list(_skills_cache[1])
        roots = [Path.home() / rel for rel in _SKILL_RELATIVE_DIRS]
    else:
        roots = [Path(d) for d in dirs]
    found: dict[str, AgentSkill] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for skill_md in sorted(root.glob("*/SKILL.md")):
            skill = _parse_skill_md(skill_md)
            if skill is not None and skill.name not in found:
                found[skill.name] = skill
    result = tuple(found.values())
    if dirs is None:
        _skills_cache = (time.monotonic(), result)
    return list(result)


def filter_agent_skills(prefix: str, skills: list[AgentSkill] | None = None) -> list[AgentSkill]:
    """Skills matching prefix: name-prefix first, then name/description substring, name order in each group."""
    items = discover_agent_skills() if skills is None else list(skills)
    needle = prefix.lower()

    def rank(skill: AgentSkill) -> tuple[int, str] | None:
        name = skill.name.lower()
        if name.startswith(needle):
            return (0, name)
        if needle in name:
            return (1, name)
        if needle in skill.description.lower():
            return (2, name)
        return None

    ranked = sorted((entry for skill in items if (entry := rank(skill)) is not None))
    by_rank_name = {skill.name.lower(): skill for skill in items}
    return [by_rank_name[name] for _group, name in ranked]


def read_skill_body(skill: AgentSkill) -> str:
    """SKILL.md content with the YAML frontmatter stripped."""
    try:
        text = skill.path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for idx, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                return "\n".join(lines[idx + 1 :]).strip()
    return text.strip()


def mention_token_at_end(text: str) -> tuple[int, str] | None:
    """(index of "@", partial name) when text ends with an @mention token, else None."""
    match = _MENTION_AT_END_RE.search(text)
    if match is None:
        return None
    return (match.start(1) - 1, match.group(1))


def expand_skill_mentions(text: str, skills: list[AgentSkill] | None = None) -> str:
    """Replace @skill mentions with fenced SKILL.md bodies; unknown @tokens stay as-is."""
    if "@" not in text:
        return text
    by_name = {s.name.lower(): s for s in (discover_agent_skills() if skills is None else skills)}
    if not by_name:
        return text

    def _repl(match: re.Match[str]) -> str:
        skill = by_name.get(match.group(2).lower())
        if skill is None:
            return match.group(0)
        return match.group(1) + fenced_data_block(f"SKILL @{skill.name}", read_skill_body(skill), tag="agent-skill")

    return _MENTION_RE.sub(_repl, text)
