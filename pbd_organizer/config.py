"""Gerenciamento centralizado de configuração do Organizador PBdoc."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "pbd": {
        "base_url": "https://pbdoc.pb.gov.br",
        "login_url": "https://pbdoc.pb.gov.br/siga/app/principal",
        "exibir_url_template": "https://pbdoc.pb.gov.br/sigaex/app/expediente/doc/exibir?sigla={sigla}",
        "pdf_url_template": "https://pbdoc.pb.gov.br/sigaex/app/arquivo/exibir?arquivo={sigla_arquivo}.pdf&completo=1",
        "processos_url": "https://pbdoc.pb.gov.br/siga/app/principal",
        "selectors": {
            "username": "#username, input[name='username'], input[name='j_username']",
            "password": "#password, input[name='password'], input[name='j_password']",
            "submit": "button[type='submit'], input[type='submit']",
            "busca_rapida": "input[placeholder='Número de Documento'], input[name='sigla'], input[placeholder*='Sigla']",
            "ver_completo": "a[href*='exibirProcesso'], a:has-text('Ver Dossiê'), a:has-text('Ver Documento Completo'), a:has-text('Documento Completo')",
            "botao_pdf": "#pdflink, a[href*='arquivo/exibir'][href*='completo=1'], a[href*='arquivo/exibir'][href*='.pdf']",
            "lista_processos": "table tbody tr",
            "numero_processo": "td:first-child a",
            "download_anexo": "a.anexo, a[href*='arquivo/exibir'], a[href*='download'], a[href*='.pdf']",
        },
        "download_dir": "downloads",
        "session_file": "session/storage_state.json",
        "organizar_por": "orgao",
        "organizar_automaticamente": False,
        "pular_existentes": True,
        "categorias": [
            "Administrativo",
            "Licitação",
            "Pessoal",
            "Financeiro",
            "Contrato",
            "Outros",
        ],
        "download": {
            "headless": True,
            "timeout": 45000,
            "pdf_timeout": 90000,
            "max_retries": 3,
            "delay_between_requests": 1.5,
        },
    },
    "web": {
        "host": "127.0.0.1",
        "port": 8765,
    },
    "credentials": {},
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Mescla dicionários recursivamente sem perder chaves padrão."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Carrega config.json, aplica defaults e sobrescreve credenciais com .env."""
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    path = config_path or CONFIG_PATH

    loaded: dict[str, Any] = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            loaded = json.load(f)

    merged = _deep_merge(DEFAULT_CONFIG, loaded)

    # Sobrescreve credenciais do .env (nunca grava no config.json)
    if username := os.getenv("PBDOC_USERNAME"):
        merged.setdefault("credentials", {})["username"] = username
    if password := os.getenv("PBDOC_PASSWORD"):
        merged.setdefault("credentials", {})["password"] = password

    return merged


def save_config(new_config: dict[str, Any], config_path: Path | None = None) -> dict[str, Any]:
    """Salva configurações no config.json sem persistir senha em texto puro."""
    path = config_path or CONFIG_PATH
    sanitized = _deep_merge(DEFAULT_CONFIG, new_config)
    sanitized["credentials"] = {}

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(sanitized, f, indent=2, ensure_ascii=False)

    # Atualiza dicionário global in-place
    refreshed = load_config(path)
    config.clear()
    config.update(refreshed)
    return config


def resolve_path(path_str: str | Path) -> Path:
    """Resolve caminhos relativos a partir da raiz do projeto."""
    p = Path(path_str)
    if not p.is_absolute():
        return (PROJECT_ROOT / p).resolve()
    return p


def get_download_dir(cfg: dict[str, Any] | None = None) -> Path:
    c = cfg or config
    return resolve_path(c["pbd"]["download_dir"])


def get_session_file(cfg: dict[str, Any] | None = None) -> Path:
    c = cfg or config
    return resolve_path(c["pbd"].get("session_file", "session/storage_state.json"))


config = load_config()
