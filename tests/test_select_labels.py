"""Friendly, translated labels for the mode selects (v1.11.0).

An Operation mode option used to read as its raw value, `smart_discharge_only`,
because `entity.select.operation_mode` in strings.json had a name and no
`state` map. The frontend translates an option label from
`component.<domain>.entity.select.<translation_key>.state.<option>` and falls
back to the raw value, so the labels are data, not code.

The *value* stays the technical name: `states('select.…_operation_mode')` is
`smart_charge_only` whatever the language, because automations, day plans, the
controller status and the documentation all name a mode that way. These tests
pin both halves: a label for every option, and the values unchanged.
"""

import json
from pathlib import Path

import pytest
from homeassistant.helpers.translation import recursive_flatten

from custom_components.zendure_restapi import price_entities as P
from custom_components.zendure_restapi import select as S
from custom_components.zendure_restapi.const import (
    OPT_PRICE_CHEAP_MODE,
    OPERATION_MODES,
    PRICE_MODE_OPTIONS,
)
from custom_components.zendure_restapi.entity import name_key

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "zendure_restapi"

# The four selects whose values are Operation mode names, with the options each
# offers. Price Control's Decision is not one of them: its options are
# `price_bands` and `day_plan`, translated all along.
MODE_SELECTS = (
    (S.OPERATION_MODE_DESCRIPTION, OPERATION_MODES),
    # A description's key is its entity key; the settings key names the options.
    *((description, PRICE_MODE_OPTIONS[settings]) for description, settings in P.PRICE_SELECTS
      if settings in PRICE_MODE_OPTIONS),
)
MODE_IDS = [description.key for description, _ in MODE_SELECTS]


def _translation_key(description) -> str:
    """The key the registry carries, as TranslatedName derives it."""
    return description.translation_key or name_key(description.key)


def _labels(path: Path) -> dict[str, str]:
    """Every text of the file, flattened exactly as Home Assistant flattens it."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        key.removeprefix("entity."): value
        for key, value in recursive_flatten("entity.", data["entity"]).items()
    }


def _files() -> list[Path]:
    return [COMPONENT / "strings.json", *sorted((COMPONENT / "translations").glob("*.json"))]


@pytest.mark.parametrize(("description", "options"), MODE_SELECTS, ids=MODE_IDS)
def test_every_option_has_a_label(description, options):
    labels = _labels(COMPONENT / "strings.json")
    key = _translation_key(description)
    for option in options:
        assert labels.get(f"select.{key}.state.{option}"), f"{key}: {option}"


@pytest.mark.parametrize(("description", "options"), MODE_SELECTS, ids=MODE_IDS)
def test_no_label_is_the_raw_value(description, options):
    """A copied line that leaves `smart_discharge_only` reads as nothing changed."""
    labels = _labels(COMPONENT / "strings.json")
    key = _translation_key(description)
    for option in options:
        label = labels[f"select.{key}.state.{option}"]
        assert label != option, f"{key}: {option} is its own label"
        assert label.strip() == label and label


def test_every_language_labels_every_option():
    """strings.json is what Home Assistant falls back to; the files are what loads."""
    files = _files()
    assert len(files) == 12
    for path in files:
        labels = _labels(path)
        for description, options in MODE_SELECTS:
            key = _translation_key(description)
            missing = [
                option for option in options
                if not labels.get(f"select.{key}.state.{option}")
            ]
            assert missing == [], f"{path.name} {key}: {missing}"


def test_a_mode_reads_the_same_wherever_it_is_offered():
    """Cheap price mode offers smart_charge_only as Operation mode names it."""
    labels = _labels(COMPONENT / "strings.json")
    for description, options in MODE_SELECTS[1:]:
        key = _translation_key(description)
        for option in options:
            assert labels[f"select.{key}.state.{option}"] == labels[
                f"select.operation_mode.state.{option}"
            ], f"{key}: {option}"


def test_the_values_are_unchanged():
    """What an automation writes and reads back; labels must not touch it."""
    assert OPERATION_MODES == (
        "standby",
        "manual",
        "smart_matching",
        "smart_discharge_only",
        "smart_charge_only",
        "quick_charge",
        "quick_discharge",
    )
    assert PRICE_MODE_OPTIONS[OPT_PRICE_CHEAP_MODE] == ("quick_charge", "smart_charge_only")
    for description, options in MODE_SELECTS:
        assert tuple(description.options) == options, description.key
