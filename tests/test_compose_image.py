"""0.2.2 : la mise à jour ne change que l'image du service visé."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

_PATH = Path(__file__).parent.parent / "scripts" / "stack" / "compose_image.py"
_spec = importlib.util.spec_from_file_location("compose_image", _PATH)
assert _spec and _spec.loader
compose = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(compose)

NEW = "ghcr.io/cerede2000/ddl-bridge-fr:sha-abcdef0"
STACK = """# Ma pile, à ne pas toucher ailleurs
services:
  ddl-bridge:
    image: ghcr.io/cerede2000/ddl-bridge-fr:sha-1111111   # version en service
    environment:
      ADMIN_API_KEY: "clé: # avec, des [signes]"
      IMAGE: ghcr.io/cerede2000/ddl-bridge-fr:sha-1111111
    volumes: [./config:/config:ro]
  ddl-bridge-essai:
    image: ghcr.io/cerede2000/ddl-bridge-fr:sha-1111111
  autre:
    image: nginx:1.27
"""


def test_only_the_value_of_the_targeted_service_changes():
    result = compose.set_image(STACK, "ddl-bridge", NEW)
    expected = STACK.replace(
        "image: ghcr.io/cerede2000/ddl-bridge-fr:sha-1111111   # version",
        f"image: {NEW}   # version",
    )
    assert result == expected
    second = compose.set_image(STACK, "ddl-bridge-essai", NEW)
    services = yaml.safe_load(second)["services"]
    assert services["ddl-bridge-essai"]["image"] == NEW
    assert services["ddl-bridge"]["image"].endswith("sha-1111111")


@pytest.mark.parametrize(
    "value",
    [
        '"ghcr.io/cerede2000/ddl-bridge-fr:test"',
        "'ghcr.io/cerede2000/ddl-bridge-fr:test'",
        "${DDL_BRIDGE_IMAGE:-ghcr.io/cerede2000/ddl-bridge-fr:test}",
        "registry.local:5000/ddl-bridge-fr@sha256:" + "0" * 64,
    ],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_ways_of_writing_the_image(value, newline):
    text = newline.join(["\ufeffservices:", "  ddl-bridge:", f"    image: {value}", ""])
    result = compose.set_image(text, "ddl-bridge", NEW)
    quote = value[0] if value[0] in "\"'" else ""
    assert result == text.replace(value, f"{quote}{NEW}{quote}")


@pytest.mark.parametrize(
    "text",
    [
        "services:\n  autre:\n    image: nginx\n",
        "services:\n  ddl-bridge:\n    environment: {A: b}\n",
        "x-base: &base {image: a}\nservices:\n  ddl-bridge:\n    <<: *base\n",
        "volumes: {}\n",
        "",
    ],
)
def test_a_file_without_an_image_for_the_service(text):
    assert compose.set_image(text, "ddl-bridge", NEW) is None


@pytest.mark.parametrize(
    "text",
    [
        "services:\n  a:\n    image: &img x\n  ddl-bridge:\n    image: *img\n",
        "services:\n  ddl-bridge:\n    image: &img x\n  b:\n    image: *img\n",
        "services:\n  ddl-bridge:\n    image: >-\n      x\n",
    ],
)
def test_shared_or_block_values_are_refused(text):
    with pytest.raises(compose.Refused):
        compose.set_image(text, "ddl-bridge", NEW)


@pytest.mark.parametrize("image", ["", "a b", "a\nb: c", 'a"', "a #"])
def test_a_reference_that_would_break_the_file_is_refused(image):
    with pytest.raises(compose.Refused):
        compose.set_image(STACK, "ddl-bridge", image)


def config(**changes) -> dict:
    services = {"ddl-bridge": {"image": "ancienne", "environment": {"A": "1"}}, "b": {"image": "x"}}
    for name, values in changes.items():
        services[name.replace("_", "-")].update(values)
    return {"name": "pile", "services": services}


def test_the_rendered_configuration_may_only_differ_by_that_image():
    compose.check(config(), config(ddl_bridge={"image": NEW}), "ddl-bridge", NEW)
    for after in (
        config(),
        config(ddl_bridge={"image": NEW, "environment": {"A": "2"}}),
        config(ddl_bridge={"image": NEW}, b={"image": NEW}),
        {**config(ddl_bridge={"image": NEW}), "name": "autre"},
    ):
        with pytest.raises(compose.Refused):
            compose.check(config(), after, "ddl-bridge", NEW)


def test_the_scripts_refuse_to_run_without_the_rewriting_tool(tmp_path):
    """Sans lui, Python recevait un programme vide, et le fichier un contenu vide."""
    shutil.copy(_PATH.parent / "common.sh", tmp_path)
    run = subprocess.run(
        ["bash", "-c", f". '{tmp_path}/common.sh'"], capture_output=True, text=True
    )
    assert run.returncode == 1 and "compose_image.py" in run.stderr
