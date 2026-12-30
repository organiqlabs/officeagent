from plugin.testing_runner import native_test
from plugin.tests.testing_utils import TestingFactory, with_native_doc
from com.sun.star.text.TextContentAnchorType import AT_PARAGRAPH


@native_test
@with_native_doc("writer")
def test_get_page_for_paragraph_with_table(ctx, doc):
    """Test get_page_for_paragraph resolves correctly when tables exist."""
    import time
    import uno
    from plugin.doc.document_helpers import DocumentService

    text = doc.getText()
    cursor = text.createTextCursor()

    # 0: Page 1, paragraph
    text.insertString(cursor, "First paragraph\n", False)

    # 1: Page 1, table (2x2)
    table = doc.createInstance("com.sun.star.text.TextTable")
    table.initialize(2, 2)
    text.insertTextContent(cursor, table, False)

    # 2: Page 1, paragraph after table
    text.insertString(cursor, "Paragraph after table", False)
    text.insertControlCharacter(cursor, 0, False)

    # 3: Page 2, paragraph
    cursor.setPropertyValue("BreakType", uno.Enum("com.sun.star.style.BreakType", "PAGE_BEFORE"))
    text.insertString(cursor, "Page 2 paragraph", False)

    # Let layout settle
    # Give it a moment to layout pages, as getPage relies on view layout
    time.sleep(0.5)

    ds = DocumentService()

    # Test paragraph before table
    page = ds.get_page_for_paragraph(doc, 0)
    assert page == 1

    # Test table itself (index 1)
    page = ds.get_page_for_paragraph(doc, 1)
    assert page == 1

    # Test paragraph after table (index 2)
    page = ds.get_page_for_paragraph(doc, 2)
    assert page == 1

    # Test paragraph on page 2 (index 3)
    page = ds.get_page_for_paragraph(doc, 3)
    assert page == 2


@native_test
@with_native_doc("writer")
def test_writer_snapshot_lists_chart_frame_image_and_names_delete_them_uno(ctx, doc):
    """Writer snapshot lists chart/frame/image with names that chart_delete and shape_delete accept."""
    from plugin.calc.charts import ChartDelete, ChartUpsert
    from plugin.doc.document_helpers import get_document_context_for_chat
    from plugin.draw.shapes import DeleteShape
    from plugin.tests.testing_utils import TestingFactory

    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    text = doc.getText()
    cur = text.createTextCursor()
    cur.gotoStart(False)
    text.insertString(cur, "Intro paragraph here.", False)

    chart_res = ChartUpsert().execute(tool_ctx, chart_type="bar", headers=["k", "v"], rows=[["a", 1], ["b", 2]])
    assert chart_res.get("status") == "ok", chart_res
    chart_name = chart_res["name"]

    frame = doc.createInstance("com.sun.star.text.TextFrame")
    frame.Name = "Frame1"
    cur.gotoEnd(False)
    text.insertTextContent(cur, frame, False)

    graphic = doc.createInstance("com.sun.star.text.TextGraphicObject")
    graphic.Name = "Image1"
    cur.gotoEnd(False)
    text.insertTextContent(cur, graphic, False)

    snap = get_document_context_for_chat(doc, ctx=ctx)
    lines = snap.splitlines()
    assert any(chart_name in line and "Chart" in line for line in lines), snap
    assert any("Frame1" in line and "TextFrame" in line for line in lines), snap
    assert any("Image1" in line and "Image" in line for line in lines), snap

    del_chart = ChartDelete().execute(tool_ctx, name=chart_name)
    assert del_chart.get("status") == "ok", del_chart
    assert not doc.getEmbeddedObjects().hasByName(chart_name)

    del_frame = DeleteShape().execute(tool_ctx, name="Frame1")
    assert del_frame.get("status") == "ok", del_frame
    assert not doc.getTextFrames().hasByName("Frame1")

    fresh_snap = get_document_context_for_chat(doc, ctx=ctx)
    assert chart_name not in fresh_snap
    assert "Frame1" not in fresh_snap


@native_test
def test_scratch_documents_excluded_from_open_documents_and_events_uno(ctx):
    """Scratch documents stay out of open_documents and deferred event reports; user-hidden docs count."""
    from plugin.doc.document_helpers import DocumentService
    from plugin.framework.errors import best_effort
    from plugin.framework.scratch_writer import close_scratch_document, is_scratch_document, load_scratch_document, run_after_scratch_loads
    from plugin.framework.uno_context import create_property_value, get_desktop, get_runtime_uid
    from plugin.framework.uno_listeners import install_view_doc_listener

    desktop = get_desktop(ctx)
    svc = DocumentService()
    reported_uid_sets: list[list[str]] = []

    def _on_event(_source):
        run_after_scratch_loads(lambda: reported_uid_sets.append([get_runtime_uid(d) for d in svc.open_documents()]))

    listener = install_view_doc_listener(ctx, _on_event, "test_scratch_uno", on_unload=_on_event)
    user_hidden = None
    scratch_doc = None
    try:
        user_hidden = desktop.loadComponentFromURL("private:factory/scalc", "_blank", 0, (create_property_value("Hidden", True),))
        assert user_hidden is not None
        user_uid = get_runtime_uid(user_hidden)
        assert user_uid
        assert any(user_uid in uids for uids in reported_uid_sets), reported_uid_sets
        assert user_uid in [get_runtime_uid(d) for d in svc.open_documents()]

        reports_before = len(reported_uid_sets)
        scratch_doc = load_scratch_document(desktop, "private:factory/sdraw")
        assert scratch_doc is not None
        scratch_uid = get_runtime_uid(scratch_doc)
        assert scratch_uid
        assert is_scratch_document(scratch_doc) is True
        assert len(reported_uid_sets) > reports_before
        assert all(scratch_uid not in uids for uids in reported_uid_sets), reported_uid_sets
        assert scratch_uid not in [get_runtime_uid(d) for d in svc.open_documents()]

        close_scratch_document(scratch_doc)
        assert is_scratch_document(scratch_doc) is False
        assert all(scratch_uid not in uids for uids in reported_uid_sets), reported_uid_sets
        assert scratch_uid not in [get_runtime_uid(d) for d in svc.open_documents()]
        scratch_doc = None
    finally:
        if listener is not None:
            broadcaster = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.GlobalEventBroadcaster", ctx)
            best_effort(lambda: broadcaster.removeDocumentEventListener(listener), "remove listener")
        if scratch_doc is not None:
            best_effort(lambda: close_scratch_document(scratch_doc), "close scratch draw doc")
        if user_hidden is not None:
            best_effort(lambda: TestingFactory.close_doc(user_hidden), "close user hidden calc doc")


@native_test
def test_page_count_in_print_preview_uno(ctx):
    from plugin.doc.document_helpers import DocumentService
    from plugin.framework.errors import UnoObjectError, best_effort
    from plugin.framework.uno_context import execute_dispatch, get_desktop

    desktop = get_desktop(ctx)
    doc = desktop.loadComponentFromURL("private:factory/swriter", "_blank", 0, ())
    try:
        doc.getText().setString("Hello preview")
        execute_dispatch(ctx, doc.getCurrentController(), ".uno:PrintPreview")
        assert not hasattr(doc.getCurrentController(), "getViewCursor")
        ds = DocumentService()
        assert ds.get_page_count(doc) == 1
        try:
            ds.get_page_for_paragraph(doc, 0)
        except UnoObjectError as exc:
            assert "Get view cursor failed" in str(exc)
        else:
            raise AssertionError("Expected UnoObjectError for get_page_for_paragraph in Print Preview")
    finally:
        best_effort(lambda: TestingFactory.close_doc(doc), "close preview writer doc")


@native_test
@with_native_doc("writer", reuse=False)
def test_chat_context_objects_leave_out_struck_text_uno(ctx, doc):
    """The chat-context object lines show a frame's text and an anchor excerpt without pending deletions."""
    from plugin.doc.document_helpers import get_document_context_for_chat
    from tests.writer.doc_builders import reset_body, strike_substring

    reset_body(doc, ctx, "Intro keeps DELINLINE word here.")
    text = doc.getText()
    frame = doc.createInstance("com.sun.star.text.TextFrame")
    frame.setPropertyValue("AnchorType", AT_PARAGRAPH)
    text.insertTextContent(text.getStart(), frame, False)
    frame.setName("Fr1")
    frame.getText().setString("Frame keeps FRAMEDEL word.")
    strike_substring(doc, frame.getText(), "FRAMEDEL ", ctx=ctx, author="Alice")
    strike_substring(doc, text, "DELINLINE ", ctx=ctx, author="Alice")

    objects = get_document_context_for_chat(doc, ctx=ctx).split("Objects (index, kind, name, anchor):", 1)[1]
    assert 'text: "Frame keeps word."' in objects, objects
    assert 'in "Intro keeps word here."' in objects, objects


@native_test
@with_native_doc("writer", reuse=False)
def test_chat_context_lists_math_formulas_as_tex_uno(ctx, doc):
    """Plain-text chat excerpts carry no Math OLE characters, so the snapshot lists the formulas after the excerpt."""
    from plugin.doc.document_helpers import get_document_context_for_chat
    from plugin.tests.testing_utils import mark_windows_math_ole_doc
    from plugin.writer.math.math_mml_convert import convert_latex_to_starmath, insert_writer_math_formula
    from tests.writer.doc_builders import reset_body

    reset_body(doc, ctx, "Energy is ")
    text = doc.getText()
    cursor = text.createTextCursor()
    cursor.gotoEnd(False)

    first = convert_latex_to_starmath(ctx, "E = mc^2", display_block=False)
    assert first.ok, first.error_message
    insert_writer_math_formula(doc, cursor, first.starmath, display_block=False, source_tex="E = mc^2")
    text.insertString(cursor, " and half of one is ", False)

    second = convert_latex_to_starmath(ctx, r"\frac{1}{2}", display_block=False)
    assert second.ok, second.error_message
    insert_writer_math_formula(doc, cursor, second.starmath, display_block=False)

    snap = get_document_context_for_chat(doc, ctx=ctx)
    mark_windows_math_ole_doc(doc)
    cursor = None

    assert "Energy is" in snap, snap
    assert "Math formulas in this document" in snap, snap
    # Preserved source TeX is listed verbatim, inline-delimited.
    assert "$E = mc^2$" in snap, snap
    # Without provenance the StarMath converts to TeX for the appendix.
    assert "frac" in snap, snap
    # The appendix replaces the old pointer-only hint when it lists formulas.
    assert "Call get_content to read them as TeX." not in snap, snap


@native_test
def test_smath_document_classifies_as_math_uno(ctx):
    """A real private:factory/smath doc is MATH (FormulaProperties service) and yields chat context.

    Regression: the service was probed as com.sun.star.formula.FormulaDocument,
    which no smath document supports, so Math docs classified UNKNOWN and the
    chat-context Math branch was unreachable.
    """
    from plugin.doc.document_helpers import get_document_context_for_chat
    from plugin.framework.doc_type import DocumentType, doc_type_str_from_doc, get_document_type, is_math
    from plugin.framework.scratch_writer import close_scratch_document, load_scratch_document
    from plugin.framework.uno_context import get_desktop

    desktop = get_desktop(ctx)
    assert desktop is not None
    doc = load_scratch_document(desktop, "private:factory/smath")
    assert doc is not None
    try:
        doc.Formula = "a^2 + b^2 = c^2"
        assert get_document_type(doc) == DocumentType.MATH
        assert is_math(doc) is True
        assert doc_type_str_from_doc(doc) == "math"
        assert get_document_context_for_chat(doc, ctx=ctx) == "[Math formula]\na^2 + b^2 = c^2"
    finally:
        close_scratch_document(doc)


@native_test
def test_factory_documents_match_document_services_uno(ctx):
    """Every DOCUMENT_SERVICES constant names a service its factory document really supports.

    Regression: MATH_DOCUMENT_SERVICE named a nonexistent FormulaDocument service, so
    real Math documents classified UNKNOWN (probed: smath supports FormulaProperties only).
    """
    from plugin.framework.doc_type import CALC_DOCUMENT_SERVICE, DRAW_DOCUMENT_SERVICE, IMPRESS_DOCUMENT_SERVICE, MATH_DOCUMENT_SERVICE, TEXT_DOCUMENT_SERVICE, DocumentType, get_document_type
    from plugin.framework.scratch_writer import close_scratch_document, load_scratch_document
    from plugin.framework.uno_context import get_desktop

    desktop = get_desktop(ctx)
    assert desktop is not None
    cases = (
        ("private:factory/swriter", TEXT_DOCUMENT_SERVICE, DocumentType.WRITER),
        ("private:factory/scalc", CALC_DOCUMENT_SERVICE, DocumentType.CALC),
        ("private:factory/simpress", IMPRESS_DOCUMENT_SERVICE, DocumentType.IMPRESS),
        ("private:factory/sdraw", DRAW_DOCUMENT_SERVICE, DocumentType.DRAW),
        ("private:factory/smath", MATH_DOCUMENT_SERVICE, DocumentType.MATH),
    )
    for factory, service, expected in cases:
        doc = load_scratch_document(desktop, factory)
        assert doc is not None, factory
        try:
            assert service in list(doc.getSupportedServiceNames()), (factory, service)
            assert get_document_type(doc) == expected, factory
        finally:
            close_scratch_document(doc)
