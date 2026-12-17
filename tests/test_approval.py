"""Direct MCP calls with no Skill, no desktop, and no external server."""
import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ftp_mcp import approval, config, server, service
from ftp_mcp.transport import entry


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    site = config.Site(host="example.invalid", user="test", port=21, protocol="ftps",
                       local=str(tmp_path), write=True, delete=True, download=True)
    store = Mock()
    rows = [entry("t.txt", "file", 5, "20261201"), entry("archive", "dir")]
    store.list.side_effect = lambda path: rows if path == "/" else []
    monkeypatch.setattr(service, "sites", lambda: {"cc": site, "other": site})
    monkeypatch.setattr(service, "connect", lambda current: nullcontext(store))
    monkeypatch.setattr(service, "invalidate", Mock())
    monkeypatch.setattr(approval, "_pending", approval.OrderedDict())
    monkeypatch.setattr(approval, "_local_confirm", Mock(side_effect=AssertionError("unexpected desktop prompt")))
    ctx = SimpleNamespace(
        session=SimpleNamespace(client_params=SimpleNamespace(
            capabilities=SimpleNamespace(elicitation=SimpleNamespace(form=True)))),
        elicit=AsyncMock(return_value=SimpleNamespace(action="accept", data=SimpleNamespace(confirm=True))))
    return site, store, rows, ctx


def delete(ctx, **opts):
    return asyncio.run(server.ftp_delete("cc", "/t.txt", "file", ctx, **opts))


def test_preview_is_mandatory_and_single_use(fixture):
    site, store, rows, ctx = fixture
    with pytest.raises(PermissionError):
        delete(ctx, dry_run=False)
    with pytest.raises(ValueError, match="预览"):
        service.run("cc", "delete", "/t.txt", "file", dry_run=False)
    store.list.assert_not_called()
    plan = delete(ctx)
    assert plan["dry_run"] and not plan["executed"] and plan["confirmation_required"]
    store.remove.assert_not_called()
    opts = {"dry_run": False, "preview_id": plan["preview_id"]}
    assert delete(ctx, **opts)["executed"]
    with pytest.raises(PermissionError):
        delete(ctx, **opts)
    ctx.elicit.assert_awaited_once()
    store.remove.assert_called_once_with("/t.txt", "file")


@pytest.mark.parametrize("change", ["site", "operation", "target", "expired"])
def test_preview_cannot_be_reused_out_of_scope(fixture, change, monkeypatch):
    site, store, rows, ctx = fixture
    plan = asyncio.run(server.ftp_rename("cc", "/t.txt", "/new", ctx))
    opts = {"dry_run": False, "preview_id": plan["preview_id"]}
    if change == "expired":
        expiry = approval._pending[plan["preview_id"]].deadline
        monkeypatch.setattr(approval, "time", SimpleNamespace(monotonic=lambda: expiry))
    with pytest.raises(PermissionError):
        if change == "operation":
            delete(ctx, **opts)
        else:
            asyncio.run(server.ftp_rename("other" if change == "site" else "cc", "/t.txt",
                                         "/diff" if change == "target" else "/new", ctx, **opts))
    ctx.elicit.assert_not_awaited()
    store.remove.assert_not_called()
    store.rename.assert_not_called()


@pytest.mark.parametrize("choice", ["decline", "false", "cancel", "error"])
def test_decline_or_transport_failure_never_falls_back(fixture, choice):
    site, store, rows, ctx = fixture
    opts = {"dry_run": False, "preview_id": delete(ctx)["preview_id"]}
    if choice == "error":
        ctx.elicit.side_effect = RuntimeError("client gone")
    elif choice == "false":
        ctx.elicit.return_value.data.confirm = False
    else:
        ctx.elicit.return_value = SimpleNamespace(action=choice)
    with pytest.raises(PermissionError):
        delete(ctx, **opts)
    with pytest.raises(PermissionError):
        delete(ctx, **opts)
    ctx.elicit.assert_awaited_once()
    approval._local_confirm.assert_not_called()
    store.remove.assert_not_called()


@pytest.mark.parametrize("what", ["source", "settings", "permission"])
def test_recheck_after_confirmation(fixture, what):
    site, store, rows, ctx = fixture
    opts = {"dry_run": False, "preview_id": delete(ctx)["preview_id"]}
    def change(**kwargs):
        if what == "source":
            rows[0]["modified"] = "20261202"
        elif what == "settings":
            site.user = "second"
        else:
            site.delete = False
        return SimpleNamespace(action="accept", data=SimpleNamespace(confirm=True))
    ctx.elicit.side_effect = change
    with pytest.raises(ValueError, match="预览|权限"):
        delete(ctx, **opts)
    store.remove.assert_not_called()


def test_batch_same_count_and_size_but_different_name(fixture, tmp_path):
    site, store, rows, ctx = fixture
    root = tmp_path / "batch"
    root.mkdir()
    (root / "a").write_bytes(b"123")
    plan = asyncio.run(server.ftp_upload_directory("cc", "batch", "/new", ctx))
    (root / "a").rename(root / "b")
    with pytest.raises(ValueError, match="预览"):
        asyncio.run(server.ftp_upload_directory("cc", "batch", "/new", ctx, False, plan["preview_id"]))
    store.mkdir.assert_not_called()
    store.put.assert_not_called()


def test_local_confirmation_on_client_without_form(fixture):
    site, store, rows, ctx = fixture
    ctx.session.client_params = None
    approval._local_confirm.side_effect = [False, True]
    with pytest.raises(PermissionError):
        delete(ctx, dry_run=False, preview_id=delete(ctx)["preview_id"])
    store.remove.assert_not_called()
    delete(ctx, dry_run=False, preview_id=delete(ctx)["preview_id"])
    store.remove.assert_called_once()
    ctx.elicit.assert_not_awaited()
