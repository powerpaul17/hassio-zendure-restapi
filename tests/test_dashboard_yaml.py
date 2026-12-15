"""The sample dashboard in dashboard/ is generated (since v1.8.0).

The YAML file for those who paste a dashboard by hand is built with the
integration's own build_config by scripts/build_dashboard_yaml.py. Since v1.8.2
the template lives in custom_components/zendure_restapi/templates/. A change to
the template or the dashboard code without running the script fails here.
"""

import importlib.util
import json
from pathlib import Path

from custom_components.zendure_restapi import dashboard as D

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "build_dashboard_yaml.py"


def load_script():
    spec = importlib.util.spec_from_file_location("build_dashboard_yaml", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_template_lives_in_templates():
    assert D.TEMPLATE == ROOT / "custom_components" / "zendure_restapi" / "templates" / "dashboard_zendure_restapi.json"
    assert D.TEMPLATE.is_file()
    assert not (ROOT / "custom_components" / "zendure_restapi" / "dashboard_zendure_restapi.json").exists()


def test_the_yaml_is_what_the_template_gives():
    script = load_script()
    current = script.YAML_FILE.read_text(encoding="utf-8")
    assert current == script.render(current), "run scripts/build_dashboard_yaml.py"


def test_the_yaml_carries_the_version_of_the_manifest():
    script = load_script()
    version = json.loads(script.MANIFEST.read_text(encoding="utf-8"))["version"]
    assert f"# ZENDURE RESTAPI DASHBOARD - v{version}\n" in script.YAML_FILE.read_text(encoding="utf-8")


def test_the_sample_carries_the_regulation_of_the_battery():
    """Both callers pass the controller prefix, or its cards silently go.

    `build_config` falls back to the battery's prefix when `controller` is not
    given (v1.10.0). The regulation's ids then look like the battery's, and
    `present()`, which keeps a card only when its entity is in the registry,
    drops every one of them: the sample lost the whole Operation mode and
    Controller settings sections, and so did every dashboard the integration
    made for itself, because `async_create_dashboard` was reached through
    `**dashboard_args(...)` and did not take the keyword at all.
    """
    script = load_script()
    text = script.YAML_FILE.read_text(encoding="utf-8")
    assert "zendure_regulation_" in text, "the regulation's entities are in the sample"
    for heading in ("Operation mode", "Controller settings"):
        assert f"heading: {heading}" in text, heading
    # The battery's prefix must not have swallowed the regulation's ids.
    assert f"number.{D.TEMPLATE_BATTERY}charge_buffer" not in text

