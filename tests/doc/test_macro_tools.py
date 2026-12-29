# WriterAgent - tests for plugin.doc.macro_tools with fake script providers.
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from plugin.doc.macro_tools import DocumentScriptList, DocumentScriptRun, MacroList, MacroRun


class FakeLib:
    def __init__(self, modules: list[str]) -> None:
        self._modules = list(modules)

    def getElementNames(self) -> list[str]:
        return list(self._modules)


class FakeLibs:
    def __init__(self, libs: dict[str, FakeLib]) -> None:
        self._libs = libs

    def getElementNames(self) -> list[str]:
        return list(self._libs)

    def getByName(self, name: str) -> FakeLib:
        return self._libs[name]


class FakeScript:
    def __init__(self, macro: str, calls: list[tuple[str, tuple[Any, ...]]]) -> None:
        self._macro = macro
        self._calls = calls

    def invoke(self, args: tuple[Any, ...], _out: Any, _index: Any) -> Any:
        self._calls.append((self._macro, args))
        if self._macro == "WaAdd":
            return args[0] + args[1], (), args
        if self._macro == "WaSet":
            return None, (0,), ("changed-byref",)
        raise RuntimeError("macro boom")


class FakeProvider:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.uris: list[str] = []

    def getScript(self, uri: str) -> FakeScript:
        self.uris.append(uri)
        macro = uri.split("?", 1)[0].rsplit(".", 1)[-1]
        return FakeScript(macro, self.calls)


def _ctx(doc: Any) -> Any:
    return SimpleNamespace(doc=doc)


def _doc() -> tuple[Any, FakeProvider]:
    provider = FakeProvider()
    doc = SimpleNamespace(BasicLibraries=FakeLibs({"Standard": FakeLib(["WaProbe"])}), getScriptProvider=lambda: provider)
    return doc, provider


def test_macro_list_enumerates_libraries_and_modules():
    doc, _provider = _doc()
    result = MacroList().execute(_ctx(doc))
    assert result["status"] == "ok"
    assert result["libraries"] == [{"name": "Standard", "modules": ["WaProbe"]}]


def test_macro_run_requires_confirmation():
    doc, provider = _doc()
    refused = MacroRun().execute(_ctx(doc), module="WaProbe", macro="WaAdd", args=[2, 3])
    assert refused["code"] == "CONFIRMATION_REQUIRED"
    assert "Standard.WaProbe.WaAdd" in refused["message"]
    assert provider.calls == []
    assert provider.uris == []


def test_macro_run_invokes_with_args_and_byref_results():
    doc, provider = _doc()
    result = MacroRun().execute(_ctx(doc), module="WaProbe", macro="WaAdd", args=[2, 3], confirm=True)
    assert result["status"] == "ok", result
    assert result["result"] == 5
    assert result["args"] == [2, 3]
    assert provider.uris == ["vnd.sun.star.script:Standard.WaProbe.WaAdd?language=Basic&location=document"]

    byref = MacroRun().execute(_ctx(doc), module="WaProbe", macro="WaSet", args=["orig"], confirm=True)
    assert byref["args"] == ["changed-byref"]


def test_macro_run_missing_library_or_module():
    doc, _provider = _doc()
    assert MacroRun().execute(_ctx(doc), library="Nope", module="WaProbe", macro="WaAdd", confirm=True)["code"] == "MACRO_NOT_FOUND"
    assert MacroRun().execute(_ctx(doc), module="Nope", macro="WaAdd", confirm=True)["code"] == "MACRO_NOT_FOUND"


def test_macro_run_validation():
    doc, provider = _doc()
    ctx = _ctx(doc)
    assert MacroRun().execute(ctx, module="WaProbe;Drop", macro="WaAdd", confirm=True)["code"] == "INVALID_PARAM"
    assert MacroRun().execute(ctx, module="WaProbe", macro="WaAdd", args=[[1, 2]], confirm=True)["code"] == "INVALID_PARAM"
    assert MacroRun().execute(ctx, module="", macro="WaAdd", confirm=True)["code"] == "INVALID_PARAM"
    assert provider.calls == []


def test_macro_run_execution_failure_is_structured():
    doc, _provider = _doc()
    result = MacroRun().execute(_ctx(doc), module="WaProbe", macro="Boom", confirm=True)
    assert result["code"] == "MACRO_EXECUTION_FAILED"
    assert "macro boom" in result["message"]


def test_macro_list_without_basic_libraries():
    result = MacroList().execute(_ctx(SimpleNamespace()))
    assert result["code"] == "MACRO_UNAVAILABLE"


class _FakeStream:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self.closed = False

    def readBytes(self, n: int) -> bytes:
        chunk, self._data = self._data[:n], self._data[n:]
        return chunk

    def close(self) -> None:
        self.closed = True


class _FakeStorage:
    def __init__(self, elements: dict[str, Any]) -> None:
        self._elements = elements

    def getElementNames(self) -> list[str]:
        return list(self._elements)

    def openStorageElement(self, name: str, _mode: int) -> Any:
        return self._elements[name]

    def openStreamElement(self, name: str, _mode: int) -> Any:
        return _FakeStream(self._elements[name])


class _FakePyScript:
    def __init__(self, calls: list) -> None:
        self._calls = calls

    def invoke(self, args, _out, _index):
        self._calls.append(args)
        return "got:" + str(args[0]), (), args


class _FakePyProvider:
    def __init__(self) -> None:
        self.calls: list = []
        self.uris: list[str] = []

    def getScript(self, uri: str) -> Any:
        self.uris.append(uri)
        if "$hello" not in uri:
            return None
        return _FakePyScript(self.calls)


def _script_doc(provider: Any = None) -> tuple[Any, Any]:
    import zipfile

    prov = provider or _FakePyProvider()
    source = b"def hello(a):\n    return 'got:' + str(a)\n\ndef boom():\n    pass\n"
    pyscripts = _FakeStorage({"probe.py": source, "notes.txt": b"ignore me"})
    scripts = _FakeStorage({"python": pyscripts})
    root = _FakeStorage({"Scripts": scripts})

    def _store_to_url(url: str, _props: Any) -> None:
        path = url[len("file://") :] if url.startswith("file://") else url
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("Scripts/python/probe.py", source)

    doc = SimpleNamespace(getDocumentStorage=lambda: root, getScriptProvider=lambda: prov, storeToURL=_store_to_url)
    return doc, prov


def test_document_script_list_enumerates_files_and_functions():
    doc, _prov = _script_doc()
    result = DocumentScriptList().execute(_ctx(doc))
    assert result["status"] == "ok", result
    assert result["scripts"] == [{"script": "probe.py", "functions": ["hello", "boom"]}], result


def test_document_script_list_empty_without_scripts():
    doc = SimpleNamespace(getDocumentStorage=lambda: _FakeStorage({}))
    result = DocumentScriptList().execute(_ctx(doc))
    assert result == {"status": "ok", "scripts": []}


def test_document_script_run_requires_confirmation_and_validates():
    doc, prov = _script_doc()
    refused = DocumentScriptRun().execute(_ctx(doc), script="probe.py", function="hello", args=["x"])
    assert refused["code"] == "CONFIRMATION_REQUIRED" and prov.calls == [] and prov.uris == []
    assert DocumentScriptRun().execute(_ctx(doc), script="../probe.py", function="hello", confirm=True)["code"] == "INVALID_PARAM"
    assert DocumentScriptRun().execute(_ctx(doc), script="probe.py", function="bad-name", confirm=True)["code"] == "INVALID_PARAM"
    assert DocumentScriptRun().execute(_ctx(doc), script="probe.py", function="hello", args=[[1]], confirm=True)["code"] == "INVALID_PARAM"
    assert DocumentScriptRun().execute(_ctx(doc), script="missing.py", function="hello", confirm=True)["code"] == "SCRIPT_NOT_FOUND"
    assert prov.calls == []


def test_document_script_run_invokes_document_python():
    doc, prov = _script_doc()
    result = DocumentScriptRun().execute(_ctx(doc), script="probe.py", function="hello", args=["world"], confirm=True)
    assert result["status"] == "ok" and result["result"] == "got:world", result
    assert prov.uris == ["vnd.sun.star.script:probe.py$hello?language=Python&location=document"]
