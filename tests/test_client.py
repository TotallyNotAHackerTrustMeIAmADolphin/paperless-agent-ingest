from pipeline import client


class _Resp:
    def raise_for_status(self):
        pass

    def json(self):
        return {"result": "OK"}


def test_reprocess_documents_posts_ids_to_reprocess_endpoint(monkeypatch):
    calls = []
    monkeypatch.setattr(client.session, "post", lambda url, **kw: calls.append((url, kw)) or _Resp())

    result = client.reprocess_documents([7, 9])

    assert result == "OK"
    url, kw = calls[0]
    assert url.endswith("/api/documents/reprocess/")
    assert kw["json"] == {"documents": [7, 9]}


class _JsonResp:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def test_get_permissions_asks_for_full_perms(monkeypatch):
    calls = []
    perms = {"view": {"users": [3], "groups": []}, "change": {"users": [], "groups": [2]}}
    monkeypatch.setattr(
        client.session, "get",
        lambda url, **kw: calls.append((url, kw)) or _JsonResp({"owner": 3, "permissions": perms}),
    )

    assert client.get_permissions(5) == {"owner": 3, "permissions": perms}
    url, kw = calls[0]
    assert url.endswith("/api/documents/5/")
    assert kw["params"]["full_perms"] == "true"


def test_set_permissions_replaces_without_merge(monkeypatch):
    calls = []
    monkeypatch.setattr(client.session, "post", lambda url, **kw: calls.append((url, kw)) or _JsonResp({}))
    perms = {"view": {"users": [3], "groups": []}, "change": {"users": [], "groups": []}}

    client.set_permissions([11], 3, perms)

    url, kw = calls[0]
    assert url.endswith("/api/documents/bulk_edit/")
    assert kw["json"] == {
        "documents": [11],
        "method": "set_permissions",
        "parameters": {"owner": 3, "set_permissions": perms, "merge": False},
    }
