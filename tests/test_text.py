import pytest

from hilink_inbox.text import can_reply, cost, fits, normalize, prepare, problem, size, split, split_number


@pytest.mark.parametrize(
    "given, wanted",
    [
        ("07700 900123", "+447700900123"),
        ("+44 7700 900123", "+447700900123"),
        ("00447700900123", "+447700900123"),
        ("60123", "60123"),
        ("GOV.UK", "GOV.UK"),
        ("O2 Team", "O2 Team"),
    ],
)
def test_normalize(given, wanted):
    assert normalize(given) == wanted


@pytest.mark.parametrize(
    "given, number, rest",
    [
        ("07700900123 2 pints", "+447700900123", "2 pints"),
        ("+447700900123 2 pints\nplease", "+447700900123", "2 pints\nplease"),
        ("+44 7700 900123 2 pints", "+447700900123", "2 pints"),
        ("07700 900 123 hi  there", "+447700900123", "hi  there"),
        ("+12025550123 5 pm", "+12025550123", "5 pm"),
        ("60123 1 STOP", "60123", "1 STOP"),
        ("07700 9001 hi", "", "07700 9001 hi"),
        ("+1 202 555 0123 hi", "", "+1 202 555 0123 hi"),
        ("nobody hi", "", "nobody hi"),
        ("", "", ""),
    ],
)
def test_split_number(given, number, rest):
    assert split_number(given) == (number, rest)


def test_can_reply():
    assert can_reply("+447700900123") and can_reply("60123")
    assert not can_reply("GOV.UK")


def test_size():
    assert size("abc€") == (5, 612)
    assert size("привет") == (6, 268)
    assert size("👍") == (2, 268)
    assert problem("  ") == "The message is empty."
    assert problem("a" * 6120) is None and "too long" in problem("a" * 6121)


def test_lookalikes():
    assert prepare("“It’s” – fine…\u00a0ok") == '"It\'s" - fine... ok'
    # No use if something else needs the special alphabet anyway.
    assert prepare("“да”") == "“да”"
    family = "👩\u200d👩\u200d👧"
    assert prepare(family) == family


def test_split():
    assert split("short") == ["short"]
    text = " ".join(f"слово{i}" for i in range(120))
    parts = split(text)
    assert " ".join(parts) == text and all(map(fits, parts)) and len(parts) == 4
    assert split("a" * 700) == ["a" * 612, "a" * 88]
    # Plain text before the first emoji still gets its larger size.
    parts = split("word " * 122 + "👍 " + "word " * 50)
    assert all(map(fits, parts)) and "".join(parts).replace(" ", "") == "word" * 122 + "👍" + "word" * 50


@pytest.mark.parametrize("sign", ["👩\u200d👩\u200d👧", "👍🏽", "🇬🇧", "e\u0301"])
def test_split_does_not_break_a_character(sign):
    for before in range(250, 270):
        parts = split("я" * before + sign * 3 + "я" * 200)
        assert "".join(parts) == "я" * before + sign * 3 + "я" * 200 and all(map(fits, parts))
        assert sum(p.count(sign) for p in parts) == 3


def test_cost():
    assert [cost("a" * n) for n in (1, 160, 161, 306, 307, 612, 613)] == [1, 1, 2, 2, 3, 4, 5]
    assert [cost("я" * n) for n in (70, 71, 134, 135, 268)] == [1, 2, 2, 3, 4]
