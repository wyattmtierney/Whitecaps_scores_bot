"""ESPN rejecting a single day's scoreboard must not throw away the rest."""
import asyncio
from datetime import datetime, timedelta, timezone

import aiohttp
import pytest

from whitecaps_bot import espn as espn_module
from whitecaps_bot.espn import EspnClient


def _event(event_id, kickoff):
    return {
        "id": event_id,
        "date": kickoff.strftime("%Y-%m-%dT%H:%MZ"),
        "competitions": [{
            "status": {"type": {"state": "pre", "name": "STATUS_SCHEDULED", "description": "Scheduled"}},
            "competitors": [
                {"homeAway": "home", "score": "0", "team": {"id": "9727", "displayName": "Vancouver Whitecaps"}},
                {"homeAway": "away", "score": "0", "team": {"id": "9726", "displayName": "Seattle Sounders FC"}},
            ],
        }],
    }


def _forbidden():
    info = aiohttp.RequestInfo(url="https://example.test", method="GET", headers={}, real_url="https://example.test")
    return aiohttp.ClientResponseError(info, (), status=403, message="Forbidden")


def _client(fail_days, range_ok=False):
    client = EspnClient()
    kickoff = datetime.now(timezone.utc) + timedelta(days=2)
    target = kickoff.strftime("%Y%m%d")
    calls = []

    async def fake_get(url, params, timeout=None):
        calls.append(params["dates"])
        if "-" in params["dates"]:                       # the one-request date range
            if not range_ok:
                raise _forbidden()
            start, end = params["dates"].split("-")
            return {"events": [_event("401937447", kickoff)] if start <= target <= end else []}
        if params["dates"] in fail_days or "all" in fail_days:
            raise _forbidden()
        return {"events": [_event("401937447", kickoff)] if params["dates"] == target else []}

    client._get = fake_get
    return client, calls


def test_one_rejected_day_is_skipped(caplog):
    yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).strftime("%Y%m%d")
    client, calls = _client({yesterday})
    with caplog.at_level("WARNING"):
        match, event_id = asyncio.run(client.get_current_or_next_whitecaps_fixture())
    assert event_id == "401937447" and match is not None
    assert len(calls) == 5, "the other four days are still checked"
    assert any("HTTP 403" in r.getMessage() and "skipping" in r.getMessage() for r in caplog.records)


def test_every_day_rejected_still_raises_so_fallback_runs():
    client, _ = _client({"all"})
    with pytest.raises(aiohttp.ClientResponseError):
        asyncio.run(client.get_current_or_next_whitecaps_fixture())


def test_requests_identify_as_a_normal_client():
    async def scenario():
        client = EspnClient()
        captured = {}

        class FakeResponse:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def raise_for_status(self):
                pass

            async def json(self):
                return {}

        original = aiohttp.ClientSession.get

        def fake_get(session, url, **kwargs):
            captured.update(session.headers)
            return FakeResponse()

        aiohttp.ClientSession.get = fake_get
        try:
            await client._get("https://example.test", {})
        finally:
            aiohttp.ClientSession.get = original
            await client._session.close()
        return captured

    headers = asyncio.run(scenario())
    assert headers["User-Agent"] == espn_module.REQUEST_HEADERS["User-Agent"]
    assert "aiohttp" not in headers["User-Agent"].lower()
    assert headers["Accept"] == "application/json"


def test_checks_each_day_without_a_range_request():
    # ESPN answers a dates=START-END range with HTTP 400, so the bot never sends one.
    client, calls = _client(set())
    match, event_id = asyncio.run(client.get_current_or_next_whitecaps_fixture())
    assert event_id == "401937447"
    assert len(calls) == 5 and not any("-" in c for c in calls)


class _Resp:
    def __init__(self, status, body=None):
        self.status, self._body = status, body or {}
        self.reason = "Forbidden" if status == 403 else "OK"
        self.request_info = aiohttp.RequestInfo(
            url="https://x.test", method="GET", headers={}, real_url="https://x.test")
        self.history, self.headers = (), {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientResponseError(self.request_info, (), status=self.status)

    async def json(self):
        return self._body


class _Session:
    closed = False

    def __init__(self, refuse_hosts):
        self.refuse, self.hosts = refuse_hosts, []

    def get(self, url, **kwargs):
        host = url.split("/")[2]
        self.hosts.append(host)
        return _Resp(403 if host in self.refuse else 200, {"ok": host})


def test_refused_host_falls_back_to_the_other_and_sticks():
    client = EspnClient()
    client._session = _Session({"site.api.espn.com"})
    url = espn_module.ESPN_SCOREBOARD_URL
    assert asyncio.run(client._get(url, {})) == {"ok": "site.web.api.espn.com"}
    assert client._session.hosts == ["site.api.espn.com", "site.web.api.espn.com"]
    # Next call goes straight to the host that worked.
    client._session.hosts.clear()
    asyncio.run(client._get(espn_module.ESPN_SUMMARY_URL, {"event": "1"}))
    assert client._session.hosts == ["site.web.api.espn.com"]


def test_both_hosts_refusing_raises_403():
    client = EspnClient()
    client._session = _Session(set(espn_module.ESPN_HOSTS))
    with pytest.raises(aiohttp.ClientResponseError) as err:
        asyncio.run(client._get(espn_module.ESPN_SCOREBOARD_URL, {}))
    assert err.value.status == 403


def test_other_hosts_keep_the_same_path():
    url = "https://site.api.espn.com/apis/site/v2/sports/soccer/all/summary"
    assert espn_module._on_host(url, "site.web.api.espn.com") == \
        "https://site.web.api.espn.com/apis/site/v2/sports/soccer/all/summary"
