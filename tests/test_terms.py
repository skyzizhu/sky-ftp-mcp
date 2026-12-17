"""Fictitious names only. A real vocabulary must never be a test fixture."""
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from ftp_mcp import config, files, search, terms
from ftp_mcp.transport import entry


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    site = config.Site(user="test", host="example.invalid", port=21, root="/r", protocol="ftps")
    data = {"/r": [entry("星河公司", "dir")] + [
        entry(name, "file", 2, "20260101") for name in (
            "星河公司验收V2.docx", "XH验收V10.docx", "星河集团-XH验收.pdf",
            "AXH2验收.docx", "XH2验收.docx", "星河公司二部验收.docx")],
        "/r/星河公司": [entry("验收.docx", "file", 3, "20260101")]}
    store = SimpleNamespace(list=lambda path: data[path])
    def execute(*args, **kwargs):
        return search.Index(site, store, "one").execute(*args, **kwargs)
    return execute


def install():
    terms.save(terms.Vocabulary([(2, ["XH", "星河公司", "星河集团"]), (3, ["XH 2", "星河公司二部"])]))


def paths(result):
    return [row["path"] for row in result["entries"]]


def test_equivalents_and_boundaries(run):
    install()
    for word in ("XH", "ｘｈ", "星河公司", "星河集团"):
        result = run("files", query=word+" 验收", extension="docx", in_path=True)
        assert result["term_mapping"] == "applied"
        assert set(paths(result)) == {"/星河公司验收V2.docx", "/XH验收V10.docx", "/星河公司/验收.docx"}
    assert paths(run("directories", query="XH")) == ["/星河公司"]
    assert set(paths(run("files", query="XH 2 验收"))) == {"/XH2验收.docx", "/星河公司二部验收.docx"}
    assert run("files", query="验收")["term_mapping"] == "unmatched"
    assert run("statistics", query="XH")["files"] == 3
    first = run("files", query="XH", limit=1)
    more = run("files", query="XH", offset=first["next_offset"])
    assert len(set(paths(first)+paths(more))) == 3


def test_versions_and_literal(run):
    install()
    versions = run("versions", query="星河集团验收.docx")
    assert paths(versions) == ["/XH验收V10.docx", "/星河公司验收V2.docx"]
    assert len({v["version_group"] for v in versions["entries"]}) == 1
    assert all(v["version_group"] == "星河集团验收" for v in versions["entries"])
    for kwargs in (dict(query="星河集团验收V2.docx", match="exact"),
                   dict(query="星河集团验收*", match="glob"),
                   dict(query="星河集团验收", use_mapping=False)):
        result = run("files", **kwargs)
        assert not paths(result) and result["term_mapping"] == "literal"
    with pytest.raises(PermissionError, match="无法列举"):
        run("files", query="验收", path="/XH")


def test_reload_without_rebuild(run):
    assert run("files", query="XH")["term_mapping"] == "not_configured"
    install()
    mapped = run("files", query="XH")
    assert mapped["scanned_now"] == 0 and "/星河公司验收V2.docx" in paths(mapped)
    terms.save(terms.Vocabulary([(1, ["YX", "星河公司"])]))
    assert "/星河公司验收V2.docx" not in paths(run("files", query="XH"))
    assert "/星河公司验收V2.docx" in paths(run("files", query="YX"))
    target = config.HOME/terms.FILE
    with pytest.raises(PermissionError):
        files.local_path(SimpleNamespace(local=config.HOME, exclude_patterns=()), terms.FILE)
    target.write_text("broken", encoding="utf8")
    with pytest.raises(terms.InvalidMap):
        run("files", query="YX")
    assert run("files", query="验收", use_mapping=False)["entries"]
    target.unlink()
    assert run("files", query="YX")["term_mapping"] == "not_configured"


def test_validate_import(tmp_path, monkeypatch):
    import openpyxl
    monkeypatch.setattr(config, "HOME", tmp_path)
    path = tmp_path/"placeholder.xlsx"
    with ZipFile(path, "w"):
        pass
    rows = [["名词1", "名词2", "映射词", "简介"], ["公司甲", "甲一、甲二", "AA", "ignore"]]
    def cells(**kwargs):
        for row in rows:
            yield [SimpleNamespace(value=v, data_type="f" if v=="=1" else "s") for v in row]
    mock = SimpleNamespace(active=SimpleNamespace(iter_rows=cells), close=lambda: None)
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *a, **kw: mock)
    terms.save(terms.read_excel(path))
    assert terms.load().rows == [["AA", "公司甲", "甲一", "甲二"]]
    for bad in (["乙", "", "ａ a"], ["甲二", "", "BB"], ["乙", "", None], ["乙", "", "=1"]):
        rows.append(bad)
        with pytest.raises(terms.InvalidMap):
            terms.read_excel(path)
        rows.pop()
    assert terms.load().rows == [["AA", "公司甲", "甲一", "甲二"]]
