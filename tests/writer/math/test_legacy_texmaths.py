# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for legacy TexMaths/OOoLatex argument parsing and shape reading."""

from types import SimpleNamespace

from plugin.writer.math.legacy_texmaths import parse_texmaths_args, read_legacy_tex


class TestParseTexmathsArgs:
    def test_seven_field_current_format(self):
        # The payload shape seen in real TexMaths .odt content.xml.
        args = r" TexMaths 8§display§{ \Omega, F, P : F \to [0,1] }§svg§600§FALSE§ "
        assert parse_texmaths_args(args) == (r"{ \Omega, F, P : F \to [0,1] }", True, None, "svg")

    def test_seven_field_with_name_and_inline(self):
        assert parse_texmaths_args("12§inline§x+1§png§300§TRUE§eq-1") == ("x+1", False, "eq-1", "png")

    def test_six_field_without_name(self):
        assert parse_texmaths_args("12§display§x+1§svg§600§FALSE") == ("x+1", True, None, "svg")

    def test_three_field_pre_v039(self):
        assert parse_texmaths_args("10§inline§x+1") == ("x+1", False, None, None)

    def test_invalid_field_counts(self):
        for args in ("", "only-one", "a§b", "a§b§c§d", "a§b§c§d§e", "a§b§c§d§e§f§g§h"):
            assert parse_texmaths_args(args) is None, args

    def test_empty_code_rejected(self):
        assert parse_texmaths_args("12§display§ §§svg§600§FALSE§") is None


class _FakeUda:
    def __init__(self, entries):
        self._entries = entries

    def hasByName(self, key):
        return key in self._entries

    def getByName(self, key):
        value = self._entries[key]
        return SimpleNamespace(Name=key, Value=value)


def _shape(title="", description="", uda=None):
    props = {"Title": title, "Description": description, "UserDefinedAttributes": uda}
    return SimpleNamespace(getPropertyValue=lambda key: props[key])


class TestReadLegacyTex:
    def test_title_description_path(self):
        shape = _shape(title="TexMaths", description="12§display§x+1§svg§600§FALSE§")
        tex = read_legacy_tex(shape)
        assert tex is not None
        assert (tex.latex, tex.display_block, tex.source) == ("x+1", True, "texmaths")

    def test_uda_texmathsargs_wins_over_title(self):
        shape = _shape(title="TexMaths", description="12§inline§from-title§svg§600§FALSE§", uda=_FakeUda({"TexMathsArgs": "12§display§from-uda§png§300§TRUE§"}))
        tex = read_legacy_tex(shape)
        assert tex is not None
        assert (tex.latex, tex.source) == ("from-uda", "texmaths")

    def test_uda_ooolatexargs_source_label(self):
        shape = _shape(uda=_FakeUda({"OOoLatexArgs": "10§inline§y=2"}))
        tex = read_legacy_tex(shape)
        assert tex is not None
        assert (tex.latex, tex.source, tex.display_block) == ("y=2", "ooolatex", False)

    def test_uda_propertyvalue_and_raw_string_entries(self):
        shape = _shape(uda=_FakeUda({"TexMathsArgs": "10§display§z"}))
        assert read_legacy_tex(shape).latex == "z"

    def test_no_metadata(self):
        assert read_legacy_tex(_shape()) is None
        assert read_legacy_tex(_shape(title="Figure 1", description="12§display§x+1§svg§600§FALSE§")) is None
        assert read_legacy_tex(_shape(title="TexMaths", description="not-an-args-string")) is None
