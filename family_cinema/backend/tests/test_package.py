from pathlib import Path
import yaml


def test_package_only_requests_required_mount_and_api_permissions():
    app_dir = Path(__file__).resolve().parents[2]
    config = yaml.safe_load((app_dir / "config.yaml").read_text())
    assert config["arch"] == ["amd64", "aarch64"]
    assert config["ingress"] and config["panel_admin"] is False
    assert config["ingress_port"] == 8099
    assert config["homeassistant_api"]
    assert config["map"] == [{"type": "media", "read_only": False}]
    assert config["ports"] == {"8100/tcp": 8100}
    for key in ("hassio_api", "host_network", "privileged", "full_access", "docker_api"):
        assert not config.get(key)
    assert config["options"] == {}
    assert config["schema"] == {"core_tls_hostname": "str?", "plex_cast_url": "str?"}
    build = yaml.safe_load((app_dir / "build.yaml").read_text())
    assert set(build["build_from"]) == set(config["arch"])
    repository = yaml.safe_load((app_dir.parent / "repository.yaml").read_text())
    assert all(repository[key] for key in ("name", "url", "maintainer"))


def test_runtime_base_is_independent_of_supervisor_build_from():
    app_dir = Path(__file__).resolve().parents[2]
    dockerfile = (app_dir / "Dockerfile").read_text()
    stages = [line.split()[1] for line in dockerfile.splitlines() if line.startswith("FROM ")]
    assert stages[-1] == "python:3.12-slim-bookworm"
