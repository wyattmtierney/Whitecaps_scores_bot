"""Official club colour table and its fallback to ESPN."""
from whitecaps_bot.club_colours import CLUBS, lookup, team_colours


def test_espn_display_names_resolve():
    cases = {
        "San Jose Earthquakes": ("000000", "0067B1"),
        "Seattle Sounders FC": ("005595", "5D9741"),
        "LAFC": ("000000", "C39E6D"),
        "Los Angeles FC": ("000000", "C39E6D"),
        "LA Galaxy": ("00245D", "0065A4"),
        "CF Montréal": ("000000", "9EA1A2"),
        "New York City FC": ("6CACE4", "041E42"),
        "New York Red Bulls": ("ED1E36", "23326A"),
        "Red Bull New York": ("ED1E36", "23326A"),
        "St. Louis CITY SC": ("DD004A", "001837"),
        "Sporting Kansas City": ("91B0D5", "002F65"),
        "D.C. United": ("EF3E42", "231F20"),
        "Minnesota United FC": ("E4E5E6", "8CD2F4"),
        "Inter Miami CF": ("F7B5CD", "231F20"),
        "Real Salt Lake": ("B30838", "013A81"),
        "Austin FC": ("00B140", "000000"),
        "San Diego FC": ("02152B", "697A7C"),
    }
    for name, colours in cases.items():
        assert lookup(name) == colours, name


def test_every_mls_club_is_covered():
    names = [
        "Atlanta United FC", "Austin FC", "Charlotte FC", "Chicago Fire FC", "FC Cincinnati",
        "Colorado Rapids", "Columbus Crew", "D.C. United", "FC Dallas", "Houston Dynamo FC",
        "Inter Miami CF", "LA Galaxy", "LAFC", "Minnesota United FC", "CF Montréal", "Nashville SC",
        "New England Revolution", "New York City FC", "New York Red Bulls", "Orlando City SC",
        "Philadelphia Union", "Portland Timbers", "Real Salt Lake", "San Diego FC",
        "San Jose Earthquakes", "Seattle Sounders FC", "Sporting Kansas City", "St. Louis CITY SC",
        "Toronto FC", "Vancouver Whitecaps",
    ]
    assert all(lookup(n) for n in names)
    # No two clubs resolve to the same entry by accident.
    assert len({lookup(n) for n in names}) == len(names)


def test_hex_values_are_valid():
    for _, primary, secondary in CLUBS:
        for value in (primary, secondary):
            int(value, 16)
            assert len(value) == 6


def test_non_mls_clubs_fall_back_to_espn():
    assert lookup("Pacific FC") is None
    assert lookup("Club América") is None
    assert team_colours("Pacific FC", "2d1a4f", "00b5e2") == ("2d1a4f", "00b5e2")
    assert team_colours("Seattle Sounders FC", "ffffff", "000000") == ("005595", "5D9741")
