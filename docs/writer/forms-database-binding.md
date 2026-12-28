# Form database binding (LO Base)

Form controls (ControlShapes) on Writer, Calc, and Draw/Impress pages can store
LibreOffice Base binding metadata: a form-level data source and command plus a
per-control column. The form tools expose that metadata on all of those hosts.
They do **not** open a database connection, run a query, or drive a live form controller.

## Probed UNO surface

Probes on LibreOffice 26.8.4.1 with the existing `form_create_control` path found:

| Level                                                              | UNO property     | Type                              | Writable | Notes                                                                                                                                                  |
| ------------------------------------------------------------------ | ---------------- | --------------------------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Form (`com.sun.star.form.component.DataForm`, `model.getParent()`) | `DataSourceName` | `string`                          | yes      | Any string is accepted; not checked against registered data sources.                                                                                   |
| Form                                                               | `Command`        | `string`                          | yes      | Table/query/SQL name, interpreted by `CommandType`.                                                                                                    |
| Form                                                               | `CommandType`    | `long`                            | yes      | `0` table, `1` query, `2` command/SQL. String/boolean rejected by UNO; out-of-range ints (e.g. `9`) are accepted by UNO, so the tools validate `0..2`. |
| Control model                                                      | `DataField`      | `string`                          | yes      | Database column bound to this control. Empty clears it.                                                                                                |
| Control model                                                      | `BoundField`     | `com.sun.star.beans.XPropertySet` | **no**   | Read-only; returns `None` without a live result set and raises `PropertyVetoException` on assignment. Not used.                                        |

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

Validation:

- Binding writes go to the control's parent DataForm; probed writable (with `DataField`
  on the control model) on Writer, Calc, Draw, and Impress. A control type without a
  `DataField` property is rejected on edit.
- `data_source_name`, `command`, and `data_field` must be strings; `command_type`
  accepts the enum string (and integer 0/1/2 for direct callers).
- On create, `data_source_name` is required when `command`, `command_type`, or
  `data_field` is supplied.
- On edit, parameters are partial updates. Passing `data_source_name=""` clears the
  form binding and also clears `command`, `command_type`, and this control's
  `data_field` unless those are passed in the same call.

Readback:

- `form_list_controls` adds a `binding` dict when any of the four values is set:
  `{data_source_name, command, command_type, data_field}` (`command_type` is the
  string label for 0/1/2; an unknown stored integer is returned as that integer).
- Create/edit results include the same `binding` dict when binding is effective.
  Clearing the binding omits the key.
- `form_create_control` and `form_create` apply form binding to the control's parent
  DataForm; every control created by the tools shares the page's default
  `Form`, so setting form-level binding on one control affects its siblings.

## Unsupported cases

- `BoundField`: read-only `XPropertySet`, not settable and `None` without a live
  form controller/result set; not exposed. Use `data_field` for the column.
- Data-aware flags (`InputRequired`, `ConvertEmptyToNull`, `EmptyIsNull`) and
  `DataFieldProperty` are not exposed.
- List-box data binding (`ListSource`, `ListSourceType`, `BoundColumn`) is not exposed.
- Form query options (`Filter`, `Order`, `ApplyFilter`, `EscapeProcessing`) and
  master/detail links (`MasterFields`, `DetailFields`) are not exposed.
- No validation that `data_source_name` is a registered data source, and no
  connection, row set, form controller, or SQL execution. A field-control type that
  lacks a `DataField` property is rejected.

## Tests

- Unit: `tests/writer/specialized/test_forms.py` (binding readback, schema keys,
  create/edit validation and clearing).
- UNO: `tests/writer/specialized/test_forms_uno.py` (Writer) and
  `tests/draw/test_form_binding_uno.py` (Draw, Impress, Calc create/edit/clear round-trips)
  (`test_form_list_controls_reports_binding_uno`, `test_form_create_database_binding_uno`,
  `test_form_edit_database_binding_and_reload_uno` including ODT save/reload).
