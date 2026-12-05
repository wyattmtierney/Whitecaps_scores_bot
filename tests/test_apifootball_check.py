"""Startup API-Football diagnostic: plan, quota, team ID and fixture access."""
import asyncio

from whitecaps_bot.apifootball import ApiFootballClient

STATUS_OK = {"errors": [], "response": {
    "subscription": {"plan": "Free", "active": True, "end": "2027-12-04T00:00:00+00:00"},
    "requests": {"current": 3, "limit_day": 100},
}}


def _fixture(date, home, away, league, season):
    return {"fixture": {"date": date}, "league": {"name": league, "season": season},
            "teams": {"home": {"name": home}, "away": {"name": away}}}


def _client(routes):
    client = ApiFootballClient("test-key")
    calls = []

    async def fake_get(path, params):
        calls.append((path, dict(params)))
        handler = routes[path]
        return handler(params) if callable(handler) else handler

    client._get = fake_get
    return client, calls


def _run(client, team_id=1613):
    return asyncio.run(client.check(team_id))


def test_correct_team_id_and_fixtures():
    client, calls = _client({
        "/status": STATUS_OK,
        "/teams": {"errors": [], "response": [{"team": {"id": 1613, "name": "Vancouver Whitecaps"}}]},
        "/fixtures": {"errors": [], "response": [
            _fixture("2026-12-07T00:30:00+00:00", "Vancouver Whitecaps", "San Jose Earthquakes", "MLS", 2026),
        ]},
    })
    lines = _run(client)
    assert "plan Free (active=True, ends 2027-12-04T00:00:00+00:00); requests today 3/100" in lines
    assert "team id 1613 is 'Vancouver Whitecaps': OK" in lines
    assert "next fixtures returned: 1" in lines
    assert any("San Jose Earthquakes  [MLS 2026]" in line for line in lines)
    assert [c[0] for c in calls] == ["/status", "/teams", "/fixtures"]     # no search when the ID is right


def test_wrong_team_id_searches_and_uses_the_right_one():
    def teams(params):
        if "id" in params:
            return {"errors": [], "response": [{"team": {"id": 1613, "name": "Some Other Club"}}]}
        return {"errors": [], "response": [
            {"team": {"id": 1603, "name": "Vancouver Whitecaps", "country": "Canada"}},
            {"team": {"id": 9999, "name": "Vancouver FC", "country": "Canada"}},
        ]}

    client, calls = _client({"/status": STATUS_OK, "/teams": teams, "/fixtures": {"errors": [], "response": []}})
    lines = _run(client)
    assert any("NOT the Whitecaps" in line for line in lines)
    assert "set WHITECAPS_TEAM_ID=1603 on Railway" in lines
    assert calls[-1] == ("/fixtures", {"team": 1603, "next": 5})
    assert len(calls) == 4                                                  # status, id, search, fixtures


def test_plan_restriction_is_reported():
    client, _ = _client({
        "/status": STATUS_OK,
        "/teams": {"errors": [], "response": [{"team": {"id": 1613, "name": "Vancouver Whitecaps"}}]},
        "/fixtures": {"errors": {"plan": "Free plans do not have access to the Next parameter."}, "response": []},
    })
    lines = _run(client)
    assert "next fixtures error: plan: Free plans do not have access to the Next parameter." in lines
    assert "next fixtures returned: 0" in lines


def test_rejected_key_is_reported_not_raised():
    client, _ = _client({
        "/status": {"errors": {"token": "Error/Missing application key."}, "response": []},
        "/teams": {"errors": {"token": "Error/Missing application key."}, "response": []},
        "/fixtures": {"errors": {"token": "Error/Missing application key."}, "response": []},
    })
    lines = _run(client)
    assert lines[0] == "status error: token: Error/Missing application key."
    assert any("plan ?" in line for line in lines)


def test_network_failure_never_raises():
    client = ApiFootballClient("test-key")

    async def boom(path, params):
        raise RuntimeError("connection reset")

    client._get = boom
    assert _run(client) == ["check failed: RuntimeError: connection reset"]


def test_errors_helper_shapes():
    assert ApiFootballClient.errors({"errors": []}) == ""
    assert ApiFootballClient.errors({}) == ""
    assert ApiFootballClient.errors({"errors": {"rateLimit": "Too many requests"}}) == "rateLimit: Too many requests"
    assert ApiFootballClient.errors({"errors": ["bad"]}) == "bad"
