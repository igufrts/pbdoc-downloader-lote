"""Parser e normalizador de listas e planilhas estruturadas (.txt, .csv, .xlsx)."""
from __future__ import annotations

import csv
import io
import re
import unicodedata
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

# Padrões reconhecidos no PBdoc / SIGA-Doc e protocolos administrativos da Paraíba:
# Exemplos:
#   SEAD-PRC-2024/12345  ou  SEAD-PRC-2024-12345
#   ORG-OFN-2026/00001   ou  ORG-OFN-2026-00001
#   COD-PRC-00014/2021
#   PB-DOC-2023/00123-V01
#   12345.67890/2024
PBDOC_SIGLA_RE = re.compile(
    r"\b([A-Z0-9]{2,12}-[A-Z]{2,6}-\d{4}[/\-]\d{1,8}(?:-[A-Z0-9]{1,5})?|"
    r"[A-Z0-9]{2,12}-[A-Z]{2,6}-\d{1,8}[/\-]\d{4}(?:-[A-Z0-9]{1,5})?)\b",
    re.IGNORECASE,
)

# Converte ORGAO-TIPO-AAAA-NNNNN (ou NNNNN-AAAA) com hífen para o formato oficial com barra '/'
_PBDOC_HYPHEN_RE = re.compile(
    r"^([A-Z0-9]{2,12}-[A-Z]{2,6})-(\d{4}|\d{1,8})-(\d{1,8}|\d{4})(-[A-Z0-9]{1,5})?$"
)

GENERIC_PROCESSO_RE = re.compile(
    r"\b(\d{4,7}[.\-/]\d{4,7}[/\-]\d{2,4}(?:-[A-Z]{2,10})?|"
    r"\d{5,8}/\d{4}(?:-[A-Z]{2,10})?)\b",
    re.IGNORECASE,
)

HEADER_WORDS = {
    "processo",
    "processos",
    "processo - pbdoc",
    "numero",
    "número",
    "sigla",
    "protocolo",
    "nº",
    "n°",
    "id",
    "codigo",
    "código",
    "documento",
}

DEFAULT_FILENAME_TEMPLATE = "AP {ap} - NE {ne} - Processo {processo} - Credor {credor} - {historico}"


def _norm_key(text: str) -> str:
    """Remove acentos e normaliza texto de cabeçalho para comparação."""
    nfkd = unicodedata.normalize("NFKD", text.strip().lower())
    sem_acento = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", sem_acento).strip()


def normalizar_numero_processo(raw: str) -> str:
    """Limpa espaços, aspas e converte hífen ano-número PBdoc para barra (ex: ORG-OFN-2026-00001 -> ORG-OFN-2026/00001)."""
    texto = raw.strip().strip("\ufeff\"'`,;")
    texto = re.sub(r"\s+", "", texto).upper()
    m = _PBDOC_HYPHEN_RE.match(texto)
    if m:
        prefixo, parte1, parte2, sufixo = m.groups()
        texto = f"{prefixo}-{parte1}/{parte2}{sufixo or ''}"
    return texto


def sanitizar_nome_arquivo_windows(nome: str, max_len: int = 180) -> str:
    """Limpa caracteres proibidos no Windows preservando leitura humana agradável."""
    s = nome.strip()
    # Troca barra de número de processo por hífen
    s = s.replace("/", "-").replace("\\", "-")
    # Remove/substitui outros caracteres inválidos no Windows (: * ? " < > |)
    s = re.sub(r'[:*?"<>|]+', "", s)
    s = re.sub(r"\s+", " ", s).strip(" .-_")
    # Remove separadores vazios duplicados (ex: "- -")
    s = re.sub(r"\s*-\s*-\s*", " - ", s)
    s = re.sub(r"^-\s*|\s*-$", "", s).strip()
    if len(s) > max_len:
        s = s[:max_len].rstrip(" .-_")
    return s or "processo"


def montar_nome_arquivo(
    processo: str,
    ap: str = "",
    ne: str = "",
    credor: str = "",
    historico: str = "",
    template: str = DEFAULT_FILENAME_TEMPLATE,
) -> str:
    """Gera o nome final do arquivo PDF a partir das colunas da planilha e template."""
    proc_fmt = processo.replace("/", "-")

    # Se não há metadados de planilha, usa o padrão simples <sigla>_completo.pdf
    if not any([ap.strip(), ne.strip(), credor.strip(), historico.strip()]):
        return f"{sanitizar_nome_arquivo_windows(proc_fmt)}_completo.pdf"

    # Se o template é o padrão, omite partes vazias de forma limpa
    if template.strip() == DEFAULT_FILENAME_TEMPLATE:
        partes: list[str] = []
        if ap.strip():
            partes.append(f"AP {ap.strip()}")
        if ne.strip():
            partes.append(f"NE {ne.strip()}")
        partes.append(f"Processo {proc_fmt}")
        if credor.strip():
            partes.append(f"Credor {credor.strip()}")
        if historico.strip():
            partes.append(historico.strip())
        base = " - ".join(partes)
    else:
        valores = {
            "ap": ap.strip(),
            "ne": ne.strip(),
            "processo": proc_fmt,
            "credor": credor.strip(),
            "historico": historico.strip(),
        }
        try:
            base = template.format(**valores)
        except Exception:
            base = f"AP {ap} - NE {ne} - Processo {proc_fmt} - Credor {credor} - {historico}"

    base_limpa = sanitizar_nome_arquivo_windows(base)
    if not base_limpa.lower().endswith(".pdf"):
        base_limpa += ".pdf"
    return base_limpa


@dataclass
class ParsedRow:
    numero: str
    ap: str = ""
    ne: str = ""
    credor: str = ""
    historico: str = ""
    nome_arquivo: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ParseResult:
    processos: list[str]
    duplicados: int
    ignorados: list[str]
    total_linhas: int
    itens: list[ParsedRow] = field(default_factory=list)
    estruturado: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "processos": self.processos,
            "itens": [i.to_dict() for i in self.itens],
            "estruturado": self.estruturado,
            "total_validos": len(self.itens) if self.itens else len(self.processos),
            "duplicados": self.duplicados,
            "ignorados": self.ignorados[:50],
            "total_ignorados": len(self.ignorados),
            "total_linhas": self.total_linhas,
        }


def _extrair_sigla_de_celula(valor: str) -> str:
    """Extrai a primeira sigla/número de processo válido de uma célula."""
    raw = valor.strip()
    if not raw or raw.startswith("#") or raw.lower().strip(":;,. ") in HEADER_WORDS:
        return ""
    m = PBDOC_SIGLA_RE.search(raw)
    if m:
        return normalizar_numero_processo(m.group(1))
    m2 = GENERIC_PROCESSO_RE.search(raw)
    if m2:
        return normalizar_numero_processo(m2.group(1))
    return ""


def _col_ref_to_index(cell_ref: str) -> int:
    """Converte referência Excel (ex: 'C6' -> 2, 'AA10' -> 26)."""
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _ler_xlsx_linhas(data: bytes) -> list[list[str]]:
    """Lê todas as linhas de todas as abas de um .xlsx preservando índices de coluna."""
    todas_linhas: list[list[str]] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts = [
                        t.text or ""
                        for t in si.iter()
                        if t.tag.endswith("}t") or t.tag == "t"
                    ]
                    shared_strings.append("".join(parts))

        sheet_names = sorted(
            n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        for sheet_name in sheet_names:
            root = ET.fromstring(zf.read(sheet_name))
            for row_elem in root.iter():
                if not (row_elem.tag.endswith("}row") or row_elem.tag == "row"):
                    continue
                row_map: dict[int, str] = {}
                next_col = 0
                for cell in row_elem:
                    if not (cell.tag.endswith("}c") or cell.tag == "c"):
                        continue
                    ref = cell.attrib.get("r", "")
                    col_idx = _col_ref_to_index(ref) if ref else next_col
                    next_col = col_idx + 1

                    cell_type = cell.attrib.get("t", "")
                    val_elem = None
                    inline_parts: list[str] = []
                    for child in cell:
                        if child.tag.endswith("}v") or child.tag == "v":
                            val_elem = child
                        elif child.tag.endswith("}is") or child.tag == "is":
                            inline_parts.extend(
                                t.text or ""
                                for t in child.iter()
                                if t.tag.endswith("}t") or t.tag == "t"
                            )

                    text_val = ""
                    if inline_parts:
                        text_val = "".join(inline_parts).strip()
                    elif val_elem is not None and val_elem.text is not None:
                        raw_val = val_elem.text.strip()
                        if cell_type == "s":
                            try:
                                idx = int(raw_val)
                                if 0 <= idx < len(shared_strings):
                                    text_val = shared_strings[idx].strip()
                            except ValueError:
                                text_val = ""
                        else:
                            # Remove ".0" de números inteiros vindos do Excel (ex: AP 10001.0)
                            if re.fullmatch(r"\d+\.0+", raw_val):
                                raw_val = raw_val.split(".")[0]
                            text_val = raw_val

                    if text_val:
                        row_map[col_idx] = text_val

                if row_map:
                    max_col = max(row_map.keys())
                    row_list = [row_map.get(i, "") for i in range(max_col + 1)]
                    todas_linhas.append(row_list)
    return todas_linhas


def _detectar_mapa_colunas(linhas: list[list[str]]) -> tuple[int, dict[str, int]]:
    """Localiza a linha de cabeçalho e o índice das colunas (ap, ne, processo, credor, historico)."""
    for idx, row in enumerate(linhas[:30]):
        col_map: dict[str, int] = {}
        for col_i, cell in enumerate(row):
            k = _norm_key(cell)
            if not k:
                continue
            if k in ("ap", "n ap", "num ap", "numero ap", "autorizacao de pagamento"):
                col_map["ap"] = col_i
            elif k in ("ne", "n ne", "num ne", "numero ne", "nota de empenho", "empenho"):
                col_map["ne"] = col_i
            elif "processo" in k or "pbdoc" in k or k in ("sigla", "protocolo"):
                col_map["processo"] = col_i
            elif "credor" in k or "fornecedor" in k or "favorecido" in k or "empresa" in k or "interessado" in k:
                col_map["credor"] = col_i
            elif "historico" in k or "assunto" in k or "objeto" in k or "descricao" in k:
                col_map["historico"] = col_i

        # Considera cabeçalho válido se tiver coluna de processo + ao menos 1 coluna de metadado
        if "processo" in col_map and len(col_map) >= 2:
            return idx, col_map

    return -1, {}


def extrair_processos_de_linhas_estruturadas(
    linhas: list[list[str]],
    template: str = DEFAULT_FILENAME_TEMPLATE,
) -> Optional[ParseResult]:
    """Tenta interpretar a planilha como tabela estruturada (AP, NE, PROCESSO, CREDOR, HISTORICO)."""
    header_idx, col_map = _detectar_mapa_colunas(linhas)
    if header_idx < 0:
        return None

    itens: list[ParsedRow] = []
    processos: list[str] = []
    vistos: set[tuple[str, str]] = set()
    duplicados = 0
    ignorados: list[str] = []

    def get_col(row: list[str], key: str) -> str:
        c = col_map.get(key)
        if c is None or c >= len(row):
            return ""
        return row[c].strip()

    for row in linhas[header_idx + 1 :]:
        raw_proc = get_col(row, "processo")
        sigla = _extrair_sigla_de_celula(raw_proc)
        if not sigla:
            joined = " | ".join(c for c in row if c.strip())
            if joined:
                ignorados.append(joined)
            continue

        ap = get_col(row, "ap")
        ne = get_col(row, "ne")
        credor = get_col(row, "credor")
        historico = get_col(row, "historico")
        nome_arquivo = montar_nome_arquivo(
            processo=sigla,
            ap=ap,
            ne=ne,
            credor=credor,
            historico=historico,
            template=template,
        )

        chave = (sigla, nome_arquivo)
        if chave in vistos:
            duplicados += 1
            continue
        vistos.add(chave)

        itens.append(
            ParsedRow(
                numero=sigla,
                ap=ap,
                ne=ne,
                credor=credor,
                historico=historico,
                nome_arquivo=nome_arquivo,
            )
        )
        processos.append(sigla)

    return ParseResult(
        processos=processos,
        duplicados=duplicados,
        ignorados=ignorados,
        total_linhas=len(linhas),
        itens=itens,
        estruturado=True,
    )


def extrair_processos_de_texto(texto: str) -> ParseResult:
    """Extrai e deduplica números de processos de texto livre ou colado."""
    linhas = texto.splitlines()
    encontrados: list[str] = []
    itens: list[ParsedRow] = []
    vistos: set[str] = set()
    duplicados = 0
    ignorados: list[str] = []

    for linha in linhas:
        raw = linha.strip()
        if not raw or raw.startswith("#"):
            continue

        if raw.lower().strip(":;,. ") in HEADER_WORDS:
            continue

        matches_spans: list[tuple[int, int, str]] = []
        for m in PBDOC_SIGLA_RE.finditer(raw):
            matches_spans.append((m.start(), m.end(), m.group(1)))
        for m in GENERIC_PROCESSO_RE.finditer(raw):
            if not any(s <= m.start() < e or s < m.end() <= e for s, e, _ in matches_spans):
                matches_spans.append((m.start(), m.end(), m.group(1)))

        matches_spans.sort(key=lambda x: x[0])
        matches = [val for _, _, val in matches_spans]

        if matches:
            for m in matches:
                norm = normalizar_numero_processo(m)
                if norm in vistos:
                    duplicados += 1
                else:
                    vistos.add(norm)
                    encontrados.append(norm)
                    itens.append(ParsedRow(numero=norm, nome_arquivo=montar_nome_arquivo(norm)))
            continue

        tokens = [t.strip() for t in re.split(r"[;,\t]+", raw) if t.strip()]
        achou_token = False
        for token in tokens:
            if token.lower() in HEADER_WORDS:
                continue
            norm = normalizar_numero_processo(token)
            if len(norm) >= 5 and any(ch.isdigit() for ch in norm) and re.search(r"[-/]", norm):
                achou_token = True
                if norm in vistos:
                    duplicados += 1
                else:
                    vistos.add(norm)
                    encontrados.append(norm)
                    itens.append(ParsedRow(numero=norm, nome_arquivo=montar_nome_arquivo(norm)))

        if not achou_token:
            ignorados.append(raw)

    return ParseResult(
        processos=encontrados,
        duplicados=duplicados,
        ignorados=ignorados,
        total_linhas=len(linhas),
        itens=itens,
        estruturado=False,
    )


def extrair_processos_de_bytes(
    filename: str,
    data: bytes,
    template: str = DEFAULT_FILENAME_TEMPLATE,
) -> ParseResult:
    """Extrai processos (estruturados ou simples) de bytes de .txt, .csv ou .xlsx."""
    ext = Path(filename).suffix.lower()

    if ext == ".xlsx":
        linhas = _ler_xlsx_linhas(data)
        estruturado = extrair_processos_de_linhas_estruturadas(linhas, template=template)
        if estruturado is not None and estruturado.itens:
            return estruturado
        flat = [cell for row in linhas for cell in row if cell]
        return extrair_processos_de_texto("\n".join(flat))

    try:
        texto = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = data.decode("latin-1", errors="replace")

    if ext == ".csv":
        sample = texto[:2048]
        delimiter = ";" if sample.count(";") >= sample.count(",") else ","
        linhas_csv = [[c.strip() for c in row] for row in csv.reader(io.StringIO(texto), delimiter=delimiter)]
        estruturado = extrair_processos_de_linhas_estruturadas(linhas_csv, template=template)
        if estruturado is not None and estruturado.itens:
            return estruturado
        linhas_flat = [cell for row in linhas_csv for cell in row if cell]
        return extrair_processos_de_texto("\n".join(linhas_flat))

    return extrair_processos_de_texto(texto)


def extrair_processos_de_arquivo(
    path: str | Path,
    template: str = DEFAULT_FILENAME_TEMPLATE,
) -> ParseResult:
    """Lê um arquivo .txt, .csv ou .xlsx do disco e extrai os processos."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Arquivo não encontrado: {p}")
    return extrair_processos_de_bytes(p.name, p.read_bytes(), template=template)
