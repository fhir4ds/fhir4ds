"""Second code review (v0.0.33), REV2C-018: a setting value in a unit the
assessment does not list is a typed error that names the setting, never a
``KeyError`` that aborts the whole assessment."""

import pytest

from fhir4ds.workload.assess import SettingUnitError, setting_to_bytes


@pytest.mark.parametrize("text, expected", [
    ("134217728B", 128 << 20), ("128MiB", 128 << 20), ("7.6 MiB", int(7.6 * (1 << 20))),
    ("8MB", 8 * 10**6), ("1GiB", 1 << 30),
])
def test_known_units(text, expected):
    assert setting_to_bytes(text, "allocator_flush_threshold") == expected


def test_an_unknown_unit_names_the_setting():
    with pytest.raises(SettingUnitError, match="allocator_flush_threshold") as caught:
        setting_to_bytes("2TiB", "allocator_flush_threshold")
    assert "2TiB" in str(caught.value)


def test_a_value_without_a_number_names_the_setting():
    with pytest.raises(SettingUnitError, match="threads"):
        setting_to_bytes("auto", "threads")
