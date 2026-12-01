"""Gerenciamento de estado de lotes, metadados e relatórios CSV/JSON/XLSX."""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape


def sanitize_filename(name: str, max_len: int = 120) -> str:
    """Converte sigla/nome em identificador seguro para pasta/arquivo no Windows."""
    cleaned = re.sub(r"[\\/:*?\"<>|]+", "_", name.strip())
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    return (cleaned or "sem_numero")[:max_len]


@dataclass
class ProcessoItem:
    numero: str
    status: str = "pendente"  # pendente | baixando | concluido | pulado | erro
    arquivo: str = ""
    nome_arquivo: str = ""
    ap: str = ""
    ne: str = ""
    credor: str = ""
    historico: str = ""
    tamanho_bytes: int = 0
    tamanho_original_bytes: int = 0
    comprimido: bool = False
    erro: str = ""
    tentativas: int = 0
    orgao: str = ""
    tipo: str = ""
    assunto: str = ""
    data_processo: str = ""
    url: str = ""
    atualizado_em: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BatchJob:
    job_id: str
    criado_em: str
    status: str = "aguardando"  # aguardando | executando | concluido | cancelado | erro
    itens: list[ProcessoItem] = field(default_factory=list)
    pasta_saida: str = ""
    organizar_por: str = ""
    pasta_unica: bool = False
    relatorio_csv: str = ""
    relatorio_json: str = ""
    relatorio_xlsx: str = ""
    mensagem: str = ""

    @property
    def total(self) -> int:
        return len(self.itens)

    def resumo(self) -> dict[str, Any]:
        counts = {"pendente": 0, "baixando": 0, "concluido": 0, "pulado": 0, "erro": 0}
        for item in self.itens:
            counts[item.status] = counts.get(item.status, 0) + 1
        finalizados = counts["concluido"] + counts["pulado"] + counts["erro"]
        progresso = round((finalizados / self.total) * 100, 1) if self.total else 0.0
        return {
            "job_id": self.job_id,
            "criado_em": self.criado_em,
            "status": self.status,
            "total": self.total,
            "finalizados": finalizados,
            "progresso": progresso,
            "counts": counts,
            "pasta_saida": self.pasta_saida,
            "organizar_por": self.organizar_por,
            "pasta_unica": self.pasta_unica,
            "relatorio_csv": self.relatorio_csv,
            "relatorio_json": self.relatorio_json,
            "relatorio_xlsx": self.relatorio_xlsx,
            "mensagem": self.mensagem,
            "itens": [i.to_dict() for i in self.itens],
        }


def salvar_metadados_processo(pasta_processo: Path, item: ProcessoItem) -> Path:
    """Salva metadata.json dentro da pasta do processo para uso pelo organizador."""
    pasta_processo.mkdir(parents=True, exist_ok=True)
    meta_path = pasta_processo / "metadata.json"
    payload = item.to_dict()
    payload["salvo_em"] = datetime.now().isoformat(timespec="seconds")
    meta_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return meta_path


def _col_index_to_letter(idx: int) -> str:
    """Converte índice 0-based em letra de coluna Excel (0 -> A, 25 -> Z, 26 -> AA)."""
    letters = ""
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def build_xlsx_bytes(
    headers: list[str],
    rows: list[list[Any]],
    sheet_title: str = "Controle Pagamentos",
    col_widths: list[int] | None = None,
) -> bytes:
    """Gera um arquivo .xlsx válido e formatado usando apenas a biblioteca padrão."""
    safe_title = re.sub(r"[\[\]:*?/\\]", "", sheet_title)[:31] or "Planilha1"

    def cell_xml(row_num: int, col_idx: int, value: Any, style_id: int = 0) -> str:
        ref = f"{_col_index_to_letter(col_idx)}{row_num}"
        text = "" if value is None else str(value)
        escaped = xml_escape(text)
        return f'<c r="{ref}" t="inlineStr" s="{style_id}"><is><t>{escaped}</t></is></c>'

    xml_rows: list[str] = []
    # Linha 1: cabeçalho em negrito com fundo escuro
    header_cells = "".join(cell_xml(1, i, h, style_id=1) for i, h in enumerate(headers))
    xml_rows.append(f'<row r="1" ht="22" customHeight="1">{header_cells}</row>')

    # Linhas de dados
    for r_offset, row in enumerate(rows, start=2):
        cells = "".join(cell_xml(r_offset, i, v, style_id=2) for i, v in enumerate(row))
        xml_rows.append(f'<row r="{r_offset}">{cells}</row>')

    cols_xml = ""
    if col_widths:
        cols_items = "".join(
            f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
            for i, w in enumerate(col_widths)
        )
        cols_xml = f"<cols>{cols_items}</cols>"

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{cols_xml}"
        f'<sheetData>{"".join(xml_rows)}</sheetData>'
        "</worksheet>"
    )

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
        "</fonts>"
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF0F172A"/></patternFill></fill>'
        "</fills>"
        '<borders count="2">'
        "<border><left/><right/><top/><bottom/><diagonal/></border>"
        '<border>'
        '<left style="thin"><color rgb="FFCBD5E1"/></left>'
        '<right style="thin"><color rgb="FFCBD5E1"/></right>'
        '<top style="thin"><color rgb="FFCBD5E1"/></top>'
        '<bottom style="thin"><color rgb="FFCBD5E1"/></bottom>'
        "<diagonal/></border>"
        "</borders>"
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="3">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center" horizontal="left"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center" horizontal="left"/></xf>'
        "</cellXfs>"
        "</styleSheet>"
    )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{xml_escape(safe_title)}" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )

    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/styles.xml", styles_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def gerar_planilha_modelo_bytes() -> bytes:
    """Gera planilha modelo .xlsx no formato CONTROLE - PAGAMENTOS."""
    headers = ["AP", "NE", "PROCESSO - PBDOC", "CREDOR", "HISTORICO"]
    exemplos = [
        ["10001", "20001", "ORG-OFN-2026/00001", "EMPRESA EXEMPLO A LTDA", "Prestação de Serviços"],
        ["10002", "20002", "ORG-PRC-2026/00002", "EMPRESA EXEMPLO B LTDA", "Aquisição de Materiais"],
    ]
    return build_xlsx_bytes(
        headers=headers,
        rows=exemplos,
        sheet_title="Controle Pagamentos",
        col_widths=[12, 12, 24, 42, 42],
    )


def gerar_relatorios_lote(job: BatchJob, output_dir: Path) -> tuple[Path, Path, Path]:
    """Gera relatórios CSV, JSON e Excel (.xlsx) do lote."""
    reports_dir = output_dir / "relatorios"
    reports_dir.mkdir(parents=True, exist_ok=True)

    csv_path = reports_dir / f"relatorio_{job.job_id}.csv"
    json_path = reports_dir / f"relatorio_{job.job_id}.json"
    xlsx_path = reports_dir / f"controle_pagamentos_{job.job_id}.xlsx"

    fieldnames = [
        "ap",
        "ne",
        "numero",
        "credor",
        "historico",
        "nome_arquivo",
        "status",
        "orgao",
        "tipo",
        "assunto",
        "data_processo",
        "arquivo",
        "tamanho_kb",
        "tentativas",
        "erro",
        "url",
        "atualizado_em",
    ]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, delimiter=";")
        writer.writeheader()
        for item in job.itens:
            writer.writerow(
                {
                    "ap": item.ap,
                    "ne": item.ne,
                    "numero": item.numero,
                    "credor": item.credor,
                    "historico": item.historico,
                    "nome_arquivo": item.nome_arquivo or (Path(item.arquivo).name if item.arquivo else ""),
                    "status": item.status,
                    "orgao": item.orgao,
                    "tipo": item.tipo,
                    "assunto": item.assunto,
                    "data_processo": item.data_processo,
                    "arquivo": item.arquivo,
                    "tamanho_kb": round(item.tamanho_bytes / 1024, 1) if item.tamanho_bytes else 0,
                    "tentativas": item.tentativas,
                    "erro": item.erro,
                    "url": item.url,
                    "atualizado_em": item.atualizado_em,
                }
            )

    xlsx_headers = [
        "AP",
        "NE",
        "PROCESSO - PBDOC",
        "CREDOR",
        "HISTORICO",
        "NOME DO ARQUIVO",
        "STATUS",
        "TAMANHO (KB)",
        "COMPRIMIDO",
        "ERRO / OBSERVACAO",
    ]
    xlsx_rows = [
        [
            item.ap,
            item.ne,
            item.numero,
            item.credor,
            item.historico,
            item.nome_arquivo or (Path(item.arquivo).name if item.arquivo else ""),
            item.status.upper(),
            round(item.tamanho_bytes / 1024, 1) if item.tamanho_bytes else 0,
            "SIM" if item.comprimido else "NAO",
            item.erro,
        ]
        for item in job.itens
    ]
    xlsx_bytes = build_xlsx_bytes(
        headers=xlsx_headers,
        rows=xlsx_rows,
        sheet_title="Controle Pagamentos",
        col_widths=[12, 12, 24, 38, 38, 60, 14, 14, 13, 36],
    )
    xlsx_path.write_bytes(xlsx_bytes)

    job.relatorio_csv = str(csv_path)
    job.relatorio_json = str(json_path)
    job.relatorio_xlsx = str(xlsx_path)

    json_path.write_text(
        json.dumps(job.resumo(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    return csv_path, json_path, xlsx_path
