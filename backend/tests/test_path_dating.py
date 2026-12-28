"""Reading a date out of the folders, which is a job for a regular expression.

`2025/02. Февраль/IMG_0041.jpg` already says when its contents are from,
exactly, offline and for nothing. The reason this file exists is that the
obvious next step - "send it to a model" - is slower, dearer and occasionally
wrong about a question a parser answers every time; the model's place is the
folders this CANNOT read.
"""
from datetime import datetime, timezone

import pytest

from app.dating import date_from_path


def d(y, m=1, day=1):
    return datetime(y, m, day, tzinfo=timezone.utc)


@pytest.mark.parametrize("path,expected,precision", [
    # The operator's own archive, which is what this was written for.
    ("2025/02. Февраль/IMG_0041.jpg", d(2025, 2), "month"),
    ("2025/Февраль/a.jpg", d(2025, 2), "month"),
    ("2025/февраля/a.jpg", d(2025, 2), "month"),
    ("2019/12. December/x.png", d(2019, 12), "month"),
    ("archive/2021/03/f.jpg", d(2021, 3), "month"),
    ("2025/разное/f.jpg", d(2025), "year"),
    ("2025/f.jpg", d(2025), "year"),
    # A whole date in one component wins, wherever it is.
    ("2025-02-14_meme.jpg", d(2025, 2, 14), "day"),
    ("stuff/2019.07.30/x.jpg", d(2019, 7, 30), "day"),
])
def test_paths_that_say_a_date(path, expected, precision):
    assert date_from_path(path) == (expected, precision)


@pytest.mark.parametrize("path", [
    "random/misc/f.jpg",
    "f.jpg",
    "",
])
def test_paths_that_say_nothing(path):
    assert date_from_path(path) == (None, None)


def test_a_bare_year_in_a_FILENAME_is_not_a_date():
    """`IMG_2019.jpg` is a camera counter, and a rule that read it would
    confidently misfile a whole camera roll. Only a full date in a filename is
    taken, because that shape is not something a counter produces."""
    assert date_from_path("IMG_2019.jpg") == (None, None)
    assert date_from_path("photos/IMG_2019.jpg") == (None, None)


def test_a_month_above_the_year_is_not_the_month():
    """`02/2025/x.jpg` is not February 2025 - the hierarchy is the other way
    round, and reading a number ABOVE the year as a month would invent one."""
    when, precision = date_from_path("02/2025/x.jpg")
    assert (when, precision) == (d(2025), "year")


def test_an_impossible_date_in_a_filename_is_ignored():
    """A filename can contain anything; the calendar still applies."""
    assert date_from_path("2025-13-40_x.jpg")[1] != "day"


def test_the_year_range_is_bounded():
    """Four digits are not a year. `1234` in a filename is a number."""
    assert date_from_path("1234/x.jpg") == (None, None)
    assert date_from_path("3000/x.jpg") == (None, None)
