"""Organização de processos baixados em estrutura de pastas padronizada."""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

from .config import config, get_download_dir

MESES_PT = {
    1: "01-Janeiro",
    2: "02-Fevereiro",
    3: "03-Marco",
    4: "04-Abril",
    5: "05-Maio",
    6: "06-Junho",
    7: "07-Julho",
    8: "08-Agosto",
    9: "09-Setembro",
    10: "10-Outubro",
    11: "11-Novembro",
    12: "12-Dezembro",
}

PASTAS_IGNORADAS = {"organizados", "relatorios", "session", "_debug"}
ARQUIVOS_IGNORADOS = {"metadata.json", "debug_page.html"}


class ProcessoOrganizer:
    """Organiza arquivos baixados usando metadados reais do PBdoc e heurísticas."""

    def __init__(self, base_dir: Optional[Path] = None, criterio: Optional[str] = None):
        self.base_dir = Path(base_dir) if base_dir else get_download_dir()
        self.criterio = criterio or config["pbd"].get("organizar_por", "orgao")
        self.categorias = config["pbd"].get("categorias", [])

    def organizar(self, arquivo: Path) -> Path:
        """Organiza um arquivo na estrutura de pastas destino."""
        metadados = self._extrair_metadados(arquivo)
        destino = self._calcular_destino(metadados)
        destino.mkdir(parents=True, exist_ok=True)

        nome_final = self._nome_unico(destino, arquivo.name)
        destino_final = destino / nome_final

        if arquivo.resolve() != destino_final.resolve():
            shutil.move(str(arquivo), str(destino_final))
            # Copia metadata.json se existir na pasta original
            meta_origem = arquivo.parent / "metadata.json"
            meta_dest = destino / "metadata.json"
            if meta_origem.exists() and not meta_dest.exists():
                shutil.copy2(str(meta_origem), str(meta_dest))

        return destino_final

    def _carregar_metadata_json(self, arquivo: Path) -> dict:
        meta_path = arquivo.parent / "metadata.json"
        if meta_path.exists():
            try:
                return json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _extrair_metadados(self, arquivo: Path) -> dict:
        """Combina metadata.json (salvo pelo downloader) com parsing do nome/pasta."""
        partes = arquivo.relative_to(self.base_dir).parts
        meta_salvo = self._carregar_metadata_json(arquivo)

        numero = meta_salvo.get("numero") or (partes[-2] if len(partes) >= 2 else "sem_numero")
        assunto = meta_salvo.get("assunto", "")
        tipo_salvo = meta_salvo.get("tipo", "")
        orgao_salvo = meta_salvo.get("orgao", "")
        data_salva = meta_salvo.get("data_processo", "")

        tipo = self._classificar_tipo(numero, arquivo.name, f"{tipo_salvo} {assunto}")
        orgao = orgao_salvo or self._extrair_orgao(numero)
        ano, mes = self._extrair_ano_mes(numero, data_salva)

        return {
            "arquivo_original": arquivo.name,
            "extensao": arquivo.suffix.lower(),
            "numero_processo": numero,
            "pasta_processo": partes[-2] if len(partes) >= 2 else "sem_numero",
            "tipo": tipo,
            "orgao": orgao,
            "ano": ano,
            "mes": mes,
            "assunto": assunto,
        }

    def _classificar_tipo(self, numero: str, nome_arquivo: str, contexto: str = "") -> str:
        """Classifica a categoria do processo usando assunto, espécie e nome."""
        texto = f"{numero} {nome_arquivo} {contexto}".lower()

        padroes = {
            "Licitação": [
                r"licita",
                r"preg[aã]o",
                r"concorr",
                r"tomada de pre",
                r"dispensa",
                r"inexigibilidade",
                r"ata de registro",
            ],
            "Pessoal": [
                r"pessoal",
                r"servidor",
                r"nomea",
                r"exoner",
                r"aposent",
                r"pens[aã]o",
                r"f[eé]rias",
                r"licen[çc]a",
                r"progress[aã]o",
                r"folha de pagamento",
            ],
            "Financeiro": [
                r"financeir",
                r"pagamento",
                r"empenho",
                r"liquida",
                r"nota fiscal",
                r"nf-",
                r"nfse",
                r"di[aá]ria",
                r"prest[aã]o de contas",
            ],
            "Contrato": [
                r"contrat",
                r"aditivo",
                r"termo adit",
                r"apostila",
                r"conv[eê]nio",
            ],
            "Administrativo": [
                r"administrativ",
                r"processo adm",
                r"sindic",
                r"investig",
                r"pedido",
                r"requerimento",
                r"of[ií]cio",
                r"memorando",
            ],
        }

        for tipo, regex_list in padroes.items():
            for regex in regex_list:
                if re.search(regex, texto):
                    return tipo

        return "Outros"

    def _extrair_orgao(self, numero: str) -> str:
        """Extrai sigla do órgão do formato PBdoc (ex: SEAD-PRC-2024/12345 -> SEAD)."""
        upper = numero.upper()
        # Formato PBdoc padrão: ORGAO-PRC-NNNNN/AAAA
        m_prefix = re.match(r"^([A-Z0-9]{2,12})-[A-Z]{2,6}-", upper)
        if m_prefix:
            return m_prefix.group(1)

        # Formato alternativo com sufixo: 12345/2024-SEAD
        m_suffix = re.search(r"-([A-Z]{2,10})$", upper)
        if m_suffix:
            return m_suffix.group(1)

        return "Nao_Identificado"

    def _extrair_ano_mes(self, numero: str, data_salva: str = "") -> tuple[str, str]:
        """Extrai ano e mês do processo (ou data atual como fallback)."""
        if data_salva:
            m_data = re.search(r"(\d{2})/(\d{2})/(20\d{2})", data_salva)
            if m_data:
                mes_num = int(m_data.group(2))
                return m_data.group(3), MESES_PT.get(mes_num, "00-Desconhecido")

        m_ano = re.search(r"(20\d{2})", numero)
        ano = m_ano.group(1) if m_ano else str(datetime.now().year)
        mes = MESES_PT[datetime.now().month]
        return ano, mes

    def _calcular_destino(self, metadados: dict) -> Path:
        base = self.base_dir / "organizados"
        pasta_proc = metadados["pasta_processo"]

        if self.criterio == "tipo":
            return base / metadados["tipo"] / pasta_proc
        if self.criterio == "numero":
            return base / pasta_proc
        if self.criterio == "data":
            return base / metadados["ano"] / metadados["mes"] / pasta_proc
        if self.criterio == "orgao":
            return base / metadados["orgao"] / metadados["ano"] / pasta_proc
        return base / "Geral" / pasta_proc

    def _nome_unico(self, pasta: Path, nome: str) -> str:
        destino = pasta / nome
        if not destino.exists():
            return nome

        stem = destino.stem
        suffix = destino.suffix
        counter = 1
        while True:
            novo = f"{stem}_{counter}{suffix}"
            if not (pasta / novo).exists():
                return novo
            counter += 1

    def organizar_tudo(self) -> dict:
        """Organiza todos os documentos baixados em base_dir."""
        resultados = {"movidos": 0, "erros": 0, "detalhes": []}
        if not self.base_dir.exists():
            return resultados

        for arquivo in list(self.base_dir.rglob("*")):
            if not arquivo.is_file():
                continue
            rel_parts = set(arquivo.relative_to(self.base_dir).parts)
            if rel_parts & PASTAS_IGNORADAS:
                continue
            if arquivo.name.lower() in ARQUIVOS_IGNORADOS:
                continue

            try:
                destino = self.organizar(arquivo)
                resultados["movidos"] += 1
                resultados["detalhes"].append(str(destino.relative_to(self.base_dir)))
            except Exception as e:
                resultados["erros"] += 1
                resultados["detalhes"].append(f"ERRO {arquivo.name}: {e}")

        self._limpar_pastas_vazias(self.base_dir)
        return resultados

    def _limpar_pastas_vazias(self, pasta: Path) -> None:
        """Remove subpastas que ficaram vazias ou apenas com metadata.json já copiado."""
        for subpasta in list(pasta.iterdir()):
            if not subpasta.is_dir() or subpasta.name in PASTAS_IGNORADAS:
                continue
            self._limpar_pastas_vazias(subpasta)
            try:
                itens = list(subpasta.iterdir())
                if not itens:
                    subpasta.rmdir()
                elif len(itens) == 1 and itens[0].name == "metadata.json":
                    itens[0].unlink(missing_ok=True)
                    subpasta.rmdir()
            except OSError:
                pass
