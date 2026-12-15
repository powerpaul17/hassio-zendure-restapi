"""Generate the sample dashboard in dashboard/ from the integration's own builder (since v1.8.0).

The integration builds its battery dashboard itself from
custom_components/zendure_restapi/templates/dashboard_zendure_restapi.json. The
YAML file in dashboard/ is the same dashboard for a reference installation, for
those who paste a dashboard by hand:

    dashboard/zendure_restapi.yaml   a SolarFlow 3000 Mix AC+ with a Zendure P1
                                     meter that steers, an external meter and
                                     Price Control

The battery dashboard is built with build_config, the very function Home
Assistant calls. So the sample cannot drift from what the integration builds.
The comment block at the top of the file is kept, with the version taken from
manifest.json.

    python scripts/build_dashboard_yaml.py          # write the YAML file
    python scripts/build_dashboard_yaml.py --check  # exit 1 when it differs

tests/test_dashboard_yaml.py runs the check.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from custom_components.zendure_restapi import dashboard as D  # noqa: E402

DASHBOARD_DIR = ROOT / "dashboard"
YAML_FILE = DASHBOARD_DIR / "zendure_restapi.yaml"
MANIFEST = ROOT / "custom_components" / "zendure_restapi" / "manifest.json"
# The meter that steers on the reference installation.
REFERENCE_GRID = f"sensor.{D.TEMPLATE_P1}grid_power_total"
ENTITY_ID = re.compile(r'"((?:[a-z_]+)\.[a-z0-9_]+)"')
VERSION_LINE = re.compile(r"^(# [A-Z ]+ DASHBOARD - v)[0-9.]+$", re.MULTILINE)


class _Dumper(yaml.SafeDumper):
    """Block style throughout; multi-line text as a literal block."""


def _string(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    if "\n" in value:
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|")
    if value.startswith("~"):
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="'")
    return dumper.represent_scalar("tag:yaml.org,2002:str", value)


_Dumper.add_representer(str, _string)


def _name_after_entity(node: Any) -> Any:
    """Put a card's name right after its entity, as a person would write it."""
    if isinstance(node, list):
        return [_name_after_entity(item) for item in node]
    if not isinstance(node, dict):
        return node
    node = {key: _name_after_entity(value) for key, value in node.items()}
    if "entity" in node and "name" in node and node.get("type") in D.NAMED_CARDS:
        ordered: dict[str, Any] = {}
        for key, value in node.items():
            if key == "name":
                continue
            ordered[key] = value
            if key == "entity":
                ordered["name"] = node["name"]
        node = ordered
    return node


def _template() -> dict[str, Any]:
    return json.loads(D.TEMPLATE.read_text(encoding="utf-8"))


def _template_ids(template: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Every entity the template names, and the custom cards it uses.

    Every entity exists on the reference installation but for the external solar
    sensor: the reference battery reads its solar power from itself.
    """
    text = json.dumps(template)
    known = set(ENTITY_ID.findall(text)) - {f"sensor.{D.TEMPLATE_BATTERY}{D.SOLAR_PLACEHOLDER}"}
    return known, set(re.findall(r'"(custom:[a-z0-9-]+)"', text))


def build() -> dict[str, Any]:
    """The battery dashboard for the reference devices, every entity present."""
    template = _template()
    known, custom_cards = _template_ids(template)
    config = D.build_config(
        template,
        known=known,
        battery=D.TEMPLATE_BATTERY,
        controller=D.TEMPLATE_CONTROLLER,
        meter=D.TEMPLATE_P1,
        external=True,
        ceiling=D.TEMPLATE_CEILING,
        price=D.TEMPLATE_PRICE,
        custom_cards=custom_cards,
        card_naming=True,
        grid=REFERENCE_GRID,
    )
    return _name_after_entity(config)


# ── Files ───────────────────────────────────────────────────────────────────

SAMPLES = (
    (YAML_FILE, build),
)


def render(current: str, builder: Any = build) -> str:
    """The YAML file: the comment block of `current`, then the generated body."""
    header = current[: current.index("\ntitle:") + 1] if "\ntitle:" in current else current
    version = json.loads(MANIFEST.read_text(encoding="utf-8"))["version"]
    header = VERSION_LINE.sub(rf"\g<1>{version}", header)
    body = yaml.dump(
        builder(), Dumper=_Dumper, sort_keys=False, allow_unicode=True,
        default_flow_style=False, width=float("inf"),
    )
    return header + body


def main(argv: list[str]) -> int:
    failed = 0
    for path, builder in SAMPLES:
        current = path.read_text(encoding="utf-8")
        wanted = render(current, builder)
        if "--check" in argv:
            if current != wanted:
                print(f"{path.relative_to(ROOT)} differs from what the integration builds; run {Path(__file__).name}")
                failed = 1
            continue
        if current != wanted:
            path.write_text(wanted, encoding="utf-8")
            print(f"{path.relative_to(ROOT)} written")
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
