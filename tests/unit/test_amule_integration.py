"""aMule integration against a fake amuleapi on localhost (ADR-064)."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import requests

import javdb.storage.db as storage_db
from apps.cli.amule import status as status_cli
from apps.cli.amule import submit as submit_cli
from javdb.integrations.amule import service
from javdb.integrations.amule.client import AmuleApiClient, AmuleApiError, normalize_api_url
from javdb.storage.repos.operations_repo import OperationsRepo

HASH = "c3814d44d62b55603871a228913d6d55"
LINK = f"ed2k://|file|SNIS-170.mp4%20LTX|2560003602|{HASH.upper()}|/"
PASSWORD = "test-only"


class FakeAmule:
    """State and request log of the fake amuleapi."""

    def __init__(self):
        self.downloads: dict[str, dict] = {}
        self.shared: dict[str, dict] = {}
        self.categories = [{"index": 0, "name": "Default"}]
        self.sent: list[dict] = []
        self.reject = ""
        self.override = None
        self.calls: list[tuple[str, str]] = []
        self.url = ""

    def answer(self, method, path, headers, body):
        self.calls.append((method, path))
        if self.override:
            return self.override
        if path.startswith("/api/v1/auth/login"):
            if body != {"password": PASSWORD}:
                return 401, {"error": {"code": "invalid_credentials"}}
            return 200, {"token": "tok", "role": "admin"}
        if headers.get("Authorization") != "Bearer tok":
            return 401, {"error": {"code": "unauthorized"}}
        if path == "/api/v1/status":
            return 200, {"ed2k": {"state": "connected"}, "kad": {"state": "connected"},
                         "disk": {"incoming_free_bytes": 5 * 1024 ** 3}}
        if path.startswith("/api/v1/categories"):
            limit = int(path.partition("limit=")[2] or 100)  # aMule's default page
            return 200, {"categories": self.categories and self.categories[:limit]}
        if method == "POST" and path == "/api/v1/downloads":
            self.sent.append(body)
            link = body["links"][0]
            if self.reject:
                return (503 if self.reject == "ec_unavailable" else 207), {
                    "results": [{"id": link, "ok": False, "error": {"code": self.reject}}]}
            self.downloads[HASH] = entry("downloading")
            return 202, {"results": [{"id": link, "ok": True}]}
        if path.startswith("/api/v1/downloads?"):
            return 200, {"downloads": list(self.downloads.values())}
        collection, _, key = path.removeprefix("/api/v1/").partition("/")
        found = getattr(self, collection).get(key)
        return (200, found) if found else (404, {"error": {"code": "not_found"}})

    @property
    def posts(self):
        return [p for m, p in self.calls if m == "POST" and "login" not in p]


def entry(status, **extra):
    return {"hash": HASH, "name": "SNIS-170.mp4", "status": status,
            "progress": {"percent": 12.5}, "sources": {"total": 3}, **extra}


@pytest.fixture
def amule(monkeypatch):
    fake = FakeAmule()

    class Handler(BaseHTTPRequestHandler):
        def _handle(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            code, body = fake.answer(
                self.command, self.path, self.headers, json.loads(raw) if raw else None)
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            if code == 302:
                self.send_header("Location", f"{fake.url}/elsewhere")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_DELETE = do_PATCH = _handle

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_port}"
    settings = {"AMULE_API_URL": fake.url, "AMULE_API_PASSWORD": PASSWORD}
    monkeypatch.setattr(service, "cfg", lambda name, default: settings.get(name, default))
    monkeypatch.setattr(service, "use_db_storage", lambda: True)
    fake.settings = settings
    yield fake
    server.shutdown()
    server.server_close()


def rows():
    return sorted(OperationsRepo().load_pikpak_history(), key=lambda r: r["Id"])


def add_row(status, days_ago=0, ed2k_hash=HASH):
    when = datetime.now() - timedelta(days=days_ago)
    OperationsRepo().append_pikpak_history({
        "torrent_hash": ed2k_hash, "torrent_name": "SNIS-170", "magnet_uri": LINK,
        "added_to_qb_date": when.strftime("%Y-%m-%d %H:%M:%S"), "transfer_status": status,
    })


# --- URL and link rules ------------------------------------------------------

@pytest.mark.parametrize("url", ["https://nas.test", "https://nas.test/", "https://nas.test/api/v1"])
def test_url_gets_api_prefix(url):
    assert normalize_api_url(url) == "https://nas.test/api/v1"


@pytest.mark.parametrize("url", ["", "nas.test", "http://nas.test", "http://127.0.0.1.nas.test", "https://"])
def test_url_must_be_https(url):
    with pytest.raises(ValueError):
        normalize_api_url(url)


@pytest.mark.parametrize("link", [
    "", None, "magnet:?xt=urn:btih:" + "a" * 40, "ed2k://|server|1.2.3.4|4661|/",
    f"ed2k://|file|a.mp4|0|{HASH}|/", "ed2k://|file|a.mp4|10|abc|/", f"{LINK}\n{LINK}",
])
def test_other_links_are_rejected_without_a_request(amule, link):
    assert service.submit_ed2k(link, "SNIS-170").status == "rejected"
    assert amule.calls == [] and rows() == []


# --- submit ------------------------------------------------------------------

def test_submit_sends_link_once_and_records_it(amule):
    first = service.submit_ed2k(LINK, "SNIS-170")
    second = service.submit_ed2k(LINK, "SNIS-170")

    assert (first.status, first.ed2k_hash) == ("submitted", HASH)
    assert second.status == "duplicate"
    assert amule.posts == ["/api/v1/downloads"]
    [row] = rows()
    assert (row["TransferStatus"], row["TorrentHash"], row["TorrentName"], row["MagnetUri"]) == (
        "amule_submitted", HASH, "SNIS-170", LINK)
    assert not row["DateTimeUploadedToPikpak"]  # keeps the PikPak trend chart unchanged


@pytest.mark.parametrize("name,index", [("JavDB LTX", 3), ("Movies", 0)])
def test_link_goes_to_our_category_or_the_default(amule, name, index):
    amule.categories.append({"index": 3, "name": name})
    assert service.submit_ed2k(LINK, "SNIS-170").status == "submitted"
    assert amule.sent == [{"links": [LINK], "category_index": index}]


def test_category_after_the_first_hundred_is_found(amule):
    amule.categories += [{"index": i, "name": f"c{i}"} for i in range(1, 120)]
    amule.categories.append({"index": 120, "name": "JavDB LTX"})
    assert service.submit_ed2k(LINK, "SNIS-170").status == "submitted"
    assert amule.sent == [{"links": [LINK], "category_index": 120}]


@pytest.mark.parametrize("categories", [None, [None], [{"name": "JavDB LTX"}]])
def test_link_waits_when_the_categories_cannot_be_read(amule, categories):
    amule.categories = categories
    assert service.submit_ed2k(LINK, "SNIS-170").status == "failed"
    assert amule.sent == [] and rows() == []


@pytest.mark.parametrize("status", ["submitted", "success"])
def test_link_held_by_pikpak_is_not_sent(amule, status):
    add_row(status, ed2k_hash=HASH.upper())
    assert service.submit_ed2k(LINK, "SNIS-170").status == "duplicate"
    assert amule.calls == []


def test_pikpak_failure_does_not_block_amule(amule):
    add_row("failed")
    assert service.submit_ed2k(LINK, "SNIS-170").status == "submitted"


@pytest.mark.parametrize("collection,item,recorded", [
    ("downloads", entry("downloading"), "amule_submitted"),
    ("downloads", entry("completed"), "amule_success"),
    ("shared", {"hash": HASH, "name": "x", "incomplete": False}, "amule_success"),
])
def test_file_already_in_amule_is_adopted(amule, collection, item, recorded):
    getattr(amule, collection)[HASH] = item
    assert service.submit_ed2k(LINK, "SNIS-170").status == "duplicate"
    assert amule.posts == []
    assert [r["TransferStatus"] for r in rows()] == [recorded]


def test_refused_link_is_recorded_and_can_be_retried(amule):
    amule.reject = "amuled_rejected"
    assert service.submit_ed2k(LINK, "SNIS-170").status == "rejected"
    amule.reject = ""
    assert service.submit_ed2k(LINK, "SNIS-170").status == "submitted"
    assert [r["TransferStatus"] for r in rows()] == ["amule_failed", "amule_submitted"]


def test_refusal_of_an_already_shared_file_is_a_duplicate(amule, monkeypatch):
    # The file reaches the shared list between the first look and the submission.
    real = AmuleApiClient.add_link

    def add_link(self, *args):
        amule.shared[HASH] = {"hash": HASH, "name": "x", "incomplete": False}
        real(self, *args)
    monkeypatch.setattr(AmuleApiClient, "add_link", add_link)
    amule.reject = "amuled_rejected"
    assert service.submit_ed2k(LINK, "SNIS-170").status == "duplicate"
    assert [r["TransferStatus"] for r in rows()] == ["amule_success"]


def test_unreachable_daemon_records_nothing(amule):
    amule.reject = "ec_unavailable"
    assert service.submit_ed2k(LINK, "SNIS-170").status == "failed"
    assert rows() == []


def test_nothing_is_sent_when_history_cannot_be_read(amule, monkeypatch):
    def boom():
        raise RuntimeError("D1 down")
    monkeypatch.setattr(service, "_repo", boom)
    assert service.submit_ed2k(LINK, "SNIS-170").status == "failed"
    assert amule.calls == []


def test_unsaved_row_is_reported_and_repaired_by_the_next_call(amule, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("D1 write failed")
    with monkeypatch.context() as m:
        m.setattr(OperationsRepo, "append_pikpak_history", boom)
        result = service.submit_ed2k(LINK, "SNIS-170")
    assert result.status == "submitted" and "not saved" in result.detail
    assert not result.recorded and not result.ok  # the CLI exits 1
    assert service.submit_ed2k(LINK, "SNIS-170").status == "duplicate"
    assert amule.posts == ["/api/v1/downloads"]
    assert [r["TransferStatus"] for r in rows()] == ["amule_submitted"]


@pytest.mark.parametrize("missing", ["AMULE_API_URL", "AMULE_API_PASSWORD"])
def test_unconfigured_does_nothing(amule, missing):
    del amule.settings[missing]
    assert service.submit_ed2k(LINK, "SNIS-170").status == "failed"
    assert amule.calls == []


def test_submit_leaves_other_tables_alone(amule):
    service.submit_ed2k(LINK, "SNIS-170")
    service.read_status(save=True)
    with storage_db.get_db(storage_db.OPERATIONS_DB_PATH) as conn:
        assert conn.execute("SELECT COUNT(*) FROM DedupRecords").fetchone()[0] == 0
    assert {m for m, _ in amule.calls} == {"GET", "POST"}  # nothing can delete


# --- client failures ---------------------------------------------------------

def test_wrong_password_is_tried_once(amule):
    amule.settings["AMULE_API_PASSWORD"] = "wrong"
    result = service.submit_ed2k(LINK, "SNIS-170")
    assert result.status == "failed" and "401" in result.detail
    assert len(amule.calls) == 1  # amuleapi locks the address after 5


@pytest.mark.parametrize("reply", [(525, b""), (302, {}), (200, b"<html>"), (200, [])])
def test_bad_replies_are_failures_and_redirects_are_not_followed(amule, reply):
    amule.override = reply
    assert service.submit_ed2k(LINK, "SNIS-170").status == "failed"
    assert len(amule.calls) == 1


def test_malformed_results_and_rows_are_api_errors(monkeypatch):
    client = AmuleApiClient("https://nas.test", PASSWORD)
    client._logged_in = True
    for body in ({"results": [None]}, {"results": ["x"]}):
        monkeypatch.setattr(client, "_send", lambda *a, body=body, **k: (200, body))
        with pytest.raises(AmuleApiError):
            client.add_link(LINK)
    for body in ({"downloads": [None]}, {"downloads": [{}]}, {"downloads": [{"hash": 1}]}):
        monkeypatch.setattr(client, "_send", lambda *a, body=body, **k: (200, body))
        with pytest.raises(AmuleApiError):
            client.downloads()


def test_malformed_numbers_do_not_break_the_status(amule):
    amule.downloads[HASH] = {**entry("downloading"), "sources": {"total": []}, "progress": "x"}
    _, [item] = service.read_status()
    assert (item.percent, item.sources) == (0.0, 0)


def test_network_error_hides_the_host(monkeypatch):
    client = AmuleApiClient("https://secret-nas.invalid", PASSWORD)

    def refused(*args, **kwargs):
        raise requests.ConnectionError("HTTPSConnectionPool(host='secret-nas.invalid', port=443)")
    monkeypatch.setattr(client._session, "request", refused)
    with pytest.raises(AmuleApiError) as err:
        client.status()
    assert "secret-nas" not in str(err.value)
    assert err.value.__suppress_context__


# --- status ------------------------------------------------------------------

def test_status_is_read_only_until_save(amule):
    add_row("amule_submitted")
    amule.shared[HASH] = {"hash": HASH, "name": "SNIS-170.mp4", "incomplete": False}

    _, [item] = service.read_status()
    assert (item.state, item.percent, item.tracked) == ("completed", 100.0, True)
    assert len(rows()) == 1

    service.read_status(save=True)
    service.read_status(save=True)
    assert [r["TransferStatus"] for r in rows()] == ["amule_submitted", "amule_success"]


@pytest.mark.parametrize("still_shared", [True, False])
def test_recorded_success_stays_listed(amule, still_shared):
    add_row("amule_submitted")
    add_row("amule_success")
    if still_shared:
        amule.shared[HASH] = {"hash": HASH, "name": "SNIS-170.mp4", "incomplete": False}
    _, [item] = service.read_status(save=True)
    assert (item.state, item.percent, item.tracked) == ("completed", 100.0, True)
    assert len(rows()) == 2


def test_vanished_file_is_missing_and_not_sent_again(amule):
    add_row("amule_submitted", days_ago=30)
    _, [item] = service.read_status(save=True)
    assert (item.state, item.stalled) == ("missing", False)
    assert service.submit_ed2k(LINK, "SNIS-170").status == "duplicate"
    assert len(rows()) == 1


@pytest.mark.parametrize("submitted_days,received_days,stalled", [
    (30, 20, True), (30, 1, False), (2, 20, False), (30, None, False),
])
def test_stalled_needs_14_days_without_data(amule, submitted_days, received_days, stalled):
    add_row("amule_submitted", days_ago=submitted_days)
    received = None if received_days is None else int(time.time()) - received_days * 86400
    amule.downloads[HASH] = entry("downloading", last_received_at=received)
    _, [item] = service.read_status()
    assert item.stalled is stalled


def test_pikpak_row_stays_newest_after_takeover(amule):
    add_row("amule_submitted")
    add_row("submitted", ed2k_hash=HASH.upper())
    amule.downloads[HASH] = entry("completed")
    _, [item] = service.read_status(save=True)
    assert item.tracked and item.state == "completed"
    assert rows()[-1]["TransferStatus"] == "submitted"


def test_password_is_masked_by_the_config_surfaces():
    from apps.api.services.context import SENSITIVE_CONFIG_KEYS
    from javdb.infra.config_generator import mask_sensitive_values
    assert "AMULE_API_PASSWORD" in SENSITIVE_CONFIG_KEYS
    assert "hunter2" not in mask_sensitive_values("AMULE_API_PASSWORD = 'hunter2'")


def test_file_taken_over_by_pikpak_is_listed_only_while_amule_has_it(amule):
    add_row("amule_submitted")
    add_row("submitted")
    amule.shared[HASH] = {"hash": HASH, "name": "SNIS-170.mp4", "incomplete": False}
    _, [item] = service.read_status(save=True)
    assert item.state == "completed" and len(rows()) == 2
    amule.shared.clear()
    assert service.read_status()[1] == []


def test_refused_link_is_never_listed_as_missing(amule):
    add_row("amule_failed")
    add_row("submitted")
    assert service.read_status()[1] == []


# --- CLI ---------------------------------------------------------------------

def test_cli_round_trip(amule, capsys):
    argv = ["--video-code", "SNIS-170", "--link", LINK]
    assert submit_cli.main(argv) == 0
    assert "SNIS-170: submitted" in capsys.readouterr().out
    assert status_cli.main([]) == 0
    out = capsys.readouterr().out
    assert "ed2k: connected" in out and "free: 5.0 GiB" in out and HASH in out
    assert "not from this project: 0" in out


def test_cli_hides_other_downloads_unless_asked(amule, capsys):
    amule.downloads[HASH] = {**entry("downloading"), "name": "private.iso"}
    assert status_cli.main([]) == 0
    out = capsys.readouterr().out
    assert "private.iso" not in out and HASH not in out and "not from this project: 1" in out
    assert status_cli.main(["--all"]) == 0
    assert "private.iso" in capsys.readouterr().out


def test_cli_save_without_database_fails(amule, monkeypatch, capsys):
    monkeypatch.setattr(service, "use_db_storage", lambda: False)
    assert status_cli.main(["--save"]) == 1
    assert "database storage is off" in capsys.readouterr().out
    assert status_cli.main([]) == 0


def test_cli_exit_codes_on_failure(amule, capsys):
    amule.override = (525, b"")
    assert status_cli.main([]) == 1
    assert submit_cli.main(["--video-code", "X", "--link", LINK]) == 1
    del amule.settings["AMULE_API_URL"]
    assert status_cli.main([]) == 1
