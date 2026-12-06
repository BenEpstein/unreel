import pytest

from unreel.store import fold


@pytest.mark.parametrize(
    "text, folded",
    [
        ("Hello, World!", "hello world"),
        ("STRASSE Straße", "strasse strasse"),
        ("Café naïve", "cafe naive"),
        ("שָׁלוֹם עוֹלָם", "שלום עולם"),
        ("של‏ום ‎abc‏", "שלום abc"),
        ("צה״ל, בית־ספר.", "צה ל בית ספר"),
        ("don't stop", "don t stop"),
        ("3.14 is 100%", "3 14 is 100"),
        ("?! ... ‏", ""),
    ],
)
def test_fold_drops_case_marks_and_punctuation_and_keeps_the_words(text, folded):
    assert fold(text) == folded
