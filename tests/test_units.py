"""Unit conversion: misspellings, unknown units, missing values."""

import pytest

from dozimetrix.dicom.units import convert, known, normalise_unit


@pytest.mark.parametrize(("unit", "norm"), [
    ("mGy*cm", "mgy.cm"), ("µGy.m2", "ugy.m2"), ("Gym2", "gy.m2"), ("[mGy.cm]", "mgy.cm"),
    ("Gycm2", "gy.cm2"), (" dGy cm^2 ", "dgy.cm2"), (None, ""),
])
def test_normalise(unit, norm):
    assert normalise_unit(unit) == norm


def test_convert():
    assert convert(5.0, "Gym2", "Gy.cm2") == pytest.approx(5e4)
    assert convert(2.0, "mGy.mm", "mGy.cm") == pytest.approx(0.2)
    assert convert(None, "mGy", "mGy") is None
    assert convert(1.0, "furlong", "mm") is None
    assert convert(1.0, None, "mm") is None
    assert convert(0.0, "Gy", "mGy") == 0.0


def test_known():
    assert known("uGy.m2", "Gy.cm2") and not known("mGy", "Gy.cm2") and not known(None, "kg")
