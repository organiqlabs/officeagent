"""Tests for the built-in humanizer skill guidance."""

import builtins
from unittest.mock import patch

from plugin.chatbot.skills import HUMANIZER_GUIDANCE, format_humanizer_guidance_prompt_block


def test_format_humanizer_guidance_uses_builtin_and_ignores_stale_skill_md(tmp_path):
    stale_skill = tmp_path / "skills" / "humanizer" / "SKILL.md"
    stale_skill.parent.mkdir(parents=True)
    stale_content = "When revising via apply_document_content, use first person and opinions."
    stale_skill.write_text(stale_content, encoding="utf-8")

    opened_paths: list[str] = []
    real_open = builtins.open

    def tracking_open(file, *args, **kwargs):
        opened_paths.append(str(file))
        return real_open(file, *args, **kwargs)

    with (
        patch("plugin.framework.config.get_config", side_effect=lambda key: key == "chatbot.humanizer_enabled"),
        patch("plugin.framework.config.user_config_dir", return_value=str(tmp_path)),
        patch("builtins.open", side_effect=tracking_open),
    ):
        block = format_humanizer_guidance_prompt_block()

    assert HUMANIZER_GUIDANCE.strip() in block
    assert block.lower().count("chat replies") == 1
    assert stale_content not in block
    assert "apply_document_content" not in block
    assert not any(path.endswith("SKILL.md") for path in opened_paths)
    assert stale_skill.read_text(encoding="utf-8") == stale_content


def _write_skill(root, dirname, name, description, body):
    skill_md = root / dirname / "SKILL.md"
    skill_md.parent.mkdir(parents=True, exist_ok=True)
    skill_md.write_text(f"---\nname: {name}\ndescription: {description}\n---\n# Heading\n\n{body}\n", encoding="utf-8")
    return skill_md


def test_discover_agent_skills_parses_frontmatter_and_first_dir_wins(tmp_path):
    from plugin.chatbot.skills import discover_agent_skills

    first = tmp_path / "one"
    second = tmp_path / "two"
    _write_skill(first, "alpha", "alpha-tdd", "Alpha from one", "Body one.")
    _write_skill(second, "alpha", "alpha-tdd", "Alpha from two", "Body two.")
    _write_skill(second, "beta", "beta-debug", "Beta desc", "Beta body.")

    skills = discover_agent_skills(dirs=[first, second])
    by_name = {s.name: s for s in skills}
    assert set(by_name) == {"alpha-tdd", "beta-debug"}
    assert by_name["alpha-tdd"].description == "Alpha from one"


def test_expand_skill_mentions_replaces_known_and_keeps_unknown(tmp_path):
    from plugin.chatbot.skills import discover_agent_skills, expand_skill_mentions

    _write_skill(tmp_path, "demo", "demo", "Demo skill", "Demo body text.")
    skills = discover_agent_skills(dirs=[tmp_path])

    out = expand_skill_mentions("use @demo and @unknown, mail user@demo here", skills)
    assert "Demo body text." in out
    assert "<<<agent-skill>>>" in out
    assert "@unknown" in out
    assert "user@demo" in out


def test_mention_token_at_end_requires_word_boundary():
    from plugin.chatbot.skills import mention_token_at_end

    assert mention_token_at_end("hello @td") == (6, "td")
    assert mention_token_at_end("hello @td ") is None
    assert mention_token_at_end("mail me@x") is None
    assert mention_token_at_end("plain text") is None
