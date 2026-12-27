# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2024 John Balis
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Writer text fields — specialized fields domain."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from collections.abc import Iterator

import uno

from plugin.doc.compound_undo import next_agent_edit_undo_title
from plugin.doc.text_helpers import TrackedDeletions, iter_elements, textfield_service_name
from plugin.doc.udprops import get_document_property, list_user_defined_document_properties, read_builtin_document_properties, remove_document_property, set_document_property, write_builtin_document_properties
from plugin.framework.errors import is_disposal, reraise_if_disposed, uno_read
from plugin.framework.tool import ToolBase
from plugin.framework.uno_context import supports_service

from ..recorded_edit import commit_recorded_mutation, flag_tracked, flag_tracked_delete
from ..record_changes import insert_recorded_content
from ..match_location import LocationLabeler
from ..specialized_base import ToolWriterFieldBase, target_params
from ..target_resolver import insert_at_target


KNOWN_PROPERTIES = (
    "NumberingType",
    "IsDate",
    "SubType",
    "Format",
    "IsFixed",
    "DateTimeValue",
    "Content",
    "Author",
    "Level",
    "Offset",
    "Condition",
    "Placeholder",
    "Hint",
    "VariableName",
    "Value",
    "SequenceValue",
    "URL",
    "TargetFrame",
    "Name",
    "Representation",
    "Formula",
    "NumberFormat",
    "IsVisible",
    "Title",
    "Subject",
    "Initials",
    "SourceName",
    "ReferenceFieldPart",
    "ChapterFormat",
    "UserDataType",
    "DataBaseName",
    "DataTableName",
    "DataColumnName",
    "DataBaseURL",
    "DataCommandType",
    "SetNumber",
    "TrueContent",
    "FalseContent",
)

# Master-level settings a field exposes only through getTextFieldMaster() (User fields
# keep their value on the master; Database fields keep datasource/column on it).
MASTER_PROPERTIES: dict[str, tuple[str, ...]] = {
    "com.sun.star.text.fieldmaster.User": ("Name", "Content", "Value", "IsExpression"),
    "com.sun.star.text.fieldmaster.SetExpression": ("Name", "SubType"),
    "com.sun.star.text.fieldmaster.Database": ("DataBaseName", "DataTableName", "DataColumnName", "DataCommandType"),
}


def _field_master_properties(field: Any) -> dict[str, Any]:
    """Scalar readback of *field*'s TextFieldMaster (empty when the field has none)."""
    get_master = getattr(field, "getTextFieldMaster", None)
    if not callable(get_master):
        return {}
    try:
        master = get_master()
    except Exception as e:
        reraise_if_disposed(e)
        return {}
    if master is None:
        return {}
    try:
        services = master.getSupportedServiceNames()
    except Exception as e:
        reraise_if_disposed(e)
        return {}
    # PyUNO returns a tuple/list; a mock or placeholder object is not a real master.
    if not isinstance(services, (tuple, list)):
        return {}
    for service in services:
        names = MASTER_PROPERTIES.get(service)
        if not names:
            continue
        try:
            info = master.getPropertySetInfo()
            valid = {p.Name for p in info.getProperties()}
        except Exception as e:
            reraise_if_disposed(e)
            return {}
        properties: dict[str, Any] = {}
        for prop_name in names:
            if prop_name not in valid:
                continue
            try:
                value = master.getPropertyValue(prop_name)
            except Exception as e:
                reraise_if_disposed(e)
                continue
            if isinstance(value, (int, float, str, bool)):
                properties[prop_name] = value
        return properties
    return {}


def _iter_body_field_identity(doc: Any, hasher: Any) -> Iterator[tuple[int, Any, str, str, str]]:
    fields = doc.getTextFields()
    enum = fields.createEnumeration()
    labeler = LocationLabeler(doc)
    count = 0
    for field in iter_elements(enum):
        if supports_service(field, "com.sun.star.text.textfield.Annotation"):
            continue
        count += 1
        try:
            service = textfield_service_name(field)
        except Exception:
            service = ""
        try:
            presentation = field.getPresentation(False)
        except Exception as e:
            reraise_if_disposed(e)
            presentation = ""
        try:
            location = labeler.describe(field.getAnchor())
        except Exception as e:
            reraise_if_disposed(e)
            location = "unknown"
        hasher.update(f"{service}|{location}\n".encode("utf-8"))
        yield count, field, service, presentation, location


class FieldsUpdateAll(ToolWriterFieldBase):
    name: str | None = "field_update_all"
    description: str = "Refresh all text fields (dates, page numbers, cross-references). Call after changes that affect computed fields."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        doc = ctx.doc
        fields = doc.getTextFields()
        fields.refresh()

        enum = fields.createEnumeration()
        count = sum(1 for _f in iter_elements(enum))

        return {"status": "ok", "fields_refreshed": count}


class FieldsList(ToolWriterFieldBase):
    name: str | None = "field_list"
    description: str = (
        "List all text fields in the document: each row has its service, presentation, text content, properties, and (for fields backed by a field master) the master settings (variable name/content/value, database column). pending_deletion=true marks a field inside a pending tracked deletion."
    )
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        doc = ctx.doc
        results = []
        hasher = hashlib.sha256()
        service_props: dict[str, set[str]] = {}
        deletions = TrackedDeletions(doc)
        for field_id, field, service, presentation, location in _iter_body_field_identity(doc, hasher):
            try:
                content = field.getPresentation(True)
            except Exception as e:
                reraise_if_disposed(e)
                content = ""

            props = {}
            if service not in service_props:
                try:
                    info = field.getPropertySetInfo()
                    service_props[service] = {p.Name for p in info.getProperties()}
                except Exception as e:
                    reraise_if_disposed(e)
                    service_props[service] = set()

            valid_props = service_props[service]
            for prop_name in KNOWN_PROPERTIES:
                if prop_name in valid_props:
                    try:
                        val = field.getPropertyValue(prop_name)
                        if isinstance(val, (int, float, str, bool)):
                            props[prop_name] = val
                    except Exception as e:
                        reraise_if_disposed(e)

            master_props = _field_master_properties(field)
            row: dict[str, Any] = {"id": field_id, "service": service, "presentation": presentation, "content": content, "location": location, "properties": props}
            if master_props:
                row["master"] = master_props
            # A field inside struck text goes when the deletion is accepted.
            if deletions.overlaps(field.getAnchor()):
                row["pending_deletion"] = True
            results.append(row)

        return {"status": "ok", "field_count": len(results), "snapshot": hasher.hexdigest(), "fields": results}


def _field_count(doc: Any) -> int:
    return sum(1 for _field in iter_elements(doc.getTextFields().createEnumeration()))


class FieldsDelete(ToolWriterFieldBase):
    name: str | None = "field_delete"
    description: str = "Deletes one or more text fields from the document by their 1-based ID in the field_list snapshot. Pass the snapshot string from field_list to ensure IDs have not shifted."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"ids": {"type": "array", "items": {"type": "integer"}, "description": "A list of 1-based IDs representing the text fields to delete."}, "snapshot": {"type": "string", "description": "Optional snapshot hash from field_list to prevent deleting shifted fields."}},
        "required": ["ids"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        snapshot = kwargs.get("snapshot")
        raw_ids: list[Any] = kwargs["ids"]

        for item in raw_ids:
            if isinstance(item, bool) or not isinstance(item, int):
                return self._tool_error("Parameter 'ids' must contain only integers (no booleans).")

        cleaned_ids = list(dict.fromkeys(raw_ids))
        requested_count = len(cleaned_ids)
        if requested_count == 0:
            return self._tool_error("No field IDs provided.", requested_count=0, missing_ids=[])

        wanted = set(cleaned_ids)
        doc = ctx.doc
        hasher = hashlib.sha256()
        found: dict[int, tuple[Any, str]] = {}

        for field_id, field, _service, _presentation, location in _iter_body_field_identity(doc, hasher):
            if field_id in wanted:
                found[field_id] = (field, location)

        if snapshot is not None:
            current_snapshot = hasher.hexdigest()
            if current_snapshot != snapshot:
                return self._tool_error("Document fields have changed since field_list. Call field_list again.", code="FIELD_LIST_STALE", top_level={"deleted_count": 0})

        missing_ids = [fid for fid in cleaned_ids if fid not in found]

        if not found:
            return self._tool_error(f"No matching text fields found to delete (missing IDs: {missing_ids}). Use comment_delete to delete comments.", code="FIELD_NOT_FOUND", top_level={"deleted_count": 0, "requested_count": requested_count, "missing_ids": missing_ids})

        anchors = []
        deleted: list[dict[str, Any]] = []
        for field, where in found.values():
            anchor = field.getAnchor()
            try:
                what = field.getPresentation(True)
            except Exception as e:
                reraise_if_disposed(e)
                what = ""
            anchors.append(anchor)
            deleted.append({"content": what, "location": where})

        undo_title = next_agent_edit_undo_title()
        count_before = _field_count(doc)

        def delete_all() -> None:
            for anchor in anchors:
                # setString("") on the anchor removes only the field (same as footnote_delete); see test_fields_uno.py.
                anchor.setString("")

        err, recorded = commit_recorded_mutation(doc, ctx.ctx, undo_title, delete_all, what="this field deletion", rollback_msg="Failed to delete fields; the change was rolled back", deleted_count=0)
        if err is not None:
            return err

        result: dict[str, Any] = {"status": "ok", "message": f"Successfully deleted {len(deleted)} field(s).", "deleted_count": len(deleted), "requested_count": requested_count, "missing_ids": missing_ids, "deleted": deleted}
        # A recorded delete strikes the field and leaves it in the document, except inside the
        # agent's own pending insertion, where LibreOffice removes it outright.
        struck = len(deleted) - (count_before - _field_count(doc))
        if recorded and struck > 0:
            removed = len(deleted) - struck
            prefix = f"{removed} field(s) were deleted and " if removed else ""
            flag_tracked_delete(result, f"{prefix}{struck} field(s) are")
        return result


_ARABIC_COUNT_FIELDS = frozenset({"PageCount", "PageCountRange", "WordCount", "CharacterCount", "ParagraphCount", "TableCount", "GraphicObjectCount", "EmbeddedObjectCount"})
_DATABASE_FIELDS = frozenset({"DatabaseNextSet", "DatabaseNumberOfSet", "DatabaseSetNumber", "DatabaseName"})
_VARIABLE_MASTER_SERVICES: dict[str, str] = {"User": "com.sun.star.text.fieldmaster.User", "SetExpression": "com.sun.star.text.fieldmaster.SetExpression"}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _take_variable_name(properties: dict[str, Any]) -> tuple[str | None, str | None]:
    """Consume the variable-name key ('Name' or the SetExpression readback name 'VariableName')."""
    name = properties.pop("Name", None)
    variable_name = properties.pop("VariableName", None)
    if name is not None and variable_name is not None and name != variable_name:
        return None, "Name and VariableName must match when both are provided."
    value = name if name is not None else variable_name
    if value is None:
        return None, "A variable field needs a variable name in properties.Name or properties.VariableName."
    if not isinstance(value, str) or not value.strip():
        return None, "A variable name must be a non-empty string."
    return value, None


def _take_user_master_properties(properties: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    master_props: dict[str, Any] = {}
    for key in ("Content", "Value", "IsExpression"):
        if key in properties:
            master_props[key] = properties.pop(key)
    if "Content" in master_props and "Value" in master_props:
        return {}, "User field takes properties.Content (text) or properties.Value, not both."
    if "Content" in master_props and not isinstance(master_props["Content"], str):
        return {}, "Content must be a string."
    if "Value" in master_props:
        value = master_props["Value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return {}, "Value must be a number."
    if "IsExpression" in master_props and not isinstance(master_props["IsExpression"], bool):
        return {}, "IsExpression must be true or false."
    return master_props, None


def _get_or_create_field_master(doc: Any, service: str, name: str) -> tuple[Any, bool]:
    masters = doc.getTextFieldMasters()
    key = f"{service}.{name}"
    if masters.hasByName(key):
        return masters.getByName(key), False
    master = doc.createInstance(service)
    if not master:
        raise ValueError("could not create %s" % service)
    master.setPropertyValue("Name", name)
    return master, True


def _validate_conditional_properties(properties: dict[str, Any]) -> str | None:
    condition = properties.get("Condition")
    if not isinstance(condition, str) or not condition.strip():
        return "ConditionalText requires properties.Condition (a non-empty string)."
    for key in ("TrueContent", "FalseContent"):
        if key in properties and not isinstance(properties[key], str):
            return "%s must be a string." % key
    return None


def _validate_database_field_properties(properties: dict[str, Any]) -> str | None:
    for key in ("DataBaseName", "DataTableName", "Condition"):
        if key in properties and not isinstance(properties[key], str):
            return "%s must be a string." % key
    if "DataCommandType" in properties:
        command_type = properties["DataCommandType"]
        if not _is_int(command_type) or command_type not in (0, 1, 2):
            return "DataCommandType must be 0 (table), 1 (query), or 2 (command)."
    if "SetNumber" in properties:
        set_number = properties["SetNumber"]
        if not _is_int(set_number) or set_number < 1:
            return "SetNumber must be a positive integer."
    if "IsVisible" in properties and not isinstance(properties["IsVisible"], bool):
        return "IsVisible must be true or false."
    if "NumberingType" in properties:
        numbering = properties["NumberingType"]
        if not _is_int(numbering) or numbering < 0:
            return "NumberingType must be a non-negative integer."
    return None


class FieldsInsert(ToolWriterFieldBase):
    name: str | None = "field_insert"
    description: str = (
        "Insert a text field at the specified target position. "
        "Use target='beginning', 'end', or 'selection' to insert at those positions. "
        "Use target='search' with old_content to find and replace text. "
        "Supports native LibreOffice field types: 'PageNumber', 'PageCount', 'DateTime', 'Author', 'FileName', 'WordCount', "
        "'CharacterCount', 'ParagraphCount', 'TableCount', 'GraphicObjectCount', 'EmbeddedObjectCount', 'Annotation', "
        "'ConditionalText' (Condition, TrueContent, FalseContent), "
        "'SetExpression' (VariableName + Content; creates or reuses the variable master), "
        "'GetExpression' (Content names an existing SetExpression variable), "
        "'User' (Name + Content, or IsExpression/Value; creates or reuses the fieldmaster.User), "
        "'DatabaseNextSet', 'DatabaseNumberOfSet', 'DatabaseSetNumber', 'DatabaseName' "
        "(DataBaseName/DataTableName/DataCommandType plus Condition or SetNumber). "
        "Database merge fields use mail_merge_insert_field."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "field": {"type": "string", "description": ("The exact name of the text field service to create, excluding the 'com.sun.star.text.textfield.' prefix. Examples: 'PageNumber', 'ConditionalText', 'SetExpression', 'GetExpression', 'User', 'DatabaseSetNumber'.")},
            "properties": {
                "type": "object",
                "description": (
                    "Optional dictionary of UNO properties to apply to the field. Example: {'NumberingType': 4} for Arabic numbering, {'Condition': '1 == 1', 'TrueContent': 'Yes', 'FalseContent': 'No'} for ConditionalText, {'VariableName': 'total', 'Content': '5'} for SetExpression, or {'Name': 'Client', 'Content': 'Acme'} for User."
                ),
                "default": {},
            },
            **target_params("the field"),
        },
        "required": ["field"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        field_type = kwargs["field"]
        doc = ctx.doc

        properties = dict(kwargs.get("properties") or {})
        if field_type == "Database":
            # meta/merge Database fields need a fieldmaster.Database (data source, command,
            # column). mail_merge_insert_field owns that path; do not create a second one.
            return self._tool_error("Use mail_merge_insert_field to insert a Database merge field (it creates the required field master with data source, table, and column).", code="INVALID_PARAM")
        if field_type == "ConditionalText":
            err = _validate_conditional_properties(properties)
            if err is not None:
                return self._tool_error(err, code="INVALID_PARAM")
        elif field_type in _DATABASE_FIELDS:
            err = _validate_database_field_properties(properties)
            if err is not None:
                return self._tool_error(err, code="INVALID_PARAM")
        if field_type == "GetExpression":
            variable = properties.get("Content")
            if not isinstance(variable, str) or not variable.strip():
                return self._tool_error("GetExpression requires properties.Content (the variable name to show).", code="INVALID_PARAM")
            if not doc.getTextFieldMasters().hasByName("com.sun.star.text.fieldmaster.SetExpression." + variable):
                return self._tool_error(f"Variable '{variable}' is not defined. Insert a SetExpression field first.", code="VARIABLE_NOT_FOUND")
        if field_type == "PageNumber" or field_type in _ARABIC_COUNT_FIELDS or field_type == "DatabaseSetNumber":
            # Bare UNO PageNumber/DocStat count/DatabaseSetNumber fields default to
            # NumberingType=0 (CHARS_UPPER_LETTER); PageNumber also defaults to
            # SubType=PREV (blank on page 1).
            properties.setdefault("NumberingType", 4)
        if field_type == "PageNumber" and "SubType" not in properties:
            properties["SubType"] = uno.Enum("com.sun.star.text.PageNumberType", "CURRENT")

        applied = dict(properties)
        master = None
        post_insert_properties: dict[str, Any] = {}
        if field_type in _VARIABLE_MASTER_SERVICES:
            variable_name, err_msg = _take_variable_name(properties)
            if err_msg is not None:
                return self._tool_error(err_msg, code="INVALID_PARAM")
            assert variable_name is not None
            master_props: dict[str, Any] = {}
            if field_type == "SetExpression":
                content = properties.get("Content")
                if not isinstance(content, str) or not content.strip():
                    return self._tool_error("SetExpression requires properties.Content (the variable value/expression).", code="INVALID_PARAM")
                if "SubType" in properties and not _is_int(properties["SubType"]):
                    return self._tool_error("SubType must be an integer.", code="INVALID_PARAM")
            else:
                master_props, err_msg = _take_user_master_properties(properties)
                if err_msg is not None:
                    return self._tool_error(err_msg, code="INVALID_PARAM")
                if "IsVisible" in properties:
                    visible = properties.pop("IsVisible")
                    if not isinstance(visible, bool):
                        return self._tool_error("IsVisible must be true or false.", code="INVALID_PARAM")
                    # SwXTextField::attach inverts a pre-attach User IsVisible; apply it after insert.
                    post_insert_properties["IsVisible"] = visible
                if "Content" not in master_props and "Value" not in master_props:
                    master_key = f"{_VARIABLE_MASTER_SERVICES['User']}.{variable_name}"
                    if not doc.getTextFieldMasters().hasByName(master_key):
                        return self._tool_error("User field requires properties.Content (text) or properties.Value for a new variable.", code="INVALID_PARAM")
            try:
                master, created = _get_or_create_field_master(doc, _VARIABLE_MASTER_SERVICES[field_type], variable_name)
            except Exception as e:
                if is_disposal(e):
                    raise
                return self._tool_error(f"Failed to configure variable '{variable_name}': {e}")
            if field_type == "SetExpression":
                if created and "SubType" in properties:
                    try:
                        master.setPropertyValue("SubType", properties["SubType"])
                    except Exception as e:
                        if is_disposal(e):
                            raise
                        return self._tool_error(f"Failed to set master property 'SubType' to '{properties['SubType']}': {e}")
            else:
                desired_expr = master_props.get("IsExpression")
                if desired_expr is None and "Value" in master_props:
                    desired_expr = True
                if desired_expr is not None:
                    try:
                        master.setPropertyValue("IsExpression", bool(desired_expr))
                    except Exception as e:
                        if is_disposal(e):
                            raise
                        return self._tool_error(f"Failed to set master property 'IsExpression' to '{desired_expr}': {e}")
                if "Value" in master_props:
                    try:
                        master.setPropertyValue("Value", float(master_props["Value"]))
                    except Exception as e:
                        if is_disposal(e):
                            raise
                        return self._tool_error(f"Failed to set master property 'Value' to '{master_props['Value']}': {e}")
                elif "Content" in master_props:
                    try:
                        master.setPropertyValue("Content", master_props["Content"])
                    except Exception as e:
                        if is_disposal(e):
                            raise
                        return self._tool_error(f"Failed to set master property 'Content' to '{master_props['Content']}': {e}")

        full_service_name = f"com.sun.star.text.textfield.{field_type}"

        field = doc.createInstance(full_service_name)
        if not field:
            return self._tool_error(f"Failed to create field of type '{field_type}'.")
        if master is not None:
            try:
                field.attachTextFieldMaster(master)
            except Exception as e:
                if is_disposal(e):
                    raise
                return self._tool_error(f"Failed to attach the variable master: {e}")

        # Apply properties
        for key, value in properties.items():
            try:
                field.setPropertyValue(key, value)
            except Exception as e:
                # A closed document still reaches execute_safe as DOCUMENT_DISPOSED.
                if is_disposal(e):
                    raise
                return self._tool_error(f"Failed to set property '{key}' to '{value}': {e}")

        def insert(cursor: Any) -> dict[str, Any] | None:
            insert_recorded_content(doc, cursor.getText(), cursor, field)
            for key, value in post_insert_properties.items():
                try:
                    field.setPropertyValue(key, value)
                except Exception as e:
                    if is_disposal(e):
                        raise
                    return self._tool_error(f"Failed to set property '{key}' to '{value}': {e}")
            return None

        err, recorded = insert_at_target(ctx, kwargs, insert, what="the field")
        if err is not None:
            return err

        result: dict[str, Any] = {"status": "ok", "message": f"Successfully inserted {field_type} field.", "applied_properties": applied}
        if recorded:
            flag_tracked(result)
        return result


_EXCEL_PY_DAG_META = "ExcelPyDagMeta"


def _is_product_udprop(name: str) -> bool:
    # Both prefixes are product-internal: pre-rename documents carry WriterAgent*
    # properties, and shipped code still writes some (WriterAgentSessionID,
    # WriterAgentGeometricRegistry, WriterAgentSpillRegistry, WriterAgentNotebookJson),
    # so the OfficeAgent-only rename check leaked them into user_defined readback.
    return name.startswith("OfficeAgent") or name.startswith("WriterAgent") or name == _EXCEL_PY_DAG_META


class DocumentPropertiesGet(ToolBase):
    """Read built-in and user-defined document metadata."""

    # ToolBase, not ToolWriterFieldBase: document properties exist in Calc and Draw too.
    # specialized_cross_cutting is required because ToolBase leaves is_app_specialized_tool
    # False; without it, _is_specialized_domain_tool drops this tool from domain="fields".

    name: str | None = "document_get_properties"
    description: str = "Read document metadata: title, subject, author, description, keywords, and custom user-defined properties. Internal OfficeAgent product properties are listed by name only."
    tier: str = "specialized"
    specialized_domain: str | None = "fields"
    specialized_cross_cutting: ClassVar[bool] = True
    is_mutation: bool | None = False
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        builtins = read_builtin_document_properties(ctx.doc)
        user_defined: dict[str, str] = {}
        internal_omitted: list[str] = []
        for prop_name in list_user_defined_document_properties(ctx.doc):
            if _is_product_udprop(prop_name):
                internal_omitted.append(prop_name)
                continue
            val = get_document_property(ctx.doc, prop_name, default="")
            user_defined[prop_name] = str(val) if val is not None else ""
        return {"status": "ok", **builtins, "user_defined": user_defined, "internal_omitted": sorted(internal_omitted)}


class DocumentPropertiesSet(ToolBase):
    """Update built-in and user-defined document metadata."""

    # Inherits ToolBase with specialized_cross_cutting for the same reason as DocumentPropertiesGet.

    name: str | None = "document_set_properties"
    description: str = "Update document metadata. Pass only fields to change. Empty string clears a built-in text field; an empty keywords array clears keywords. User-defined values must be strings."
    tier: str = "specialized"
    specialized_domain: str | None = "fields"
    specialized_cross_cutting: ClassVar[bool] = True
    is_mutation: bool | None = True
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Document title (empty clears)."},
            "subject": {"type": "string", "description": "Subject (empty clears)."},
            "author": {"type": "string", "description": "Author (empty clears)."},
            "description": {"type": "string", "description": "Description (empty clears)."},
            "keywords": {"type": "array", "items": {"type": "string"}, "description": "Keyword list (empty array clears)."},
            "user_defined": {"type": "object", "additionalProperties": {"type": "string"}, "description": "Custom property names and string values to set."},
            "remove_user_defined": {"type": "array", "items": {"type": "string"}, "description": "Custom property names to remove."},
        },
        "required": [],
    }

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        title = kwargs.get("title")
        subject = kwargs.get("subject")
        author = kwargs.get("author")
        description = kwargs.get("description")
        keywords = kwargs.get("keywords")
        user_defined = kwargs.get("user_defined")
        remove_user_defined = kwargs.get("remove_user_defined")

        # The validator checks top-level JSON types, but not items inside arrays and objects.
        if keywords is not None and any(not isinstance(item, str) for item in keywords):
            return self._tool_error("keywords must be an array of strings.", code="INVALID_PARAM", parameter="keywords")

        ud_writes: dict[str, str] = {}
        if user_defined is not None:
            for key, val in user_defined.items():
                if not isinstance(key, str) or not isinstance(val, str):
                    return self._tool_error("user_defined keys and values must be strings.", code="INVALID_PARAM", parameter="user_defined")
                if _is_product_udprop(key):
                    return self._tool_error("Cannot set internal property %r." % key, code="INVALID_PARAM", parameter="user_defined")
                ud_writes[key] = val

        ud_removes: list[str] = []
        if remove_user_defined is not None:
            for key in remove_user_defined:
                if not isinstance(key, str):
                    return self._tool_error("remove_user_defined entries must be strings.", code="INVALID_PARAM", parameter="remove_user_defined")
                if key in ud_writes:
                    return self._tool_error("Cannot set and remove the same user-defined property %r." % key, code="INVALID_PARAM", parameter="user_defined")
                if _is_product_udprop(key):
                    return self._tool_error("Cannot remove internal property %r." % key, code="INVALID_PARAM", parameter="remove_user_defined")
                ud_removes.append(key)

        builtin_fields: dict[str, Any] = {k: v for k, v in (("title", title), ("subject", subject), ("author", author), ("description", description), ("keywords", keywords)) if v is not None}

        if not builtin_fields and not ud_writes and not ud_removes:
            return self._tool_error("No properties to set.", code="NO_CHANGES")

        updated: list[str] = list(write_builtin_document_properties(ctx.doc, **builtin_fields))
        removed: list[str] = []
        for key, val in ud_writes.items():
            if not set_document_property(ctx.doc, key, val):
                return self._tool_error("Could not write user-defined property %r." % key, code="SET_PROPERTY_FAILED", updated=updated, removed=removed)
            updated.append("user_defined:%s" % key)
        for key in ud_removes:
            if remove_document_property(ctx.doc, key):
                removed.append(key)
            else:
                return self._tool_error("Could not remove user-defined property %r." % key, code="REMOVE_PROPERTY_FAILED", updated=updated, removed=removed)
        return {"status": "ok", "updated": updated, "removed": removed}


# Font embedding lives on the document-bound com.sun.star.document.Settings
# service (doc.createInstance(...) returns the document's own settings object,
# so a fresh instance sees earlier writes). Tool parameter name -> UNO property.
_EMBED_FONT_PROPS = {
    "embed_fonts": "EmbedFonts",
    "embed_latin_script_fonts": "EmbedLatinScriptFonts",
    "embed_asian_script_fonts": "EmbedAsianScriptFonts",
    "embed_complex_script_fonts": "EmbedComplexScriptFonts",
    "embed_system_fonts": "EmbedSystemFonts",
    "embed_only_used_fonts": "EmbedOnlyUsedFonts",
}


def _document_settings(doc: Any) -> Any | None:
    return uno_read(lambda: doc.createInstance("com.sun.star.document.Settings"), None)


class DocumentFontEmbeddingGet(ToolBase):
    """Read the document font-embedding settings."""

    # ToolBase + cross-cutting like the document-properties tools: the Settings
    # service exists on Writer/Calc/Draw documents alike.

    name: str | None = "document_get_font_embedding"
    description: str = "Read font-embedding settings: whether fonts are embedded in the file, which script subsets and system fonts are included, and whether only used fonts are embedded."
    tier: str = "specialized"
    specialized_domain: str | None = "fields"
    specialized_cross_cutting: ClassVar[bool] = True
    is_mutation: bool | None = False
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        settings = _document_settings(ctx.doc)
        if settings is None:
            return self._tool_error("This document does not expose com.sun.star.document.Settings, so font embedding cannot be read.", code="SETTINGS_UNAVAILABLE")
        embedding: dict[str, bool] = {}
        for param, uno_prop in _EMBED_FONT_PROPS.items():
            val = uno_read(lambda p=uno_prop: settings.getPropertyValue(p), None)
            if type(val) is bool:
                embedding[param] = val
        return {"status": "ok", "font_embedding": embedding}


class DocumentFontEmbeddingSet(ToolBase):
    """Update the document font-embedding settings."""

    name: str | None = "document_set_font_embedding"
    description: str = "Update font-embedding settings. Pass only the settings to change. embed_fonts turns embedding on/off; the script subset and system-font flags only take effect while embedding is on; embed_only_used_fonts embeds just the fonts the document uses."
    tier: str = "specialized"
    specialized_domain: str | None = "fields"
    specialized_cross_cutting: ClassVar[bool] = True
    is_mutation: bool | None = True
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "embed_fonts": {"type": "boolean", "description": "Embed fonts in the document file."},
            "embed_latin_script_fonts": {"type": "boolean", "description": "Embed fonts for Latin script text."},
            "embed_asian_script_fonts": {"type": "boolean", "description": "Embed fonts for Asian script text."},
            "embed_complex_script_fonts": {"type": "boolean", "description": "Embed fonts for complex-script (RTL) text."},
            "embed_system_fonts": {"type": "boolean", "description": "Also embed system fonts."},
            "embed_only_used_fonts": {"type": "boolean", "description": "Embed only the fonts actually used in the document."},
        },
        "required": [],
    }

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        wanted = {param: kwargs[param] for param in _EMBED_FONT_PROPS if kwargs.get(param) is not None}
        for param, val in wanted.items():
            if type(val) is not bool:
                return self._tool_error("%s must be true or false." % param, code="INVALID_PARAM", parameter=param)
        if not wanted:
            return self._tool_error("No font-embedding settings to set.", code="NO_CHANGES")

        settings = _document_settings(ctx.doc)
        if settings is None:
            return self._tool_error("This document does not expose com.sun.star.document.Settings, so font embedding cannot be written.", code="SETTINGS_UNAVAILABLE")

        updated: list[str] = []
        failed: dict[str, str] = {}
        for param, val in wanted.items():
            uno_prop = _EMBED_FONT_PROPS[param]
            try:
                settings.setPropertyValue(uno_prop, val)
            except Exception as e:
                if is_disposal(e):
                    raise
                failed[param] = str(e)
                continue
            stored = uno_read(lambda p=uno_prop: settings.getPropertyValue(p), None)
            if stored is not val:
                failed[param] = "read back %r instead of %r" % (stored, val)
            else:
                updated.append(param)
        if failed:
            return self._tool_error("Some font-embedding settings could not be applied.", code="SET_PROPERTY_FAILED", updated=updated, failed_properties=failed)
        return {"status": "ok", "updated": updated}
