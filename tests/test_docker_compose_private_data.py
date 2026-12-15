from pathlib import Path

import yaml


def _load_compose_config():
    compose_path = Path(__file__).resolve().parents[1] / "docker-compose.yml"
    with compose_path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def test_analysis_service_has_private_data_mount():
    compose = _load_compose_config()
    analysis_volumes = compose["services"]["analysis"]["volumes"]
    assert "./private_data:/private-data:ro" in analysis_volumes


def test_analysis_service_exposes_private_data_env_var():
    compose = _load_compose_config()
    analysis_env = compose["services"]["analysis"]["environment"]
    assert "PBI_PRIVATE_DATA_DIR=/private-data" in analysis_env


def test_api_service_has_private_data_mount():
    """F.8: private sequences live outside the data volume.

    Without this mount a private phage answers on the metadata endpoints and
    404s on its sequence — present in the database, absent over HTTP. Read-only,
    because the API never writes private data.
    """
    compose = _load_compose_config()
    api_volumes = compose["services"]["api"]["volumes"]
    assert "./private_data:/private-data:ro" in api_volumes


def test_api_service_exposes_private_data_env_var():
    compose = _load_compose_config()
    api_env = compose["services"]["api"]["environment"]
    assert "PBI_PRIVATE_DATA_DIR=/private-data" in api_env


def test_analysis_service_has_results_mount():
    compose = _load_compose_config()
    analysis_volumes = compose["services"]["analysis"]["volumes"]
    assert "./outputs:/results" in analysis_volumes


def test_analysis_service_exposes_results_env_var():
    compose = _load_compose_config()
    analysis_env = compose["services"]["analysis"]["environment"]
    assert "PBI_RESULTS_DIR=/results" in analysis_env


def test_pipeline_service_exposes_writable_home_cache():
    compose = _load_compose_config()
    pipeline_env = compose["services"]["pipeline"]["environment"]
    assert "HOME=/cache" in pipeline_env
    assert "XDG_CACHE_HOME=/cache" in pipeline_env


def test_analysis_service_exposes_writable_matplotlib_config_dirs():
    compose = _load_compose_config()
    analysis_env = compose["services"]["analysis"]["environment"]
    assert "XDG_CONFIG_HOME=/workspace/.config" in analysis_env
    assert "MPLCONFIGDIR=/workspace/.config/matplotlib" in analysis_env


def test_analysis_service_exposes_jupyter_config_dir():
    compose = _load_compose_config()
    analysis_env = compose["services"]["analysis"]["environment"]
    assert "JUPYTER_CONFIG_DIR=/workspace/.jupyter" in analysis_env
