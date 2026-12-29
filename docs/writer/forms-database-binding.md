# Form database binding (LO Base)

Form controls (ControlShapes) on Writer, Calc, and Draw/Impress pages can store
LibreOffice Base binding metadata: a form-level data source and command plus a
per-control column. The form tools expose that metadata on all of those hosts.
They do **not** open a database connection, run a query, or drive a live form controller.

## Probed UNO surface

Probes on LibreOffice 26.8.4.1 with the existing `form_create_control` path found:

| Level                                                              | UNO property                          | Type                              | Writable | Notes                                                                                                                                                        |
| ------------------------------------------------------------------ | ------------------------------------- | --------------------------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Form (`com.sun.star.form.component.DataForm`, `model.getParent()`) | `DataSourceName`                      | `string`                          | yes      | Any string is accepted; not checked against registered data sources.                                                                                         |
| Form                                                               | `Command`                             | `string`                          | yes      | Table/query/SQL name, interpreted by `CommandType`.                                                                                                          |
| Form                                                               | `CommandType`                         | `long`                            | yes      | `0` table, `1` query, `2` command/SQL. String/boolean rejected by UNO; out-of-range ints (e.g. `9`) are accepted by UNO, so the tools validate `0..2`.       |
| Control model                                                      | `DataField`                           | `string`                          | yes      | Database column bound to this control. Empty clears it.                                                                                                      |
| Control model                                                      | `BoundField`                          | `com.sun.star.beans.XPropertySet` | **no**   | Read-only; returns `None` without a live result set and raises `PropertyVetoException` on assignment. Not used.                                              |
| Form                                                               | `Filter`, `Order`                     | `string`                          | yes      | Query clause texts; accepted as plain strings (no SQL validation, no execution).                                                                             |
| Form                                                               | `ApplyFilter`, `EscapeProcessing`     | `boolean`                         | yes      | Both default `true`; readback reports them only when false.                                                                                                  |
| Form                                                               | `MasterFields`, `DetailFields`        | `[]string`                        | yes      | Master/detail link field lists; written as typed `[]string` sequences. Absent on some hosts' DataForms (Impress probed): explicit sets fail, clearing skips. |
| Control model                                                      | `InputRequired`, `ConvertEmptyToNull` | `boolean`                         | yes      | Data-aware flags where the control exposes them (`ConvertEmptyToNull` is absent on list boxes, present on text fields).                                      |
| List/combo control                                                 | `ListSource`                          | `[]string`                        | yes      | Bound entries; written as a typed `[]string` sequence (a plain tuple is rejected by UNO).                                                                    |
| List/combo control                                                 | `ListSourceType`                      | `ListSourceType` enum             | yes      | 0 valuelist (default), 1 table, 2 query, 3 sql, 4 sqlpassthrough, 5 tablefields — mapped by set/readback probe.                                              |
| List/combo control                                                 | `BoundColumn`                         | `short`                           | yes      | Bound column index; default 1.                                                                                                                               |

Controls created by the form tools all join the page's default DataForm
named `Form`; `model.getParent()` returns it. A draw page can hold additional
DataForms (`dp.getForms().insertByName(...)`), and each control's parent form is the
owner of its binding. Form-level properties are shared by every control in that form.
`DataSourceName`, `Command`, `CommandType`, and `DataField` survive an ODT save/reload.

## Tool API

Parameters on `form_create_control`, `form_create` items, and
`form_edit_control` (all hosts):

- `data_source_name` (string) → form `DataSourceName`
- `command` (string) → form `Command`
- `command_type` (`"table"` | `"query"` | `"command"`) → form `CommandType` 0/1/2
- `data_field` (string) → control `DataField`
- `filter`, `order` (strings) → form `Filter`, `Order`
- `apply_filter`, `escape_processing` (booleans) → form `ApplyFilter`, `EscapeProcessing`
- `master_fields`, `detail_fields` (string lists) → form `MasterFields`, `DetailFields`
- `input_required`, `convert_empty_to_null` (booleans) → control flags of the same names where exposed
- `list_source` (string list) → control `ListSource`; `list_source_type` (`valuelist`/`table`/`query`/`sql`/`sqlpassthrough`/`tablefields`) → `ListSourceType`; `bound_column` (int ≥ 0) → `BoundColumn`

Validation:

- Binding writes go to the control's parent DataForm; probed writable (with `DataField`
  on the control model) on Writer, Calc, Draw, and Impress. A control type without a
  `DataField` property is rejected on edit.
- `data_source_name`, `command`, and `data_field` must be strings; `command_type`
  accepts the enum string (and integer 0/1/2 for direct callers).
- On create, `data_source_name` is required when `command`, `command_type`, `data_field`,
  `filter`, `order`, `master_fields`, or `detail_fields` is supplied. (List-box binding and
  the data-aware flags are source-independent and do not require it.)
- On edit, parameters are partial updates. Passing `data_source_name=""` clears the
  form binding and also clears `command`, `command_type`, this control's `data_field`,
  the form `Filter`/`Order` and master/detail lists, and `ListSource` unless those are
  passed in the same call. Clearing writes skip properties the host's form/control
  does not expose; explicit sets of an absent property fail instead.
- Booleans must be JSON booleans; string-list keys must be lists of strings;
  `bound_column` must be an integer ≥ 0; `list_source_type` accepts the label or its
  integer 0–5. All values validate before anything is written.

Readback:

- `form_list_controls` adds a `binding` dict when any core value is set or any extended
  value is non-default: `{data_source_name, command, command_type, data_field}` plus
  `filter`/`order` (when non-empty), `apply_filter`/`escape_processing` (only when false),
  `master_fields`/`detail_fields` (when non-empty), `input_required` (only when true),
  `convert_empty_to_null` (only when false), `list_source` (when non-empty),
  `list_source_type` (when not `valuelist`), and `bound_column` (when not 1).
  `command_type` and `list_source_type` are string labels; an unknown stored integer is
  returned as that integer.
- Create/edit results include the same `binding` dict when binding is effective.
  Clearing the binding omits the key.
- `form_create_control` and `form_create` apply form binding to the control's parent
  DataForm; every control created by the tools shares the page's default
  `Form`, so setting form-level binding on one control affects its siblings.

## Unsupported cases

- `BoundField`: read-only `XPropertySet`, not settable and `None` without a live
  form controller/result set; not exposed. Use `data_field` for the column.
- Data-aware flags not present on this build (`EmptyIsNull` does not exist on probed
  list-box/text controls) and the read-only `DataFieldProperty` name are not exposed.
- Form _font_ bold/italic style flags (`Font*IsBold`/`Font*IsItalic` on controls) are
  separate from these data-aware flags and are not part of binding metadata.
- List-box binding against a live row set (the bound column resolving against an actual
  table/query result) is not executed; only the metadata is stored, like the core binding.
- No validation that `data_source_name` is a registered data source, and no
  connection, row set, form controller, or SQL execution. A field-control type that
  lacks a `DataField` property is rejected.

## Tests

- Unit: `tests/writer/specialized/test_forms.py` (binding readback, schema keys,
  create/edit validation and clearing).
- UNO: `tests/writer/specialized/test_forms_uno.py` (Writer) and
  `tests/draw/test_form_binding_uno.py` (Draw, Impress, Calc create/edit/clear round-trips,
  plus the extended query/master-detail/list-box round-trip on Impress)
  (`test_form_list_controls_reports_binding_uno`, `test_form_create_database_binding_uno`,
  `test_form_edit_database_binding_and_reload_uno` including ODT save/reload).
