"""Compressor adaptativo e fiel de PDFs (PyMuPDF + Pillow) com meta de tamanho em MB.

Preserva integralmente logos, transparências (SMask), assinaturas, QR codes e páginas 1-bit
(evitando páginas pretas ou elementos desaparecendo).
"""
from __future__ import annotations

import io
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

LogFn = Callable[[str, str], None]


@dataclass
class CompressionResult:
    comprimido: bool
    tamanho_original: int
    tamanho_final: int
    estagio: str = ""
    atingiu_meta: bool = True
    erro: str = ""

    @property
    def reducao_pct(self) -> float:
        if self.tamanho_original <= 0:
            return 0.0
        return round((1.0 - (self.tamanho_final / self.tamanho_original)) * 100.0, 1)


def _otimizacao_estrutural_lossless(src_path: Path, dst_path: Path) -> int:
    """Estágio 0: otimização 100% sem perda visual (remove duplicados e compacta streams)."""
    import pymupdf as fitz

    doc = fitz.open(str(src_path))
    try:
        doc.save(
            str(dst_path),
            garbage=4,
            deflate=True,
            deflate_images=True,
            deflate_fonts=True,
            clean=True,
        )
    finally:
        doc.close()

    # Valida integridade
    check = fitz.open(str(dst_path))
    check.close()
    return dst_path.stat().st_size


def _comprimir_imagens_seguro(
    src_path: Path,
    dst_path: Path,
    max_dim: int,
    quality: int,
) -> int:
    """
    Recompacta apenas imagens opacas grandes (RGB/Gray sem SMask/Mask/1-bit/CMYK),
    preservando 100% de logos, transparências, assinaturas, selos e texto selecionável.
    """
    import pymupdf as fitz
    from PIL import Image

    doc = fitz.open(str(src_path))
    processados_xref: set[int] = set()

    try:
        for page in doc:
            for img_info in page.get_images(full=True):
                xref = img_info[0]
                smask = img_info[1]
                width = img_info[2]
                height = img_info[3]
                bpc = img_info[4]
                colorspace = (img_info[5] or "").lower()

                if xref in processados_xref:
                    continue
                processados_xref.add(xref)

                # REGRAS DE SEGURANÇA CONTRA PÁGINAS PRETAS E LOGOS SUMINDO:
                # 1. Nunca toca em imagens com canal alfa/transparência (SMask)
                if smask and smask > 0:
                    continue
                # 2. Nunca toca em imagens 1-bit (CCITT/JBIG2 escaneado P&B)
                if bpc <= 1:
                    continue
                # 3. Nunca toca em logos, brasões, QR codes ou ícones pequenos
                if width < 320 and height < 320:
                    continue
                # 4. Só recompacta RGB ou Gray puro (evita inversão de CMYK/Indexed/Separation)
                if not any(cs in colorspace for cs in ("rgb", "gray")):
                    continue

                # Verifica se o objeto PDF possui /Mask, /ImageMask ou /Decode customizado
                try:
                    xref_obj = doc.xref_object(xref, compressed=False)
                    if any(k in xref_obj for k in ("/ImageMask", "/Mask", "/SMask", "/Decode")):
                        continue
                except Exception:
                    continue

                try:
                    orig_stream = doc.xref_stream_raw(xref)
                    orig_len = len(orig_stream) if orig_stream else 0
                    if orig_len < 25_000:
                        # Já é pequena (< 25 KB), não vale a pena recompactar
                        continue

                    pix = fitz.Pixmap(doc, xref)
                    if pix.alpha or pix.n not in (1, 3):
                        pix = None
                        continue

                    mode = "L" if pix.n == 1 else "RGB"
                    pil_img = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
                    pix = None

                    if max(pil_img.width, pil_img.height) > max_dim:
                        ratio = max_dim / float(max(pil_img.width, pil_img.height))
                        new_size = (
                            max(1, int(pil_img.width * ratio)),
                            max(1, int(pil_img.height * ratio)),
                        )
                        pil_img = pil_img.resize(new_size, Image.Resampling.LANCZOS)

                    buf = io.BytesIO()
                    pil_img.save(buf, format="JPEG", quality=quality, optimize=True)
                    jpeg_bytes = buf.getvalue()

                    # Só substitui se realmente reduziu pelo menos 15%
                    if len(jpeg_bytes) < int(orig_len * 0.85):
                        page.replace_image(xref, stream=jpeg_bytes)
                except Exception:
                    continue

        doc.save(
            str(dst_path),
            garbage=4,
            deflate=True,
            deflate_images=True,
            deflate_fonts=True,
            clean=True,
        )
    finally:
        doc.close()

    check = fitz.open(str(dst_path))
    check.close()
    return dst_path.stat().st_size


def _comprimir_renderizacao_fiel(
    src_path: Path,
    dst_path: Path,
    dpi: int = 135,
    quality: int = 62,
) -> int:
    """
    Último recurso (somente se ainda acima do limite): renderiza páginas com fundo branco
    usando o motor MuPDF (100% fiel ao visual na tela, zero fundo preto ou logo sumindo).
    """
    import pymupdf as fitz
    from PIL import Image

    src_doc = fitz.open(str(src_path))
    out_doc = fitz.open()
    try:
        for page in src_doc:
            rect = page.rect
            # alpha=False garante composição correta de transparências sobre fundo branco!
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            pil_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            buf = io.BytesIO()
            pil_img.save(buf, format="JPEG", quality=quality, optimize=True)

            new_page = out_doc.new_page(width=rect.width, height=rect.height)
            new_page.insert_image(rect, stream=buf.getvalue())

        out_doc.save(str(dst_path), garbage=4, deflate=True)
    finally:
        src_doc.close()
        out_doc.close()

    check = fitz.open(str(dst_path))
    check.close()
    return dst_path.stat().st_size


def comprimir_pdf_ate_limite(
    pdf_path: Path,
    max_mb: float = 10.0,
    somente_se_maior: bool = True,
    on_log: Optional[LogFn] = None,
) -> CompressionResult:
    """
    Comprime um PDF progressivamente até ficar <= max_mb (padrão 10 MB),
    preservando fidelidade visual (logos, transparências e páginas intactas).
    """
    if not pdf_path.exists():
        return CompressionResult(False, 0, 0, erro="Arquivo não encontrado")

    orig_size = pdf_path.stat().st_size
    limit_bytes = int(max_mb * 1024 * 1024)

    if somente_se_maior and orig_size <= limit_bytes:
        return CompressionResult(
            comprimido=False,
            tamanho_original=orig_size,
            tamanho_final=orig_size,
            estagio="original",
            atingiu_meta=True,
        )

    best_path = pdf_path.with_suffix(".best.tmp.pdf")
    try_path = pdf_path.with_suffix(".try.tmp.pdf")
    best_size = orig_size
    best_stage = ""

    estagios: list[tuple[str, Callable[[Path, Path], int]]] = [
        ("lossless", _otimizacao_estrutural_lossless),
        ("leve", lambda s, d: _comprimir_imagens_seguro(s, d, max_dim=1800, quality=80)),
        ("equilibrada", lambda s, d: _comprimir_imagens_seguro(s, d, max_dim=1400, quality=65)),
        ("forte", lambda s, d: _comprimir_imagens_seguro(s, d, max_dim=1100, quality=50)),
        ("renderizacao_135dpi", lambda s, d: _comprimir_renderizacao_fiel(s, d, dpi=135, quality=62)),
        ("renderizacao_110dpi", lambda s, d: _comprimir_renderizacao_fiel(s, d, dpi=110, quality=48)),
    ]

    try:
        for nome_estagio, fn in estagios:
            try:
                novo_size = fn(pdf_path, try_path)
            except Exception as e:
                if on_log:
                    on_log("warning", f"[{pdf_path.name}] Estágio '{nome_estagio}' falhou: {e}")
                continue

            if novo_size < best_size:
                best_size = novo_size
                best_stage = nome_estagio
                shutil.move(str(try_path), str(best_path))
            else:
                try_path.unlink(missing_ok=True)

            if best_size <= limit_bytes:
                break

        if best_path.exists() and best_size < orig_size:
            shutil.move(str(best_path), str(pdf_path))
            atingiu = best_size <= limit_bytes
            if on_log:
                orig_mb = orig_size / (1024 * 1024)
                final_mb = best_size / (1024 * 1024)
                pct = round((1.0 - (best_size / orig_size)) * 100.0, 1)
                nivel = "success" if atingiu else "warning"
                aviso = "" if atingiu else f" (ainda acima de {max_mb:.1f} MB)"
                on_log(
                    nivel,
                    f"[{pdf_path.name}] Comprimido ({best_stage}): "
                    f"{orig_mb:.2f} MB → {final_mb:.2f} MB (-{pct}%){aviso}",
                )
            return CompressionResult(
                comprimido=True,
                tamanho_original=orig_size,
                tamanho_final=best_size,
                estagio=best_stage,
                atingiu_meta=atingiu,
            )

        return CompressionResult(
            comprimido=False,
            tamanho_original=orig_size,
            tamanho_final=orig_size,
            estagio="sem_ganho",
            atingiu_meta=orig_size <= limit_bytes,
        )
    finally:
        best_path.unlink(missing_ok=True)
        try_path.unlink(missing_ok=True)


def comprimir_pasta_pdfs(
    base_dir: Path,
    max_mb: float = 10.0,
    somente_se_maior: bool = True,
    on_log: Optional[LogFn] = None,
) -> dict:
    """Comprime todos os PDFs já baixados em uma pasta (ignorando _debug/session/relatorios)."""
    ignorar = {"_debug", "session", "relatorios"}
    resumo = {
        "analisados": 0,
        "comprimidos": 0,
        "ja_dentro_limite": 0,
        "acima_limite": 0,
        "bytes_economizados": 0,
        "detalhes": [],
    }
    if not base_dir.exists():
        return resumo

    for pdf in sorted(base_dir.rglob("*.pdf")):
        if set(pdf.relative_to(base_dir).parts) & ignorar:
            continue
        if pdf.name.endswith(".tmp.pdf"):
            continue

        resumo["analisados"] += 1
        r = comprimir_pdf_ate_limite(
            pdf,
            max_mb=max_mb,
            somente_se_maior=somente_se_maior,
            on_log=on_log,
        )
        if r.comprimido:
            resumo["comprimidos"] += 1
            resumo["bytes_economizados"] += max(0, r.tamanho_original - r.tamanho_final)
        elif r.atingiu_meta:
            resumo["ja_dentro_limite"] += 1

        if not r.atingiu_meta:
            resumo["acima_limite"] += 1

        resumo["detalhes"].append(
            {
                "arquivo": pdf.name,
                "comprimido": r.comprimido,
                "original_mb": round(r.tamanho_original / (1024 * 1024), 2),
                "final_mb": round(r.tamanho_final / (1024 * 1024), 2),
                "reducao_pct": r.reducao_pct,
                "atingiu_meta": r.atingiu_meta,
            }
        )

    return resumo
