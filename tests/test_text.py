import pytest

from hilink_inbox.text import can_reply, normalize, problem, size, split_number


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
    assert problem("a" * 612) is None and "at most 612" in problem("a" * 613)
    assert "at most 268" in problem("я" * 269)
    assert problem("  ") == "The message is empty."
