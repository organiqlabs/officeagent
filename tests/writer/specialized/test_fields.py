import pytest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from plugin.framework.tool import prepare_tool_call
from plugin.tests.testing_utils import DisposedException, TestingFactory
from plugin.writer.specialized.fields import DocumentPropertiesGet, DocumentPropertiesSet, FieldsDelete, FieldsInsert, FieldsList
from tests.doc.udprops_fakes import DocWithUserDefinedProperties, UserDefinedProperties


@pytest.fixture
def mock_ctx():
    # Fields APIs (getTextFields, etc.) stay MagicMock; factory owns ToolContext wiring.
    doc = MagicMock()
    doc.getPropertyValue.return_value = False
    doc.getText.return_value.createTextCursorByRange.return_value.getPropertyValue.return_value = None
    sel_cursor = doc.getCurrentController.return_value.getSelection.return_value.getByIndex.return_value.getText.return_value.createTextCursorByRange.return_value
    sel_cursor.getText.return_value.createTextCursorByRange.return_value.getPropertyValue.return_value = None
    mgr = MagicMock()
    mgr.isLocked.return_value = False
    entered = {"depth": 0}

    # While a group is open the stack's top entry is the outermost group; nested groups merge into it.
    def enter(title):
        if entered["depth"] == 0:
            entered["title"] = title
        entered["depth"] += 1

    def leave():
        entered["depth"] -= 1

    mgr.enterUndoContext.side_effect = enter
    mgr.leaveUndoContext.side_effect = leave
    mgr.getAllUndoActionTitles.side_effect = lambda: (entered.get("title"),)
    doc.getUndoManager.return_value = mgr
    return TestingFactory.create_context(doc=doc, doc_type="writer")


def _mk_field(*, is_annotation: bool = False, presentation: list[str] | None = None):
    field = MagicMock()
    if is_annotation:
        field.supportsService.side_effect = lambda s: s == "com.sun.star.text.textfield.Annotation"
    else:
        field.supportsService.return_value = False
    if presentation is not None:
        field.getPresentation.side_effect = presentation
        field.getPropertySetInfo.return_value.hasPropertyByName.return_value = False
    field.getAnchor.return_value = MagicMock()
    return field


def _attach_fields(doc, *fields):
    """Give *doc* these text fields; the first enumeration is returned, later ones are fresh."""

    def make_enum():
        mock_enum = MagicMock()
        mock_enum.hasMoreElements.side_effect = [True] * len(fields) + [False]
        mock_enum.nextElement.side_effect = list(fields)
        return mock_enum

    first = make_enum()
    pending = iter([first])
    mock_fields = MagicMock()
    mock_fields.createEnumeration.side_effect = lambda: next(pending, None) or make_enum()
    doc.getTextFields.return_value = mock_fields
    return first


def test_fields_list_empty(mock_ctx):
    _attach_fields(mock_ctx.doc)

    tool = FieldsList()
    res = tool.execute(mock_ctx)
    assert res["status"] == "ok"
    assert res["field_count"] == 0
    assert len(res["fields"]) == 0


def test_fields_list_with_items(mock_ctx):
    doc = mock_ctx.doc
    mock_fields = MagicMock()
    mock_enum = MagicMock()

    # Mock field object
    mock_field = MagicMock()
    mock_field.getPresentation.side_effect = ["Page 1", "1"]

    # Setup a mock property set info for properties extraction
    mock_prop_set_info = MagicMock()
    mock_prop_set_info.getProperties.return_value = [SimpleNamespace(Name="NumberingType")]
    mock_field.getPropertySetInfo.return_value = mock_prop_set_info
    mock_field.getPropertyValue.return_value = 4

    mock_enum.hasMoreElements.side_effect = [True, False]
    mock_enum.nextElement.return_value = mock_field
    mock_fields.createEnumeration.return_value = mock_enum
    doc.getTextFields.return_value = mock_fields

    tool = FieldsList()
    res = tool.execute(mock_ctx)
    assert res["status"] == "ok"
    assert res["field_count"] == 1
    assert res["fields"][0]["presentation"] == "Page 1"
    assert res["fields"][0]["content"] == "1"
    assert res["fields"][0]["properties"]["NumberingType"] == 4


def test_fields_list_reads_service_conditional_and_db_properties(mock_ctx):
    field = MagicMock()
    field.supportsService.return_value = False
    field.getSupportedServiceNames.return_value = ["com.sun.star.text.textfield.ConditionalText"]
    field.getPresentation.side_effect = ["YES", "Conditional text 1 == 1 YES : NO"]
    field.getPropertySetInfo.return_value.getProperties.return_value = [SimpleNamespace(Name="Condition"), SimpleNamespace(Name="TrueContent"), SimpleNamespace(Name="FalseContent"), SimpleNamespace(Name="DataBaseURL"), SimpleNamespace(Name="DataCommandType"), SimpleNamespace(Name="SetNumber")]
    values = {"Condition": "1 == 1", "TrueContent": "YES", "FalseContent": "NO", "DataBaseURL": "file:///db.odb", "DataCommandType": 0, "SetNumber": 2}
    field.getPropertyValue.side_effect = lambda name: values.get(name)
    field.getAnchor.return_value = MagicMock()
    _attach_fields(mock_ctx.doc, field)

    res = FieldsList().execute(mock_ctx)

    row = res["fields"][0]
    assert row["service"] == "com.sun.star.text.textfield.ConditionalText"
    assert row["properties"] == values
    assert "master" not in row


def test_fields_list_reads_field_master_settings(mock_ctx):
    field = MagicMock()
    field.supportsService.return_value = False
    field.getSupportedServiceNames.return_value = ["com.sun.star.text.textfield.User"]
    field.getPresentation.side_effect = ["Alice", "User Field Client = Alice"]
    field.getPropertySetInfo.return_value.getProperties.return_value = []
    field.getAnchor.return_value = MagicMock()
    master = MagicMock()
    master.getSupportedServiceNames.return_value = ("com.sun.star.text.TextFieldMaster", "com.sun.star.text.fieldmaster.User")
    master.getPropertySetInfo.return_value.getProperties.return_value = [SimpleNamespace(Name=n) for n in ("Name", "Content", "Value", "IsExpression", "InstanceName")]
    master_values = {"Name": "Client", "Content": "Alice", "Value": 0.0, "IsExpression": False, "InstanceName": "User.Client"}
    master.getPropertyValue.side_effect = lambda name: master_values.get(name)
    field.getTextFieldMaster.return_value = master
    _attach_fields(mock_ctx.doc, field)

    res = FieldsList().execute(mock_ctx)

    row = res["fields"][0]
    assert row["service"] == "com.sun.star.text.textfield.User"
    assert row["master"] == {"Name": "Client", "Content": "Alice", "Value": 0.0, "IsExpression": False}


def test_fields_insert_page_number_custom_properties_preserved(mock_ctx):
    """Explicit properties for PageNumber override default NumberingType and SubType."""
    doc = mock_ctx.doc
    mock_field = MagicMock()
    doc.createInstance.return_value = mock_field

    import uno

    custom_subtype = uno.Enum("com.sun.star.text.PageNumberType", "NEXT")

    props = {"NumberingType": 2, "SubType": custom_subtype}
    res = FieldsInsert().execute(mock_ctx, field="PageNumber", properties=props, target="selection")
    assert res["status"] == "ok"

    mock_field.setPropertyValue.assert_any_call("NumberingType", 2)
    mock_field.setPropertyValue.assert_any_call("SubType", custom_subtype)
    assert res["applied_properties"]["NumberingType"] == 2
    assert res["applied_properties"]["SubType"] == custom_subtype


def test_fields_insert_reports_the_failing_property(mock_ctx):
    doc = mock_ctx.doc
    mock_field = MagicMock()
    mock_field.setPropertyValue.side_effect = [None, ValueError("no such property")]
    doc.createInstance.return_value = mock_field

    res = FieldsInsert().execute(mock_ctx, field="PageNumber", properties={"NumberingType": 4, "Bogus": 1}, target="selection")

    assert res["status"] == "error"
    assert "Bogus" in res["message"]
    mock_controller = doc.getCurrentController.return_value
    mock_controller.getSelection().getByIndex().getText().createTextCursorByRange().getText().insertTextContent.assert_not_called()


def test_fields_insert_property_disposal_propagates(mock_ctx):
    mock_field = MagicMock()
    mock_field.setPropertyValue.side_effect = DisposedException("closed")
    mock_ctx.doc.createInstance.return_value = mock_field

    with pytest.raises(DisposedException):
        FieldsInsert().execute(mock_ctx, field="PageNumber", properties={"NumberingType": 4}, target="selection")


def test_fields_insert_conditional_text_validation_and_properties(mock_ctx):
    tool = FieldsInsert()
    for props, needle in (({}, "Condition"), ({"Condition": "   "}, "Condition"), ({"Condition": 1}, "Condition"), ({"Condition": "1 == 1", "TrueContent": 5}, "TrueContent"), ({"Condition": "1 == 1", "FalseContent": None}, "FalseContent")):
        res = tool.execute(mock_ctx, field="ConditionalText", properties=props, target="selection")
        assert res["status"] == "error", (props, res)
        assert res["code"] == "INVALID_PARAM"
        assert needle in res["message"], res
    mock_ctx.doc.createInstance.assert_not_called()

    field = MagicMock()
    mock_ctx.doc.createInstance.return_value = field
    res = tool.execute(mock_ctx, field="ConditionalText", properties={"Condition": "1 == 1", "TrueContent": "YES", "FalseContent": "NO"}, target="selection")
    assert res["status"] == "ok", res
    field.setPropertyValue.assert_any_call("Condition", "1 == 1")
    field.setPropertyValue.assert_any_call("TrueContent", "YES")
    field.setPropertyValue.assert_any_call("FalseContent", "NO")


def test_fields_insert_database_property_validation(mock_ctx):
    tool = FieldsInsert()
    res = tool.execute(mock_ctx, field="Database", target="selection")
    assert res["status"] == "error"
    assert res["code"] == "INVALID_PARAM"
    assert "mail_merge_insert_field" in res["message"]
    mock_ctx.doc.createInstance.assert_not_called()

    for field_name, props, needle in (
        ("DatabaseNextSet", {"DataCommandType": 9}, "DataCommandType"),
        ("DatabaseNextSet", {"DataCommandType": "table"}, "DataCommandType"),
        ("DatabaseNextSet", {"DataCommandType": True}, "DataCommandType"),
        ("DatabaseNextSet", {"DataBaseName": 5}, "DataBaseName"),
        ("DatabaseNextSet", {"DataTableName": 5}, "DataTableName"),
        ("DatabaseNextSet", {"Condition": 5}, "Condition"),
        ("DatabaseNumberOfSet", {"SetNumber": 0}, "SetNumber"),
        ("DatabaseNumberOfSet", {"SetNumber": -1}, "SetNumber"),
        ("DatabaseNumberOfSet", {"SetNumber": "2"}, "SetNumber"),
        ("DatabaseSetNumber", {"SetNumber": True}, "SetNumber"),
        ("DatabaseSetNumber", {"IsVisible": 1}, "IsVisible"),
        ("DatabaseSetNumber", {"NumberingType": True}, "NumberingType"),
    ):
        res = tool.execute(mock_ctx, field=field_name, properties=props, target="selection")
        assert res["status"] == "error", (field_name, props, res)
        assert res["code"] == "INVALID_PARAM"
        assert needle in res["message"], res
    mock_ctx.doc.createInstance.assert_not_called()


def test_fields_insert_database_set_number_defaults_and_properties(mock_ctx):
    field = MagicMock()
    mock_ctx.doc.createInstance.return_value = field
    tool = FieldsInsert()

    res = tool.execute(mock_ctx, field="DatabaseSetNumber", properties={"SetNumber": 2, "DataBaseName": "Bib", "DataTableName": "biblio", "DataCommandType": 0}, target="selection")
    assert res["status"] == "ok", res
    assert res["applied_properties"]["NumberingType"] == 4
    field.setPropertyValue.assert_any_call("NumberingType", 4)
    field.setPropertyValue.assert_any_call("SetNumber", 2)

    res2 = tool.execute(mock_ctx, field="DatabaseSetNumber", properties={"SetNumber": 2, "NumberingType": 1}, target="selection")
    assert res2["status"] == "ok", res2
    assert res2["applied_properties"]["NumberingType"] == 1


def _variable_mocks(doc):
    masters = MagicMock()
    masters.hasByName.return_value = False
    doc.getTextFieldMasters.return_value = masters
    master = MagicMock()
    field = MagicMock()
    doc.createInstance.side_effect = lambda svc: master if svc.startswith("com.sun.star.text.fieldmaster.") else field
    return masters, master, field


def test_fields_insert_set_expression_creates_master_and_attaches(mock_ctx):
    doc = mock_ctx.doc
    masters, master, field = _variable_mocks(doc)

    res = FieldsInsert().execute(mock_ctx, field="SetExpression", properties={"VariableName": "total", "Content": "40+2", "SubType": 0}, target="selection")

    assert res["status"] == "ok", res
    assert res["applied_properties"] == {"VariableName": "total", "Content": "40+2", "SubType": 0}
    master.setPropertyValue.assert_any_call("Name", "total")
    master.setPropertyValue.assert_any_call("SubType", 0)
    field.attachTextFieldMaster.assert_called_once_with(master)
    field.setPropertyValue.assert_any_call("Content", "40+2")
    field.setPropertyValue.assert_any_call("SubType", 0)
    for call in field.setPropertyValue.call_args_list:
        assert call.args[0] != "VariableName"
    assert not masters.getByName.called


def test_fields_insert_set_expression_reuses_existing_master(mock_ctx):
    doc = mock_ctx.doc
    masters, master, field = _variable_mocks(doc)
    masters.hasByName.return_value = True
    masters.getByName.return_value = master

    res = FieldsInsert().execute(mock_ctx, field="SetExpression", properties={"Name": "total", "Content": "7"}, target="selection")

    assert res["status"] == "ok", res
    masters.hasByName.assert_called_once_with("com.sun.star.text.fieldmaster.SetExpression.total")
    masters.getByName.assert_called_once_with("com.sun.star.text.fieldmaster.SetExpression.total")
    master.setPropertyValue.assert_not_called()
    field.attachTextFieldMaster.assert_called_once_with(master)
    field.setPropertyValue.assert_called_once_with("Content", "7")


def test_fields_insert_set_expression_validation(mock_ctx):
    tool = FieldsInsert()
    for props, needle in (
        ({"Content": "5"}, "variable name"),
        ({"VariableName": "  ", "Content": "5"}, "variable name"),
        ({"Name": "a", "VariableName": "b", "Content": "5"}, "match"),
        ({"VariableName": "v"}, "Content"),
        ({"VariableName": "v", "Content": ""}, "Content"),
        ({"VariableName": "v", "Content": 5}, "Content"),
        ({"VariableName": "v", "Content": "5", "SubType": "variable"}, "SubType"),
    ):
        res = tool.execute(mock_ctx, field="SetExpression", properties=props, target="selection")
        assert res["status"] == "error", (props, res)
        assert res["code"] == "INVALID_PARAM"
        assert needle in res["message"], (props, res)
    mock_ctx.doc.createInstance.assert_not_called()
    mock_ctx.doc.getTextFieldMasters.assert_not_called()


def test_fields_insert_get_expression_validates_existing_variable(mock_ctx):
    doc = mock_ctx.doc
    masters = MagicMock()
    masters.hasByName.return_value = False
    doc.getTextFieldMasters.return_value = masters
    tool = FieldsInsert()

    for props, needle in (({}, "Content"), ({"Content": "   "}, "Content"), ({"Content": 5}, "Content")):
        res = tool.execute(mock_ctx, field="GetExpression", properties=props, target="selection")
        assert res["status"] == "error", (props, res)
        assert res["code"] == "INVALID_PARAM"
        assert needle in res["message"]
    res = tool.execute(mock_ctx, field="GetExpression", properties={"Content": "missing"}, target="selection")
    assert res["status"] == "error"
    assert res["code"] == "VARIABLE_NOT_FOUND"
    assert "missing" in res["message"]
    doc.createInstance.assert_not_called()

    masters.hasByName.return_value = True
    field = MagicMock()
    doc.createInstance.return_value = field
    res = tool.execute(mock_ctx, field="GetExpression", properties={"Content": "Total"}, target="selection")
    assert res["status"] == "ok", res
    masters.hasByName.assert_called_with("com.sun.star.text.fieldmaster.SetExpression.Total")
    field.setPropertyValue.assert_called_once_with("Content", "Total")


def test_fields_insert_user_field_master_content_and_post_visibility(mock_ctx):
    doc = mock_ctx.doc
    masters, master, field = _variable_mocks(doc)

    res = FieldsInsert().execute(mock_ctx, field="User", properties={"Name": "Client", "Content": "Acme", "IsVisible": False}, target="selection")

    assert res["status"] == "ok", res
    assert res["applied_properties"]["Name"] == "Client"
    assert res["applied_properties"]["Content"] == "Acme"
    assert res["applied_properties"]["IsVisible"] is False
    master.setPropertyValue.assert_any_call("Name", "Client")
    master.setPropertyValue.assert_any_call("Content", "Acme")
    field.attachTextFieldMaster.assert_called_once_with(master)
    field.setPropertyValue.assert_called_once_with("IsVisible", False)


def test_fields_insert_user_field_expression_and_validation(mock_ctx):
    doc = mock_ctx.doc
    tool = FieldsInsert()

    masters, master, field = _variable_mocks(doc)
    res = tool.execute(mock_ctx, field="User", properties={"VariableName": "Score", "Value": 12.5}, target="selection")
    assert res["status"] == "ok", res
    master.setPropertyValue.assert_any_call("Name", "Score")
    master.setPropertyValue.assert_any_call("IsExpression", True)
    master.setPropertyValue.assert_any_call("Value", 12.5)
    field.attachTextFieldMaster.assert_called_once_with(master)

    doc.reset_mock()
    masters, master, field = _variable_mocks(doc)
    masters.hasByName.return_value = True
    masters.getByName.return_value = master
    res = tool.execute(mock_ctx, field="User", properties={"Name": "Client"}, target="selection")
    assert res["status"] == "ok", res
    master.setPropertyValue.assert_not_called()
    field.attachTextFieldMaster.assert_called_once_with(master)

    for props, needle in (
        ({"Name": "V", "Content": "x", "Value": 1}, "not both"),
        ({"Name": "V", "Content": 5}, "Content"),
        ({"Name": "V", "Value": "5"}, "Value"),
        ({"Name": "V", "Value": True}, "Value"),
        ({"Name": "V", "Content": "x", "IsExpression": "yes"}, "IsExpression"),
        ({"Name": "V", "Content": "x", "IsVisible": 1}, "IsVisible"),
        ({"Name": "V"}, "Content"),
    ):
        doc.reset_mock()
        _variable_mocks(doc)
        res = tool.execute(mock_ctx, field="User", properties=props, target="selection")
        assert res["status"] == "error", (props, res)
        assert res["code"] == "INVALID_PARAM"
        assert needle in res["message"], (props, res)
        assert not doc.createInstance.called


def test_fields_delete_validation_and_missing_ids(mock_ctx):
    tool = FieldsDelete()

    # Schema rejects non-list
    ok, err = tool.validate({"ids": "1"})
    assert ok is False
    assert err is not None and "ids" in err

    # Boolean rejected
    res = tool.execute(mock_ctx, ids=[True])
    assert res["status"] == "error"
    assert "no booleans" in res["message"]

    # Empty list
    res = tool.execute(mock_ctx, ids=[])
    assert res["status"] == "error"

    # Missing ID returns error mentioning comment_delete
    _attach_fields(mock_ctx.doc)

    res = tool.execute(mock_ctx, ids=[1, 1, 99])
    assert res["status"] == "error"
    assert res["code"] == "FIELD_NOT_FOUND"
    assert res["deleted_count"] == 0
    assert res["requested_count"] == 2
    assert res["missing_ids"] == [1, 99]
    assert "details" not in res
    assert "comment_delete" in res["message"]


def test_fields_delete_partial_missing_ids(mock_ctx):
    field1 = _mk_field()
    _attach_fields(mock_ctx.doc, field1)

    tool = FieldsDelete()
    res = tool.execute(mock_ctx, ids=[1, 42])
    assert res["status"] == "ok"
    assert res["deleted_count"] == 1
    assert res["requested_count"] == 2
    assert res["missing_ids"] == [42]
    field1.getAnchor().setString.assert_called_once_with("")


def test_fields_skip_annotations_in_list_and_delete(mock_ctx):
    ann_field = _mk_field(is_annotation=True)
    page_field = _mk_field(presentation=["Page 1", "1"])
    mock_enum = _attach_fields(mock_ctx.doc, ann_field, page_field)

    # field_list skips annotation; page_field gets ID 1
    res_list = FieldsList().execute(mock_ctx)
    assert res_list["status"] == "ok"
    assert res_list["field_count"] == 1
    assert res_list["fields"][0]["id"] == 1

    # field_delete skips annotation; ID 1 deletes page_field
    mock_enum.hasMoreElements.side_effect = [True, True, False]
    mock_enum.nextElement.side_effect = [ann_field, page_field]
    res_del = FieldsDelete().execute(mock_ctx, ids=[1])
    assert res_del["status"] == "ok"
    assert res_del["deleted_count"] == 1
    page_field.getAnchor().setString.assert_called_once_with("")
    ann_field.getAnchor().setString.assert_not_called()


def test_fields_insert_search_rolls_back_failed_insert(mock_ctx, monkeypatch):
    from plugin.tests.testing_utils import FakeUndoManager

    doc = mock_ctx.doc
    mgr = FakeUndoManager()
    doc.getUndoManager.return_value = mgr

    mock_cursor = MagicMock()
    mock_text = MagicMock()
    mock_text.createTextCursorByRange.return_value.getPropertyValue.return_value = None
    mock_cursor.getText.return_value = mock_text

    def _fail_insert(*_args, **_kwargs):
        mgr.record()
        raise RuntimeError("insert failed")

    mock_text.insertTextContent.side_effect = _fail_insert

    monkeypatch.setattr("plugin.writer.target_resolver.resolve_target_cursor", lambda ctx, t, o, **k: mock_cursor)
    mock_field = MagicMock()
    doc.createInstance.return_value = mock_field

    res = FieldsInsert().execute(mock_ctx, field="PageNumber", target="search", old_content="TARGET")
    assert res["status"] == "error"
    assert "rolled back" in res["message"]
    assert "insert failed" in res["message"]
    mock_cursor.setString.assert_called_once_with("")
    assert mgr.undone == 1


def test_fields_insert_search_locked_undo_does_not_delete(mock_ctx, monkeypatch):
    from plugin.doc.compound_undo import undo_unavailable_message

    doc = mock_ctx.doc
    mgr = MagicMock()
    mgr.isLocked.return_value = True
    doc.getUndoManager.return_value = mgr

    mock_cursor = MagicMock()
    mock_cursor.getText.return_value.createTextCursorByRange.return_value.getPropertyValue.return_value = None
    monkeypatch.setattr("plugin.writer.target_resolver.resolve_target_cursor", lambda ctx, t, o, **k: mock_cursor)
    mock_field = MagicMock()
    doc.createInstance.return_value = mock_field

    res = FieldsInsert().execute(mock_ctx, field="PageNumber", target="search", old_content="TARGET")
    assert res["status"] == "error"
    assert res["code"] == "UNDO_UNAVAILABLE"
    assert res["message"] == undo_unavailable_message("the insert of the field")
    mock_cursor.setString.assert_not_called()
    mgr.enterUndoContext.assert_not_called()


# --- where a field lives decides whether deleting it is safe -------------------------------


def _one_field_doc(doc, field):
    fields = MagicMock()

    def make_enum():
        enum = MagicMock()
        enum.hasMoreElements.side_effect = [True, False]
        enum.nextElement.return_value = field
        return enum

    fields.createEnumeration.side_effect = make_enum
    doc.getTextFields.return_value = fields


def test_fields_list_reports_where_each_field_is(mock_ctx, monkeypatch):
    """getTextFields() mixes header and footer fields in with the body's, and a page number in a
    footer is indistinguishable from one in the text without this."""
    from plugin.writer import match_location

    field = MagicMock()
    field.supportsService.return_value = False
    field.getPresentation.side_effect = ["Page 1", "1"]
    field.getPropertySetInfo.return_value.getProperties.return_value = ()
    _one_field_doc(mock_ctx.doc, field)
    monkeypatch.setattr(match_location, "describe_match_location", lambda *a, **k: "footer (page style 'Standard')")

    res = FieldsList().execute(mock_ctx)

    assert res["fields"][0]["location"] == "footer (page style 'Standard')"


def test_fields_list_location_falls_back_when_it_cannot_be_resolved(mock_ctx, monkeypatch):
    """An unlabelable anchor must not sink the whole listing."""
    from plugin.writer import match_location

    field = MagicMock()
    field.supportsService.return_value = False
    field.getPresentation.side_effect = ["Page 1", "1"]
    field.getPropertySetInfo.return_value.getProperties.return_value = ()
    _one_field_doc(mock_ctx.doc, field)

    def boom(*_a, **_k):
        raise RuntimeError("no anchor")

    monkeypatch.setattr(match_location, "describe_match_location", boom)

    res = FieldsList().execute(mock_ctx)

    assert res["status"] == "ok"
    assert res["fields"][0]["location"] == "unknown"


def test_fields_delete_says_what_it_removed_and_from_where(mock_ctx, monkeypatch):
    """Reported before the anchor is emptied — afterwards the two are indistinguishable."""
    from plugin.writer import match_location

    field = MagicMock()
    field.supportsService.return_value = False
    field.getPresentation.return_value = "Page Number"
    anchor = field.getAnchor.return_value
    _one_field_doc(mock_ctx.doc, field)
    monkeypatch.setattr(match_location, "describe_match_location", lambda *a, **k: "footer (page style 'Standard')")

    res = FieldsDelete().execute(mock_ctx, ids=[1])

    assert res["deleted_count"] == 1
    assert res["deleted"] == [{"content": "Page Number", "location": "footer (page style 'Standard')"}]
    anchor.setString.assert_called_with("")


def test_fields_disposal_is_document_disposed(mock_ctx):
    from plugin.framework.errors import DocumentDisposedError

    mock_ctx.doc.getTextFields.side_effect = DocumentDisposedError("gone")
    res = FieldsList().execute_safe(mock_ctx)
    assert res["status"] == "error"
    assert res["code"] == "DOCUMENT_DISPOSED"


def test_fields_delete_with_matching_snapshot_succeeds(mock_ctx):
    field = MagicMock()
    field.supportsService.return_value = False
    field.getPresentation.return_value = "Page 1"
    field.getPropertySetInfo.return_value.hasPropertyByName.return_value = False
    anchor = field.getAnchor.return_value
    _one_field_doc(mock_ctx.doc, field)

    list_res = FieldsList().execute(mock_ctx)
    assert list_res["status"] == "ok"
    snapshot = list_res["snapshot"]

    del_res = FieldsDelete().execute(mock_ctx, ids=[1], snapshot=snapshot)
    assert del_res["status"] == "ok"
    assert del_res["deleted_count"] == 1
    anchor.setString.assert_called_with("")


def test_fields_delete_snapshot_ignores_a_changed_presentation(mock_ctx):
    field = MagicMock()
    field.supportsService.return_value = False
    field.getPresentation.return_value = "Page 1"
    field.getPropertySetInfo.return_value.hasPropertyByName.return_value = False
    anchor = field.getAnchor.return_value
    _one_field_doc(mock_ctx.doc, field)

    list_res = FieldsList().execute(mock_ctx)
    assert list_res["status"] == "ok"
    snapshot = list_res["snapshot"]

    # Changing presentation text should not invalidate snapshot
    field.getPresentation.side_effect = ["Page 9", "9"]
    del_res = FieldsDelete().execute(mock_ctx, ids=[1], snapshot=snapshot)
    assert del_res["status"] == "ok"
    assert del_res["deleted_count"] == 1
    anchor.setString.assert_called_with("")


def test_fields_delete_with_stale_snapshot_fails(mock_ctx):
    field1 = MagicMock()
    field1.supportsService.return_value = False
    field1.getPresentation.return_value = "Page 1"
    field1.getPropertySetInfo.return_value.hasPropertyByName.return_value = False
    anchor1 = field1.getAnchor.return_value

    _one_field_doc(mock_ctx.doc, field1)
    list_res = FieldsList().execute(mock_ctx)
    assert list_res["status"] == "ok"
    snapshot = list_res["snapshot"]

    # Simulate document modification by having 2 fields now
    field2 = MagicMock()
    field2.supportsService.return_value = False
    field2.getPresentation.return_value = "Title"
    field2.getPropertySetInfo.return_value.hasPropertyByName.return_value = False

    fields = MagicMock()

    def make_two_enum():
        enum = MagicMock()
        enum.hasMoreElements.side_effect = [True, True, False]
        enum.nextElement.side_effect = [field1, field2]
        return enum

    fields.createEnumeration.side_effect = make_two_enum
    mock_ctx.doc.getTextFields.return_value = fields

    del_res = FieldsDelete().execute(mock_ctx, ids=[1], snapshot=snapshot)
    assert del_res["status"] == "error"
    assert del_res["code"] == "FIELD_LIST_STALE"
    assert del_res["deleted_count"] == 0
    anchor1.setString.assert_not_called()


def test_fields_delete_rollback_when_setString_raises(mock_ctx):
    field1 = MagicMock()
    field1.supportsService.return_value = False
    field1.getPresentation.return_value = "F1"
    field1.getPropertySetInfo.return_value.hasPropertyByName.return_value = False
    anchor1 = MagicMock()
    field1.getAnchor.return_value = anchor1

    field2 = MagicMock()
    field2.supportsService.return_value = False
    field2.getPresentation.return_value = "F2"
    field2.getPropertySetInfo.return_value.hasPropertyByName.return_value = False
    anchor2 = MagicMock()
    anchor2.setString.side_effect = RuntimeError("anchor clear failed")
    field2.getAnchor.return_value = anchor2

    field3 = MagicMock()
    field3.supportsService.return_value = False
    field3.getPresentation.return_value = "F3"
    field3.getPropertySetInfo.return_value.hasPropertyByName.return_value = False
    anchor3 = MagicMock()
    field3.getAnchor.return_value = anchor3

    fields = MagicMock()

    def make_enum():
        enum = MagicMock()
        enum.hasMoreElements.side_effect = [True, True, True, False]
        enum.nextElement.side_effect = [field1, field2, field3]
        return enum

    fields.createEnumeration.side_effect = make_enum
    mock_ctx.doc.getTextFields.return_value = fields

    mgr = mock_ctx.doc.getUndoManager()
    del_res = FieldsDelete().execute(mock_ctx, ids=[1, 2, 3])
    assert del_res["status"] == "error"
    assert del_res["deleted_count"] == 0
    assert "details" not in del_res
    assert "anchor clear failed" in del_res["message"]
    mgr.undo.assert_called_once()


def test_fields_delete_locked_undo_does_not_delete(mock_ctx):
    field = MagicMock()
    field.supportsService.return_value = False
    field.getPresentation.return_value = "Page 1"
    field.getPropertySetInfo.return_value.hasPropertyByName.return_value = False
    anchor = field.getAnchor.return_value
    _one_field_doc(mock_ctx.doc, field)

    mock_ctx.doc.getUndoManager().isLocked.return_value = True

    del_res = FieldsDelete().execute(mock_ctx, ids=[1])
    assert del_res["status"] == "error"
    assert del_res["code"] == "UNDO_UNAVAILABLE"
    anchor.setString.assert_not_called()


def test_document_properties_get_hides_product_udprops():
    props = UserDefinedProperties()
    props.values["Visible"] = "yes"
    props.values["WriterAgentGrammarCache"] = "secret"
    props.values["OfficeAgentGrammarCache"] = "secret2"
    doc = DocWithUserDefinedProperties(props)

    class _DocProps:
        def __init__(self):
            self.UserDefinedProperties = props
            self.Title = "T"
            self.Subject = "S"
            self.Author = "A"
            self.Description = "D"
            self.Keywords = ("k1",)

    doc.getDocumentProperties = lambda: _DocProps()

    ctx = MagicMock(doc=doc)
    with patch("plugin.framework.queue_executor.main.run", side_effect=lambda fn: fn()):
        res = DocumentPropertiesGet().execute(ctx)
    assert res["status"] == "ok"
    assert res["title"] == "T"
    assert res["user_defined"] == {"Visible": "yes"}
    assert "WriterAgentGrammarCache" in res["internal_omitted"]
    assert "WriterAgentGrammarCache" not in res["user_defined"]
    # Pre-rename WriterAgent* props are still written by shipped code, so both prefixes hide.
    assert "OfficeAgentGrammarCache" in res["internal_omitted"]
    assert "OfficeAgentGrammarCache" not in res["user_defined"]


def test_document_properties_set_writes_and_rejects_internal():
    props = UserDefinedProperties()
    doc = DocWithUserDefinedProperties(props)

    class _DocProps:
        def __init__(self):
            self.UserDefinedProperties = props
            self.Title = ""
            self.Subject = ""
            self.Author = ""
            self.Description = ""
            self.Keywords = ()

    bag = _DocProps()
    doc.getDocumentProperties = lambda: bag

    ctx = MagicMock(doc=doc)
    with patch("plugin.framework.queue_executor.main.run", side_effect=lambda fn: fn()):
        res = DocumentPropertiesSet().execute(ctx, title="New title", user_defined={"Custom": "v"})
    assert res["status"] == "ok"
    assert bag.Title == "New title"
    assert props.values["Custom"] == "v"
    assert "title" in res["updated"]

    bad = DocumentPropertiesSet().execute(ctx, user_defined={"WriterAgentSecret": "nope"})
    assert bad["status"] == "error"
    assert bad["code"] == "INVALID_PARAM"

    bad_new = DocumentPropertiesSet().execute(ctx, user_defined={"OfficeAgentSecret": "nope"})
    assert bad_new["status"] == "error"
    assert bad_new["code"] == "INVALID_PARAM"


def test_document_properties_set_coerces_user_defined_numbers():
    props = UserDefinedProperties()
    doc = DocWithUserDefinedProperties(props)

    class _DocProps:
        UserDefinedProperties = props
        Title = Subject = Author = Description = ""
        Keywords = ()

    doc.getDocumentProperties = lambda: _DocProps()
    ctx = MagicMock(doc=doc)
    tool = DocumentPropertiesSet()
    prepared = prepare_tool_call(tool, ctx, "document_set_properties", {"user_defined": {"Count": 5}})
    assert prepared.error is None, prepared.error
    with patch("plugin.framework.queue_executor.main.run", side_effect=lambda fn: fn()):
        res = tool.execute(ctx, **prepared.kwargs)
    assert res["status"] == "ok"
    assert props.values["Count"] == "5"

    bad_bool = prepare_tool_call(tool, ctx, "document_set_properties", {"user_defined": {"Flag": True}})
    assert bad_bool.error is None, bad_bool.error
    res_bool = tool.execute(ctx, **bad_bool.kwargs)
    assert res_bool["status"] == "error"
    assert res_bool["code"] == "INVALID_PARAM"


def test_document_properties_set_no_changes_and_conflicts():
    props = UserDefinedProperties()
    doc = DocWithUserDefinedProperties(props)

    class _DocProps:
        UserDefinedProperties = props
        Title = Subject = Author = Description = ""
        Keywords = ()

    doc.getDocumentProperties = lambda: _DocProps()
    ctx = MagicMock(doc=doc)

    empty = DocumentPropertiesSet().execute(ctx)
    assert empty["code"] == "NO_CHANGES"

    conflict = DocumentPropertiesSet().execute(ctx, user_defined={"Same": "a"}, remove_user_defined=["Same"])
    assert conflict["code"] == "INVALID_PARAM"

    bad_title = prepare_tool_call(DocumentPropertiesSet(), ctx, "document_set_properties", {"title": True})
    assert bad_title.error is not None
    assert bad_title.error["code"] == "VALIDATION_ERROR"

    bad_kw_item = DocumentPropertiesSet().execute(ctx, keywords=["ok", 1])
    assert bad_kw_item["code"] == "INVALID_PARAM"


def test_document_properties_set_partial_updated_on_ud_failure():
    props = UserDefinedProperties()
    doc = DocWithUserDefinedProperties(props)

    class _DocProps:
        def __init__(self):
            self.UserDefinedProperties = props
            self.Title = ""
            self.Subject = ""
            self.Author = ""
            self.Description = ""
            self.Keywords = ()

    bag = _DocProps()
    doc.getDocumentProperties = lambda: bag
    ctx = MagicMock(doc=doc)
    with patch("plugin.framework.queue_executor.main.run", side_effect=lambda fn: fn()), patch("plugin.writer.specialized.fields.set_document_property", side_effect=lambda _doc, key, _val: key != "bad"):
        res = DocumentPropertiesSet().execute(ctx, title="Saved title", user_defined={"good": "v", "bad": "x"})
    assert res["status"] == "error"
    assert res["code"] == "SET_PROPERTY_FAILED"
    assert bag.Title == "Saved title"
    assert res.get("details", {}).get("updated") == ["title", "user_defined:good"]


def test_document_properties_set_keywords_array():
    props = UserDefinedProperties()
    doc = DocWithUserDefinedProperties(props)

    class _DocProps:
        UserDefinedProperties = props
        Title = Subject = Author = Description = ""
        Keywords = ()

    bag = _DocProps()
    doc.getDocumentProperties = lambda: bag
    ctx = MagicMock(doc=doc)
    with patch("plugin.framework.queue_executor.main.run", side_effect=lambda fn: fn()):
        res = DocumentPropertiesSet().execute(ctx, keywords=["a", "b"])
    assert res["status"] == "ok"
    assert bag.Keywords == ("a", "b")


def test_fields_delete_prepare_coerces_scalar_id_string():
    prep = prepare_tool_call(FieldsDelete(), SimpleNamespace(doc_type="writer"), "field_delete", {"ids": "3"})
    assert prep.error is None
    assert prep.kwargs["ids"] == [3]


def test_fields_delete_prepare_coerces_list_elements_and_refuses_bool():
    prep = prepare_tool_call(FieldsDelete(), SimpleNamespace(doc_type="writer"), "field_delete", {"ids": ["3", 4.0]})
    assert prep.error is None
    assert prep.kwargs["ids"] == [3, 4]
    assert [type(x) for x in prep.kwargs["ids"]] == [int, int]

    prep_bool = prepare_tool_call(FieldsDelete(), SimpleNamespace(doc_type="writer"), "field_delete", {"ids": [True]})
    assert prep_bool.error is None
    assert prep_bool.kwargs["ids"][0] is True
    res = FieldsDelete().execute(MagicMock(), **prep_bool.kwargs)
    assert res["status"] == "error"
    assert "only integers" in res["message"]


def test_document_domain_lists_document_properties_on_every_app():
    from plugin.app import get_tools

    registry = get_tools()
    expected = {"document_get_properties", "document_set_properties", "document_get_font_embedding", "document_set_font_embedding"}
    for doc_type in ("writer", "calc", "draw", "impress"):
        tools = registry.get_tools(doc_type=doc_type, filter_doc_type=True, active_domain="document", exclude_tiers=None)
        names = {t.name for t in tools}
        assert expected <= names, (doc_type, names)
    # The Writer-only fields domain no longer carries the document tools.
    writer_fields = registry.get_tools(doc_type="writer", filter_doc_type=True, active_domain="fields", exclude_tiers=None)
    assert "field_list" in {t.name for t in writer_fields}
    assert expected.isdisjoint({t.name for t in writer_fields})


class _FakeSettings:
    def __init__(self, values):
        self.values = dict(values)

    def getPropertyValue(self, name):
        return self.values[name]

    def setPropertyValue(self, name, value):
        self.values[name] = value


def _embedding_ctx(values):
    settings = _FakeSettings(values)
    doc = MagicMock()
    doc.createInstance.return_value = settings
    ctx = MagicMock()
    ctx.doc = doc
    return ctx, settings


def test_document_font_embedding_get_and_set():
    from plugin.writer.specialized.fields import DocumentFontEmbeddingGet, DocumentFontEmbeddingSet

    ctx, settings = _embedding_ctx({"EmbedFonts": False, "EmbedLatinScriptFonts": True, "EmbedAsianScriptFonts": True, "EmbedComplexScriptFonts": True, "EmbedSystemFonts": False, "EmbedOnlyUsedFonts": False})
    got = DocumentFontEmbeddingGet().execute(ctx)
    assert got["status"] == "ok", got
    assert got["font_embedding"]["embed_fonts"] is False
    assert got["font_embedding"]["embed_latin_script_fonts"] is True

    res = DocumentFontEmbeddingSet().execute(ctx, embed_fonts=True, embed_only_used_fonts=True)
    assert res["status"] == "ok", res
    assert res["updated"] == ["embed_fonts", "embed_only_used_fonts"]
    assert settings.values["EmbedFonts"] is True
    assert settings.values["EmbedOnlyUsedFonts"] is True

    refused = DocumentFontEmbeddingSet().execute(ctx, embed_fonts=1)
    assert refused["code"] == "INVALID_PARAM"
    assert DocumentFontEmbeddingSet().execute(ctx)["code"] == "NO_CHANGES"


def test_document_font_embedding_unavailable_settings():
    from plugin.writer.specialized.fields import DocumentFontEmbeddingGet, DocumentFontEmbeddingSet

    doc = MagicMock()
    doc.createInstance.side_effect = RuntimeError("no settings service")
    ctx = MagicMock()
    ctx.doc = doc
    assert DocumentFontEmbeddingGet().execute(ctx)["code"] == "SETTINGS_UNAVAILABLE"
    assert DocumentFontEmbeddingSet().execute(ctx, embed_fonts=True)["code"] == "SETTINGS_UNAVAILABLE"
