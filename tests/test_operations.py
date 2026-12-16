"""Safety properties independent of any production site."""
from contextlib import nullcontext
import io
from unittest.mock import Mock
from pathlib import Path
import tomllib

import pytest

from ftp_mcp import config, service
from ftp_mcp.files import Files, local_path
from ftp_mcp.streams import download, UploadReader
from ftp_mcp.transport import entry


def test_distribution_version():
    from ftp_mcp import __version__
    project=Path(__file__).resolve().parents[1]/"pyproject.toml"
    assert tomllib.loads(project.read_text("utf8"))["project"]["version"]==__version__


@pytest.fixture
def site(tmp_path,monkeypatch):
    monkeypatch.setattr(config,"HOME",tmp_path/"settings")
    monkeypatch.setattr(config,"FILE",config.HOME/"sites.json")
    return config.Site(host="example.invalid",user="demo",port=21,protocol="ftps",
                       local=str(tmp_path),root="/files")


@pytest.mark.parametrize("path",["/","","/./","//.//"])
def test_empty_root_never_mutates(site,path):
    store=Mock()
    store.list.return_value=[]
    fs=Files(site,store)
    for action,args in [(fs.delete,(path,"dir")),(fs.move,(path,"/dest",False)),
                        (fs.rename,(path,"/name")),(fs.create,(path,"dir",True))]:
        with pytest.raises(PermissionError):
            action(*args)
    assert not store.mock_calls and not fs.changed


def test_move_requires_explicit_destination(site):
    store=Mock()
    with pytest.raises(ValueError,match="目标目录"):
        Files(site,store).move("/old/example","",False)
    assert not store.mock_calls


@pytest.mark.parametrize("action",["create","rename","move","delete","upload","download"])
def test_permissions_checked_before_login(site,monkeypatch,action):
    monkeypatch.setattr(service,"sites",lambda:{"d":site})
    connect=Mock()
    monkeypatch.setattr(service,"connect",connect)
    with pytest.raises(ValueError,match="未开启权限"):
        service.run("d",action)
    connect.assert_not_called()


def test_partial_parent_creation_invalidates_index(site,monkeypatch):
    site.write=True
    monkeypatch.setattr(service,"sites",lambda:{"d":site})
    store=Mock()
    store.list.return_value=[]
    store.mkdir.side_effect=[None,PermissionError("denied")]
    monkeypatch.setattr(service,"connect",lambda s:nullcontext(store))
    spy=Mock()
    monkeypatch.setattr(service,"invalidate",spy)
    with pytest.raises(ValueError):
        service.run("d","create","/a/b/c","dir",True)
    spy.assert_called_once_with("d",site,{"/a"})


def test_failed_config_save_preserves_previous_file(site,monkeypatch):
    config.save({"a":site})
    monkeypatch.setattr(config.os,"replace",Mock(side_effect=PermissionError()))
    with pytest.raises(PermissionError):
        config.save({"b":site})
    assert config.sites()=={"a":site} and list(config.HOME.iterdir())==[config.FILE]
    for name in ("sites.json","index-v1/demo.db","audit.log.1"):
        with pytest.raises(PermissionError):
            local_path(site,"settings/"+name)


@pytest.mark.parametrize("size,budget,error",[(6,20,"校验失败"),(2,20,"声明"),(None,2,"上限")])
def test_failed_download_never_publishes(tmp_path,size,budget,error):
    dest=tmp_path/"out"
    def receive(path,sink):
        assert not dest.exists()
        sink(b"abc")
    store=Mock()
    store.get.side_effect=receive
    with pytest.raises(ValueError,match=error):
        download(store,"/data",dest,size,budget,"")
    assert not list(tmp_path.iterdir())


def test_concurrent_download_target_kept(tmp_path):
    target=tmp_path/"result.txt"
    def receive(path,sink):
        sink(b"abc")
        target.write_bytes(b"other")
    store=Mock()
    store.get.side_effect=receive
    with pytest.raises(FileExistsError):
        download(store,"/data",target,3,30,"")
    assert list(tmp_path.iterdir())==[target] and target.read_bytes()==b"other"


def test_upload_reader_and_bad_listing_sizes():
    reader=UploadReader(io.BytesIO(b"abcd"),3)
    with pytest.raises(ValueError):
        reader.read(64)
    reader=UploadReader(io.BytesIO(b"ab"),3)
    assert reader.read(64)==b"ab"
    with pytest.raises(ValueError):
        reader.read(64)
    for length in ["-1","bad",2**63]:
        assert entry("test","file",length)["size"] is None
