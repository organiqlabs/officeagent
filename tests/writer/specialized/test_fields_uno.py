# WriterAgent - Native UNO Test for Fields
import uno  # noqa: F401

from plugin.doc.text_helpers import get_string_without_tracked_deletions
from plugin.framework.config import get_config, save
from plugin.framework.uno_context import enum_has_more
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import TestingFactory, with_native_doc
from plugin.writer.specialized.fields import FieldsDelete, FieldsInsert
from tests.writer.doc_builders import accept_all_changes, find_first, list_redlines, recording_as, reject_all_changes, review_mode, set_body_text
from com.sun.star.text.PageNumberType import CURRENT


def _count_text_fields(doc):
    enum = doc.getTextFields().createEnumeration()
    count = 0
    while enum_has_more(enum):
        field = enum.nextElement()
        if not field.supportsService("com.sun.star.text.textfield.Annotation"):
            count += 1
    return count


@native_test
@with_native_doc("writer")
def test_fields_delete_body_and_footer(ctx, doc):
    """Field delete in body and footer: words stay, field count drops, no tracked deletions on neighbors."""
    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")

    # 1. Body field between two words
    set_body_text(doc, "alpha omega")
    cur = doc.getText().createTextCursor()
    cur.gotoStart(False)
    cur.goRight(6, False)  # after "alpha "
    field1 = doc.createInstance("com.sun.star.text.textfield.PageNumber")
    doc.getText().insertTextContent(cur, field1, False)

    # 2. Footer field between two words
    style_families = doc.getStyleFamilies()
    page_styles = style_families.getByName("PageStyles")
    style = page_styles.getByName("Standard")
    style.setPropertyValue("FooterIsOn", True)
    footer = style.getPropertyValue("FooterText")
    footer.setString("left right")
    f_cur = footer.createTextCursor()
    f_cur.gotoStart(False)
    f_cur.goRight(5, False)  # after "left "
    field2 = doc.createInstance("com.sun.star.text.textfield.PageNumber")
    footer.insertTextContent(f_cur, field2, False)

    count_before = _count_text_fields(doc)
    assert count_before == 2

    # Delete body field (ID 1)
    res1 = FieldsDelete().execute(tool_ctx, ids=[1])
    assert res1["status"] == "ok"
    assert res1["deleted_count"] == 1
    assert _count_text_fields(doc) == count_before - 1
    assert "alpha omega" in doc.getText().getString()

    # Repeat with RecordChanges on for footer field
    doc.setPropertyValue("RecordChanges", True)
    try:
        res2 = FieldsDelete().execute(tool_ctx, ids=[1])  # remaining footer field is ID 1
        assert res2["status"] == "ok"
        assert res2["deleted_count"] == 1
        # Assert footer text still has neighboring words and they are not tracked deletions
        assert "left right" in footer.getString()
        footer_clean = get_string_without_tracked_deletions(footer)
        assert "left" in footer_clean and "right" in footer_clean
        body_clean = get_string_without_tracked_deletions(doc.getText())
        assert "alpha" in body_clean and "omega" in body_clean
    finally:
        doc.setPropertyValue("RecordChanges", False)


@native_test
@with_native_doc("writer")
def test_fields_insert_search_absorb(ctx, doc):
    """Search insert replaces TARGET with field; neighbors stay and field count increases."""
    set_body_text(doc, "alpha TARGET omega")
    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")

    count_before = _count_text_fields(doc)
    res = FieldsInsert().execute(tool_ctx, field="PageNumber", target="search", old_content="TARGET")
    assert res["status"] == "ok", res
    assert "tracked" not in res
    assert _count_text_fields(doc) == count_before + 1

    body = doc.getText().getString()
    assert "TARGET" not in body
    assert "alpha" in body
    assert "omega" in body


@native_test
@with_native_doc("writer")
def test_fields_insert_page_number_visible_default(ctx, doc):
    """PageNumber inserted with no properties defaults to NumberingType=4 and SubType=CURRENT, visible on page 1."""
    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    res = FieldsInsert().execute(tool_ctx, field="PageNumber", target="end")
    assert res["status"] == "ok", res

    enum = doc.getTextFields().createEnumeration()
    page_field = None
    while enum_has_more(enum):
        f = enum.nextElement()
        if f.supportsService("com.sun.star.text.textfield.PageNumber"):
            page_field = f
            break

    assert page_field is not None, "PageNumber field was not inserted"
    assert page_field.getPropertyValue("NumberingType") == 4
    assert page_field.getPropertyValue("SubType") == CURRENT
    # Must be visible (renders '1' on page 1), not blank
    assert page_field.getPresentation(False) == "1"


@native_test
@with_native_doc("writer")
def test_fields_insert_recorded_accept_reject_and_token_uno(ctx, doc):
    """PageCount, Input, and merge fields record cleanly in RecordChanges and Record mode."""
    from plugin.writer.specialized.mail_merge import InsertField

    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    # 1. User recording: PageCount and Input Accept/Reject cleanly
    for field_name, props in (("PageCount", {}), ("Input", {"Content": "prompt"})):
        set_body_text(doc, "hello MATCH world")
        doc.setPropertyValue("RecordChanges", True)
        try:
            res = FieldsInsert().execute(tool_ctx, field=field_name, properties=props, target="search", old_content="MATCH")
            assert res["status"] == "ok", res
            assert res["tracked"] is True and res["pending_review"] is True, res
            reject_all_changes(doc, ctx)
            assert doc.getText().getString() == "hello MATCH world"
            assert _count_text_fields(doc) == 0

            res2 = FieldsInsert().execute(tool_ctx, field=field_name, properties=props, target="search", old_content="MATCH")
            assert res2["status"] == "ok", res2
            assert res2["tracked"] is True and res2["pending_review"] is True, res2
            accept_all_changes(doc, ctx)
            body_accept = doc.getText().getString()
            assert "MATCH" not in body_accept
            assert "hello " in body_accept and " world" in body_accept
            assert _count_text_fields(doc) == 1
        finally:
            doc.setPropertyValue("RecordChanges", False)

    # 2. Record mode tags agent token for PageCount, Input, and merge field
    with __import__("unittest.mock").mock.patch("plugin.writer.recorded_edit.review_recording_enabled", return_value=True):
        for field_name, props in (("PageCount", {}), ("Input", {"Content": "prompt"})):
            set_body_text(doc, "hello MATCH world")
            res_f = FieldsInsert().execute(tool_ctx, field=field_name, properties=props, target="search", old_content="MATCH")
            assert res_f["status"] == "ok", res_f
            assert res_f["tracked"] is True and res_f["pending_review"] is True, res_f
            comments = [rl["RedlineComment"] for rl in list_redlines(doc)]
            assert any(c.startswith("wa-review:") for c in comments), (field_name, comments)
            reject_all_changes(doc, ctx)
            assert doc.getText().getString() == "hello MATCH world"

        set_body_text(doc, "dear NAME,")
        res_m = InsertField().execute(tool_ctx, column_name="First", data_source_name="Bib", table_name="biblio", command_type="table", target="search", old_content="NAME")
        assert res_m["status"] == "ok", res_m
        assert res_m["tracked"] is True and res_m["pending_review"] is True, res_m
        comments = [rl["RedlineComment"] for rl in list_redlines(doc)]
        assert any(c.startswith("wa-review:") for c in comments), comments
        reject_all_changes(doc, ctx)
        assert doc.getText().getString() == "dear NAME,"


@native_test
@with_native_doc("writer")
def test_fields_insert_refuses_crossing_deletion_uno(ctx, doc):
    from plugin.doc.text_helpers import visible_range_text

    set_body_text(doc, "Word OLD here")
    cur = doc.getText().createTextCursor()
    cur.gotoStart(False)
    cur.goRight(len("Word "), False)
    cur.goRight(len("OLD "), True)
    doc.setPropertyValue("RecordChanges", True)
    try:
        cur.setString("")
    finally:
        doc.setPropertyValue("RecordChanges", False)

    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    res = FieldsInsert().execute(tool_ctx, field="PageCount", target="search", old_content="Word here")
    assert res["status"] == "error" and res["code"] == "MATCH_CROSSES_DELETION", res
    assert visible_range_text(doc, doc.getText()) == "Word here"
    assert doc.getRedlines().getCount() == 1
    assert _count_text_fields(doc) == 0

    doc.setPropertyValue("RecordChanges", True)
    try:
        ok = FieldsInsert().execute(tool_ctx, field="PageCount", target="search", old_content="Word here")
    finally:
        doc.setPropertyValue("RecordChanges", False)
    assert ok["status"] == "ok", ok
    assert _count_text_fields(doc) == 1
    reject_all_changes(doc, ctx)
    assert doc.getText().getString() == "Word OLD here"


@native_test
@with_native_doc("writer")
def test_field_delete_in_record_mode_strikes_the_field_and_reject_restores_uno(ctx, doc):
    """Record mode: field_delete is a tagged tracked deletion, reported as one, and Reject All puts the field back."""
    set_body_text(doc, "alpha omega")
    cur = doc.getText().createTextCursor()
    cur.gotoStart(False)
    cur.goRight(6, False)
    doc.getText().insertTextContent(cur, doc.createInstance("com.sun.star.text.textfield.PageNumber"), False)
    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")

    prev = get_config("doc.agent_edit_review_mode")
    save({"doc.agent_edit_review_mode": "record"})
    try:
        res = FieldsDelete().execute(tool_ctx, ids=[1])
    finally:
        save({"doc.agent_edit_review_mode": prev})

    assert res["status"] == "ok", res
    assert res.get("tracked") is True and res.get("pending_review") is True, res
    assert "marked for deletion" in res["message"], res
    redlines = list_redlines(doc)
    assert [rl["type"] for rl in redlines] == ["Delete"], redlines
    assert redlines[0]["RedlineComment"].startswith("wa-review:"), redlines
    assert doc.getPropertyValue("RecordChanges") is False

    reject_all_changes(doc, ctx)
    assert _count_text_fields(doc) == 1


@native_test
@with_native_doc("writer")
def test_field_list_flags_field_inside_pending_deletion_uno(ctx, doc):
    """A field inside struck text is flagged pending_deletion; a live field is not."""
    set_body_text(doc, "")
    text = doc.getText()
    cur = text.createTextCursor()
    for word in ("KEEPF", "GONEF"):
        text.insertString(cur, " %s " % word.lower(), False)
        field = doc.createInstance("com.sun.star.text.textfield.Input")
        field.setPropertyValue("Content", word)
        text.insertTextContent(cur, field, False)
    # The field is one character: strike " gonef " and the field after it.
    struck = text.createTextCursorByRange(text.getEnd())
    struck.goLeft(len(" gonef ") + 1, True)
    doc.setPropertyValue("RecordChanges", True)
    try:
        struck.setString("")
    finally:
        doc.setPropertyValue("RecordChanges", False)

    res = TestingFactory.execute_tool(doc, ctx, "field_list", {}, doc_type="writer")
    flagged = {row["presentation"]: row.get("pending_deletion", False) for row in res["fields"]}
    assert flagged == {"KEEPF": False, "GONEF": True}, res


@native_test
@with_native_doc("writer", reuse=False)
def test_field_list_service_master_and_gap_properties_uno(ctx, doc):
    """field_list reports the field service, gap properties, and TextFieldMaster settings."""
    from plugin.writer.specialized.fields import FieldsList
    from plugin.writer.specialized.mail_merge import InsertField as MailMergeInsertField

    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    text = doc.getText()
    cur = text.createTextCursor()

    um = doc.createInstance("com.sun.star.text.fieldmaster.User")
    um.setPropertyValue("Name", "Client")
    um.setPropertyValue("Content", "Alice")
    uf = doc.createInstance("com.sun.star.text.textfield.User")
    uf.attachTextFieldMaster(um)
    text.insertTextContent(cur, uf, False)

    sm = doc.createInstance("com.sun.star.text.fieldmaster.SetExpression")
    sm.setPropertyValue("Name", "Total")
    sm.setPropertyValue("SubType", 0)
    sf = doc.createInstance("com.sun.star.text.textfield.SetExpression")
    sf.setPropertyValue("SubType", 0)
    sf.setPropertyValue("Content", "40+2")
    sf.attachTextFieldMaster(sm)
    text.insertTextContent(cur, sf, False)

    for field, props in (
        ("ConditionalText", {"Condition": "1 == 1", "TrueContent": "YES", "FalseContent": "NO"}),
        ("DatabaseNextSet", {"DataBaseName": "Bib", "DataTableName": "biblio", "DataCommandType": 0, "Condition": "1 == 1"}),
        ("DatabaseSetNumber", {"DataBaseName": "Bib", "DataTableName": "biblio", "DataCommandType": 1, "SetNumber": 2}),
    ):
        res = FieldsInsert().execute(tool_ctx, field=field, properties=props, target="end")
        assert res["status"] == "ok", (field, res)

    res_m = MailMergeInsertField().execute(tool_ctx, column_name="First", data_source_name="Bib", table_name="biblio", command_type="table", target="end")
    assert res_m["status"] == "ok", res_m
    doc.getTextFields().refresh()

    rows = FieldsList().execute(tool_ctx)["fields"]
    by_service = {row["service"]: row for row in rows}

    assert by_service["com.sun.star.text.textfield.User"]["master"] == {"Name": "Client", "Content": "Alice", "Value": 0.0, "IsExpression": False}
    set_row = by_service["com.sun.star.text.textfield.SetExpression"]
    assert set_row["properties"]["VariableName"] == "Total"
    assert set_row["properties"]["Content"] == "40+2"
    assert set_row["properties"]["Value"] == 42.0
    assert set_row["master"] == {"Name": "Total", "SubType": 0}

    cond = by_service["com.sun.star.text.textfield.ConditionalText"]
    assert cond["presentation"] == "YES"
    assert cond["properties"]["Condition"] == "1 == 1"
    assert cond["properties"]["TrueContent"] == "YES"
    assert cond["properties"]["FalseContent"] == "NO"

    next_set = by_service["com.sun.star.text.textfield.DatabaseNextSet"]
    assert next_set["properties"]["DataBaseName"] == "Bib"
    assert next_set["properties"]["DataBaseURL"] == "Bib"
    assert next_set["properties"]["DataTableName"] == "biblio"
    assert next_set["properties"]["DataCommandType"] == 0
    assert next_set["properties"]["Condition"] == "1 == 1"

    set_num = by_service["com.sun.star.text.textfield.DatabaseSetNumber"]
    assert set_num["properties"]["DataCommandType"] == 1
    assert set_num["properties"]["SetNumber"] == 2

    database = by_service["com.sun.star.text.textfield.Database"]
    assert database["master"] == {"DataBaseName": "Bib", "DataTableName": "biblio", "DataColumnName": "First", "DataCommandType": 0}


@native_test
@with_native_doc("writer", reuse=False)
def test_field_insert_conditional_database_validation_and_defaults_uno(ctx, doc):
    """Invalid conditional/DB properties fail before insert; DatabaseSetNumber defaults to Arabic."""
    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    before = _count_text_fields(doc)

    invalid = [
        {"field": "ConditionalText"},
        {"field": "ConditionalText", "properties": {"Condition": "1 == 1", "TrueContent": 5}},
        {"field": "Database"},
        {"field": "DatabaseNextSet", "properties": {"DataCommandType": 9}},
        {"field": "DatabaseNextSet", "properties": {"DataCommandType": "table"}},
        {"field": "DatabaseNextSet", "properties": {"DataBaseName": 5}},
        {"field": "DatabaseNumberOfSet", "properties": {"SetNumber": 0}},
        {"field": "DatabaseNumberOfSet", "properties": {"SetNumber": "2"}},
        {"field": "DatabaseSetNumber", "properties": {"SetNumber": 2, "IsVisible": 1}},
    ]
    for kwargs in invalid:
        res = FieldsInsert().execute(tool_ctx, target="end", **kwargs)
        assert res["status"] == "error", (kwargs, res)
        assert res["code"] == "INVALID_PARAM", (kwargs, res)
    assert _count_text_fields(doc) == before

    res = FieldsInsert().execute(tool_ctx, field="DatabaseSetNumber", properties={"DataBaseName": "Bib", "DataTableName": "biblio", "DataCommandType": 0, "SetNumber": 2}, target="end")
    assert res["status"] == "ok", res
    found = [f for f in doc.getTextFields().createEnumeration() if f.supportsService("com.sun.star.text.textfield.DatabaseSetNumber")]
    assert len(found) == 1
    assert found[0].getPropertyValue("NumberingType") == 4
    assert found[0].getPropertyValue("SetNumber") == 2
    assert found[0].getPresentation(False) == "2"

    res = FieldsInsert().execute(tool_ctx, field="DatabaseNumberOfSet", properties={"DataBaseName": "Bib", "DataTableName": "biblio", "DataCommandType": 1, "SetNumber": 2, "Condition": "1 == 1"}, target="end")
    assert res["status"] == "ok", res
    found_num = [f for f in doc.getTextFields().createEnumeration() if f.supportsService("com.sun.star.text.textfield.DatabaseNumberOfSet")]
    assert len(found_num) == 1
    assert found_num[0].getPropertyValue("SetNumber") == 2
    assert found_num[0].getPropertyValue("DataCommandType") == 1
    assert found_num[0].getPropertyValue("DataBaseName") == "Bib"
    assert found_num[0].getPropertyValue("Condition") == "1 == 1"


@native_test
@with_native_doc("writer", reuse=False)
def test_field_insert_set_and_get_expression_variables_uno(ctx, doc):
    """SetExpression creates/reuses a variable master; GetExpression shows its value."""
    from plugin.writer.specialized.fields import FieldsList

    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    masters = doc.getTextFieldMasters()
    before_fields = _count_text_fields(doc)

    res = FieldsInsert().execute(tool_ctx, field="GetExpression", properties={"Content": "Total"}, target="end")
    assert res["status"] == "error" and res["code"] == "VARIABLE_NOT_FOUND", res
    assert _count_text_fields(doc) == before_fields

    res = FieldsInsert().execute(tool_ctx, field="SetExpression", properties={"VariableName": "Total", "Content": "40+2"}, target="end")
    assert res["status"] == "ok", res
    assert masters.hasByName("com.sun.star.text.fieldmaster.SetExpression.Total")
    res = FieldsInsert().execute(tool_ctx, field="GetExpression", properties={"Content": "Total"}, target="end")
    assert res["status"] == "ok", res

    fields = list(doc.getTextFields().createEnumeration())
    set_fields = [f for f in fields if f.supportsService("com.sun.star.text.textfield.SetExpression")]
    get_fields = [f for f in fields if f.supportsService("com.sun.star.text.textfield.GetExpression")]
    assert len(set_fields) == 1 and len(get_fields) == 1
    assert set_fields[0].getPropertyValue("VariableName") == "Total"
    assert set_fields[0].getPresentation(False) == "42"
    assert get_fields[0].getPresentation(False) == "42"
    assert set_fields[0].getTextFieldMaster().getPropertyValue("Name") == "Total"

    res = FieldsInsert().execute(tool_ctx, field="SetExpression", properties={"Name": "Total", "Content": "7"}, target="end")
    assert res["status"] == "ok", res
    res = FieldsInsert().execute(tool_ctx, field="GetExpression", properties={"Content": "Total"}, target="end")
    assert res["status"] == "ok", res
    fields = list(doc.getTextFields().createEnumeration())
    set_vals = sorted(f.getPresentation(False) for f in fields if f.supportsService("com.sun.star.text.textfield.SetExpression"))
    get_vals = sorted(f.getPresentation(False) for f in fields if f.supportsService("com.sun.star.text.textfield.GetExpression"))
    assert set_vals == ["42", "7"], set_vals
    assert get_vals == ["42", "7"], get_vals
    assert list(masters.getElementNames()).count("com.sun.star.text.fieldmaster.SetExpression.Total") == 1

    rows = FieldsList().execute(tool_ctx)["fields"]
    set_rows = [r for r in rows if r["service"] == "com.sun.star.text.textfield.SetExpression"]
    assert len(set_rows) == 2
    assert all(r["master"] == {"Name": "Total", "SubType": 0} for r in set_rows)
    assert all(r["properties"]["VariableName"] == "Total" for r in set_rows)
    get_rows = [r for r in rows if r["service"] == "com.sun.star.text.textfield.GetExpression"]
    assert len(get_rows) == 2 and all(r["properties"]["Content"] == "Total" for r in get_rows)


@native_test
@with_native_doc("writer", reuse=False)
def test_field_insert_user_field_uno(ctx, doc):
    """User fields create/reuse a fieldmaster.User, support text/expression values, and hide post-insert."""
    from plugin.writer.specialized.fields import FieldsList

    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    masters = doc.getTextFieldMasters()

    res = FieldsInsert().execute(tool_ctx, field="User", properties={"Name": "Client", "Content": "Acme"}, target="end")
    assert res["status"] == "ok", res
    assert masters.hasByName("com.sun.star.text.fieldmaster.User.Client")
    user_fields = [f for f in doc.getTextFields().createEnumeration() if f.supportsService("com.sun.star.text.textfield.User")]
    assert len(user_fields) == 1
    assert user_fields[0].getPresentation(False) == "Acme"
    assert user_fields[0].getTextFieldMaster().getPropertyValue("Content") == "Acme"

    res = FieldsInsert().execute(tool_ctx, field="User", properties={"Name": "Score", "IsExpression": True, "Value": 12.5}, target="end")
    assert res["status"] == "ok", res
    score_fields = [f for f in doc.getTextFields().createEnumeration() if f.supportsService("com.sun.star.text.textfield.User") and f.getTextFieldMaster().getPropertyValue("Name") == "Score"]
    assert len(score_fields) == 1
    assert score_fields[0].getPresentation(False) == "12.5"
    score_master = score_fields[0].getTextFieldMaster()
    assert score_master.getPropertyValue("IsExpression") is True
    assert score_master.getPropertyValue("Value") == 12.5

    res = FieldsInsert().execute(tool_ctx, field="User", properties={"Name": "Client", "Content": "Bob"}, target="end")
    assert res["status"] == "ok", res
    res = FieldsInsert().execute(tool_ctx, field="User", properties={"Name": "Client", "IsVisible": False}, target="end")
    assert res["status"] == "ok", res
    client_fields = [f for f in doc.getTextFields().createEnumeration() if f.supportsService("com.sun.star.text.textfield.User") and f.getTextFieldMaster().getPropertyValue("Name") == "Client"]
    assert len(client_fields) == 3
    assert sorted(f.getPresentation(False) for f in client_fields) == ["", "Bob", "Bob"]
    hidden = [f for f in client_fields if f.getPropertyValue("IsVisible") is False]
    assert len(hidden) == 1 and hidden[0].getPresentation(False) == ""
    assert list(masters.getElementNames()).count("com.sun.star.text.fieldmaster.User.Client") == 1

    before_fields = _count_text_fields(doc)
    res = FieldsInsert().execute(tool_ctx, field="User", properties={"Name": "NewVar"}, target="end")
    assert res["status"] == "error" and res["code"] == "INVALID_PARAM", res
    assert not masters.hasByName("com.sun.star.text.fieldmaster.User.NewVar")
    assert _count_text_fields(doc) == before_fields

    rows = FieldsList().execute(tool_ctx)["fields"]
    client_rows = [r for r in rows if r["service"] == "com.sun.star.text.textfield.User" and r.get("master", {}).get("Name") == "Client"]
    assert len(client_rows) == 3
    assert all(r["master"] == {"Name": "Client", "Content": "Bob", "Value": 0.0, "IsExpression": False} for r in client_rows)


@native_test
@with_native_doc("writer", reuse=False)
def test_field_update_all_and_delete_gap_fields_uno(ctx, doc):
    """field_update_all recalculates variables/conditional text; field_delete removes all new kinds."""
    from plugin.writer.specialized.fields import FieldsDelete, FieldsList, FieldsUpdateAll

    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    inserts = [
        ("SetExpression", {"VariableName": "Flag", "Content": "1"}),
        ("GetExpression", {"Content": "Flag"}),
        ("ConditionalText", {"Condition": "Flag == 1", "TrueContent": "ON", "FalseContent": "OFF"}),
        ("User", {"Name": "Client", "Content": "Alice"}),
        ("DatabaseNextSet", {"DataBaseName": "Bib", "DataTableName": "biblio", "DataCommandType": 0, "Condition": "1 == 1"}),
        ("DatabaseSetNumber", {"DataBaseName": "Bib", "DataTableName": "biblio", "DataCommandType": 0, "SetNumber": 2}),
        ("DatabaseName", {"DataBaseName": "Bib", "DataTableName": "biblio", "DataCommandType": 0}),
    ]
    for field, props in inserts:
        res = FieldsInsert().execute(tool_ctx, field=field, properties=props, target="end")
        assert res["status"] == "ok", (field, res)
    set_field = next(f for f in doc.getTextFields().createEnumeration() if f.supportsService("com.sun.star.text.textfield.SetExpression"))
    get_field = next(f for f in doc.getTextFields().createEnumeration() if f.supportsService("com.sun.star.text.textfield.GetExpression"))
    cond_field = next(f for f in doc.getTextFields().createEnumeration() if f.supportsService("com.sun.star.text.textfield.ConditionalText"))
    assert get_field.getPresentation(False) == "1"
    assert cond_field.getPresentation(False) == "ON"

    set_field.setPropertyValue("Content", "2")
    updated = FieldsUpdateAll().execute(tool_ctx)
    assert updated["status"] == "ok" and updated["fields_refreshed"] == len(inserts), updated
    assert get_field.getPresentation(False) == "2"
    assert cond_field.getPresentation(False) == "OFF"

    listed = FieldsList().execute(tool_ctx)
    ids = [row["id"] for row in listed["fields"]]
    assert len(ids) == len(inserts)
    deleted = FieldsDelete().execute(tool_ctx, ids=ids, snapshot=listed["snapshot"])
    assert deleted["status"] == "ok" and deleted["deleted_count"] == len(inserts), deleted
    assert _count_text_fields(doc) == 0
    assert doc.getText().getString().strip() == ""


@native_test
@with_native_doc("writer")
def test_field_insert_bare_count_fields_arabic_uno(ctx, doc):
    """Bare PageCount and WordCount from field_insert default to Arabic digits, not letters."""
    set_body_text(doc, "alpha beta ")
    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    for field_name in ("PageCount", "WordCount"):
        res = FieldsInsert().execute(tool_ctx, field=field_name, target="end")
        assert res["status"] == "ok", res
    doc.getTextFields().refresh()

    numbering_types = []
    para_enum = doc.getText().createEnumeration()
    while enum_has_more(para_enum):
        para = para_enum.nextElement()
        portion_enum = para.createEnumeration()
        while enum_has_more(portion_enum):
            portion = portion_enum.nextElement()
            if portion.getPropertyValue("TextPortionType") == "TextField":
                numbering_types.append(portion.getPropertyValue("TextField").getPropertyValue("NumberingType"))
    assert numbering_types == [4, 4]
    rendered = doc.getText().getString()
    assert rendered.startswith("alpha beta "), repr(rendered)
    assert rendered[len("alpha beta ") :].isdigit(), repr(rendered)


@native_test
@with_native_doc("writer", reuse=False)
def test_fields_insert_refuses_other_authors_insertion_and_format_change_uno(ctx, doc):
    """field_insert target=search refuses another author's insertion when unrecorded and Format redline when recorded."""
    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    set_body_text(doc, "Intro text here.")
    cur = doc.getText().createTextCursorByRange(find_first(doc, "Intro ").getEnd())
    with recording_as(doc, ctx, author="Alice"):
        doc.getText().insertString(cur, "ALICEINS ", False)

    with review_mode("off"):
        res_ins = FieldsInsert().execute(tool_ctx, field="PageNumber", target="search", old_content="ALICEINS")
        assert res_ins.get("status") == "error", res_ins
        assert res_ins.get("code") == "MATCH_IN_PENDING_INSERTION", res_ins
        assert _count_text_fields(doc) == 0

    reject_all_changes(doc, ctx)
    set_body_text(doc, "Intro bold here.")
    with recording_as(doc, ctx, author="Bob"):
        find_first(doc, "bold").setPropertyValue("CharWeight", 150.0)

    with review_mode("record"):
        res_fmt = FieldsInsert().execute(tool_ctx, field="PageNumber", target="search", old_content="bold")
        assert res_fmt.get("status") == "error", res_fmt
        assert res_fmt.get("code") == "MATCH_CROSSES_FORMAT_CHANGE", res_fmt
        assert _count_text_fields(doc) == 0

    reject_all_changes(doc, ctx)
    assert find_first(doc, "bold").getPropertyValue("CharWeight") == 100.0


@native_test
@with_native_doc("writer", reuse=False)
def test_document_font_embedding_uno(ctx, doc):
    from plugin.writer.specialized.fields import DocumentFontEmbeddingGet, DocumentFontEmbeddingSet

    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    got = DocumentFontEmbeddingGet().execute(tool_ctx)
    assert got["status"] == "ok", got
    assert got["font_embedding"]["embed_fonts"] is False

    res = DocumentFontEmbeddingSet().execute(tool_ctx, embed_fonts=True, embed_only_used_fonts=True)
    assert res["status"] == "ok", res

    settings = doc.createInstance("com.sun.star.document.Settings")
    assert settings.getPropertyValue("EmbedFonts") is True
    assert settings.getPropertyValue("EmbedOnlyUsedFonts") is True

    got = DocumentFontEmbeddingGet().execute(tool_ctx)
    assert got["font_embedding"]["embed_fonts"] is True
    assert got["font_embedding"]["embed_only_used_fonts"] is True
