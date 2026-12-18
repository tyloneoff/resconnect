from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

import pytest


IMAGE_ID = "sha256:" + "a" * 64


@pytest.fixture
def ops_module():
    return importlib.import_module("scripts.bedolaga_prod_canary_ops")


def completed(payload, *, returncode=0):
    return SimpleNamespace(
        returncode=returncode,
        stdout=json.dumps(payload),
        stderr="protected stderr must not be printed",
    )


def test_verify_image_binds_tag_id_revision_and_version(ops_module, monkeypatch) -> None:
    record = {
        "Id": IMAGE_ID,
        "Config": {
            "Labels": {
                "org.opencontainers.image.revision": ops_module.PINNED_COMMIT,
                "org.opencontainers.image.version": ops_module.PINNED_IMAGE_VERSION,
            }
        },
    }
    monkeypatch.setattr(
        ops_module.subprocess,
        "run",
        lambda *_args, **_kwargs: completed([record]),
    )

    ops_module.verify_image("res-connect-bedolaga:v3.65.1", IMAGE_ID)


def test_verify_image_rejects_retagged_image(ops_module, monkeypatch) -> None:
    record = {
        "Id": "sha256:" + "b" * 64,
        "Config": {
            "Labels": {
                "org.opencontainers.image.revision": ops_module.PINNED_COMMIT,
                "org.opencontainers.image.version": ops_module.PINNED_IMAGE_VERSION,
            }
        },
    }
    monkeypatch.setattr(
        ops_module.subprocess,
        "run",
        lambda *_args, **_kwargs: completed([record]),
    )

    with pytest.raises(ops_module.OpsError):
        ops_module.verify_image("res-connect-bedolaga:v3.65.1", IMAGE_ID)


@pytest.mark.parametrize(
    ("running", "status"),
    [(True, "running"), (False, "exited")],
)
def test_verify_legacy_container_exact_state(
    ops_module, monkeypatch, running, status
) -> None:
    record = {
        "Name": "/res-connect-bot-1",
        "Image": IMAGE_ID,
        "State": {"Running": running, "Status": status},
        "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}},
        "Config": {
            "Labels": {
                "com.docker.compose.project": "res-connect",
                "com.docker.compose.service": "bot",
            }
        },
    }
    monkeypatch.setattr(
        ops_module.subprocess,
        "run",
        lambda *_args, **_kwargs: completed([record]),
    )

    ops_module.verify_container(
        "res-connect-bot-1",
        IMAGE_ID,
        expected_running=running,
        expected_project="res-connect",
        expected_service="bot",
        expected_restart_policy="unless-stopped",
    )


def test_production_volume_guard_refuses_existing_volume(ops_module, monkeypatch) -> None:
    monkeypatch.setattr(
        ops_module.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout="other\nres-connect-bedolaga-canary_bedolaga_canary_pg\n",
            stderr="",
        ),
    )

    with pytest.raises(ops_module.OpsError):
        ops_module.assert_volume_absent(
            "res-connect-bedolaga-canary_bedolaga_canary_pg"
        )


