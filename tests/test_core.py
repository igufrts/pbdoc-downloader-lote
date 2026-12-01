"""Testes automatizados para parser de lotes, organizador, relatórios e servidor web."""
from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from pathlib import Path

from pbd_organizer.batch_parser import (
    extrair_processos_de_bytes,
    extrair_processos_de_texto,
)
from pbd_organizer.organizer import ProcessoOrganizer
from pbd_organizer.state import (
    BatchJob,
    ProcessoItem,
    build_xlsx_bytes,
    gerar_planilha_modelo_bytes,
    gerar_relatorios_lote,
    salvar_metadados_processo,
)


def _criar_xlsx_minimo(valores: list[str]) -> bytes:
    """Cria um arquivo .xlsx mínimo válido em memória usando apenas stdlib."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        shared_items = "".join(f"<si><t>{v}</t></si>" for v in valores)
        zf.writestr(
            "xl/sharedStrings.xml",
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{shared_items}</sst>',
        )
        rows = "".join(
            f'<row r="{i + 1}"><c r="A{i + 1}" t="s"><v>{i}</v></c></row>'
            for i in range(len(valores))
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{rows}</sheetData></worksheet>",
        )
    return buf.getvalue()


class TestBatchParser(unittest.TestCase):
    def test_texto_com_duplicados_e_cabecalhos(self) -> None:
        texto = """
        Processo
        SEAD-PRC-2024/00123
        cod-prc-00014/2021
        ORG-OFN-2026-00001
        SEAD-PRC-2024/00123
        linha qualquer invalida
        # comentario
        ORG-MEM-2025/00099; 12345.67890/2024
        """
        res = extrair_processos_de_texto(texto)
        self.assertEqual(
            res.processos,
            [
                "SEAD-PRC-2024/00123",
                "COD-PRC-00014/2021",
                "ORG-OFN-2026/00001",
                "ORG-MEM-2025/00099",
                "12345.67890/2024",
            ],
        )
        self.assertEqual(res.duplicados, 1)
        self.assertEqual(len(res.ignorados), 1)

    def test_csv_e_xlsx(self) -> None:
        csv_bytes = "Processo;Assunto\nSEAD-PRC-2024/11111;Compra\nCOD-PRC-00002/2023;Contrato\n".encode("utf-8")
        res_csv = extrair_processos_de_bytes("lista.csv", csv_bytes)
        self.assertEqual(res_csv.processos, ["SEAD-PRC-2024/11111", "COD-PRC-00002/2023"])

        xlsx_bytes = _criar_xlsx_minimo(["Sigla", "SEDUC-PRC-2024/00555", "SEAD-PRC-2024/11111"])
        res_xlsx = extrair_processos_de_bytes("planilha.xlsx", xlsx_bytes)
        self.assertEqual(res_xlsx.processos, ["SEDUC-PRC-2024/00555", "SEAD-PRC-2024/11111"])

    def test_planilha_controle_pagamentos_estruturada(self) -> None:
        # Simula exatamente a planilha da imagem (título acima, cabeçalho na linha 3, anotação no rodapé)
        xlsx_bytes = build_xlsx_bytes(
            headers=["", "", "CONTROLE - PAGAMENTOS", "", ""],
            rows=[
                ["", "", "", "", ""],
                ["AP", "NE", "PROCESSO - PBDOC", "CREDOR", "HISTORICO"],
                ["10001", "20001", "ORG-OFN-2026/00001", "EMPRESA EXEMPLO A LTDA", "Prestação de Serviços"],
                ["10002", "20002", "ORG-PRC-2026/00002", "EMPRESA EXEMPLO B LTDA", "Aquisição de Materiais"],
                ["", "", '"AP: 0000 " - "NE: 0000 " - "Processo: " - "Credor:" - Historico "', "", ""],
            ],
        )
        res = extrair_processos_de_bytes("controle_pagamentos.xlsx", xlsx_bytes)
        self.assertTrue(res.estruturado)
        self.assertEqual(len(res.itens), 2)
        self.assertEqual(res.itens[0].ap, "10001")
        self.assertEqual(res.itens[0].ne, "20001")
        self.assertEqual(res.itens[0].numero, "ORG-OFN-2026/00001")
        self.assertEqual(
            res.itens[0].nome_arquivo,
            "AP 10001 - NE 20001 - Processo ORG-OFN-2026-00001 - Credor EMPRESA EXEMPLO A LTDA - Prestação de Serviços.pdf",
        )
        self.assertEqual(
            res.itens[1].nome_arquivo,
            "AP 10002 - NE 20002 - Processo ORG-PRC-2026-00002 - Credor EMPRESA EXEMPLO B LTDA - Aquisição de Materiais.pdf",
        )

        # Verifica se a planilha modelo também é lida como estruturada
        modelo = gerar_planilha_modelo_bytes()
        res_mod = extrair_processos_de_bytes("modelo.xlsx", modelo)
        self.assertTrue(res_mod.estruturado)
        self.assertEqual(len(res_mod.itens), 2)


class TestOrganizerAndReports(unittest.TestCase):
    def test_organizar_com_metadados_e_ignorar_auxiliares(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proc_dir = base / "SEAD-PRC-2024_00123"
            proc_dir.mkdir()
            pdf = proc_dir / "SEAD-PRC-2024_00123_completo.pdf"
            pdf.write_bytes(b"%PDF-1.4 mock content")
            (base / "debug_page.html").write_text("<html>debug</html>", encoding="utf-8")

            item = ProcessoItem(
                numero="SEAD-PRC-2024/00123",
                status="concluido",
                orgao="SEAD",
                tipo="Processo Administrativo",
                assunto="Pregão Eletrônico para aquisição de equipamentos",
                data_processo="15/03/2024",
                arquivo=str(pdf),
                tamanho_bytes=2048,
            )
            salvar_metadados_processo(proc_dir, item)

            # Gera relatório CSV, JSON e XLSX
            job = BatchJob(job_id="teste_01", criado_em="2026-11-27T14:00:00", itens=[item])
            csv_path, json_path, xlsx_path = gerar_relatorios_lote(job, base)
            self.assertTrue(csv_path.exists())
            self.assertTrue(json_path.exists())
            self.assertTrue(xlsx_path.exists())
            self.assertIn("SEAD-PRC-2024/00123", csv_path.read_text(encoding="utf-8-sig"))

            # Organiza por tipo (deve classificar como Licitação pelo assunto!)
            org = ProcessoOrganizer(base_dir=base, criterio="tipo")
            res = org.organizar_tudo()
            self.assertEqual(res["movidos"], 1)
            self.assertEqual(res["erros"], 0)
            esperado = base / "organizados" / "Licitação" / "SEAD-PRC-2024_00123" / pdf.name
            self.assertTrue(esperado.exists())
            # debug_page.html e relatórios não devem ter sido movidos
            self.assertTrue((base / "debug_page.html").exists())
            self.assertTrue(csv_path.exists())


class TestWebServerAPI(unittest.TestCase):
    def _invoke(self, handler_cls, method: str, path: str, body: dict | None = None) -> tuple[int, dict, bytes]:
        raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
        req_lines = [f"{method} {path} HTTP/1.1", "Host: localhost"]
        if body is not None:
            req_lines.append("Content-Type: application/json")
            req_lines.append(f"Content-Length: {len(raw_body)}")
        req_bytes = ("\r\n".join(req_lines) + "\r\n\r\n").encode("utf-8") + raw_body

        rfile = io.BytesIO(req_bytes)
        wfile = io.BytesIO()

        class DummySock:
            def makefile(self, mode, *args, **kwargs):
                return rfile if "r" in mode else wfile

            def sendall(self, data):
                wfile.write(data)

        handler_cls(DummySock(), ("127.0.0.1", 0), None)
        raw_resp = wfile.getvalue()
        head, _, payload = raw_resp.partition(b"\r\n\r\n")
        head_lines = head.decode("utf-8", errors="replace").split("\r\n")
        status_code = int(head_lines[0].split(" ")[1])
        headers = {}
        for line in head_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        return status_code, headers, payload

    def test_endpoints_basicos(self) -> None:
        from pbd_organizer.web.server import AppRuntime, make_handler

        runtime = AppRuntime()
        handler_cls = make_handler(runtime)

        # GET /
        status, _, payload = self._invoke(handler_cls, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("PBdoc Batch Downloader", payload.decode("utf-8"))

        # GET /api/status
        status, _, payload = self._invoke(handler_cls, "GET", "/api/status")
        self.assertEqual(status, 200)
        data = json.loads(payload.decode("utf-8"))
        self.assertIn("session", data)
        self.assertIn("running", data)

        # GET /api/template.xlsx
        status, headers, payload = self._invoke(handler_cls, "GET", "/api/template.xlsx")
        self.assertEqual(status, 200)
        self.assertTrue(payload.startswith(b"PK"))

        # POST /api/parse
        status, _, payload = self._invoke(
            handler_cls,
            "POST",
            "/api/parse",
            {"texto": "SEAD-PRC-2024/00123\nSEAD-PRC-2024/00123"},
        )
        self.assertEqual(status, 200)
        parsed = json.loads(payload.decode("utf-8"))
        self.assertEqual(parsed["total_validos"], 1)
        self.assertEqual(parsed["duplicados"], 1)


class TestPDFCompressor(unittest.TestCase):
    def test_comprimir_pdf_preservando_fundo_branco_e_logo_transparente(self) -> None:
        import pymupdf as fitz
        from PIL import Image
        from pbd_organizer.compressor import comprimir_pdf_ate_limite

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "grande_com_logo.pdf"
            doc = fitz.open()
            page = doc.new_page(width=595, height=842)

            # 1. Fundo branco com texto + logo PNG transparente (RGBA -> SMask no PDF)
            page.insert_text((50, 60), "OFICIO PBDOC TESTE", fontsize=16)
            logo = Image.new("RGBA", (140, 140), (0, 0, 0, 0))
            for y in range(20, 120):
                for x in range(20, 120):
                    logo.putpixel((x, y), (200, 30, 30, 255))
            logo_buf = io.BytesIO()
            logo.save(logo_buf, format="PNG")
            page.insert_image(fitz.Rect(420, 20, 540, 140), stream=logo_buf.getvalue())

            # 2. Foto grande opaca em alta resolução (simulando anexo escaneado pesado)
            foto = Image.new("RGB", (2000, 2000))
            px = foto.load()
            for y in range(0, 2000, 2):
                for x in range(0, 2000, 2):
                    val = (x * 7 + y * 13) % 256
                    px[x, y] = (val, (val + 80) % 256, (val + 160) % 256)
            foto_buf = io.BytesIO()
            foto.save(foto_buf, format="PNG")
            page.insert_image(fitz.Rect(50, 200, 545, 780), stream=foto_buf.getvalue())

            doc.save(str(pdf_path))
            doc.close()

            orig_size = pdf_path.stat().st_size
            self.assertGreater(orig_size, 80_000)

            res = comprimir_pdf_ate_limite(pdf_path, max_mb=0.12, somente_se_maior=True)
            self.assertTrue(res.comprimido)
            self.assertLess(res.tamanho_final, orig_size)

            # Renderiza a página comprimida e garante que:
            # - canto superior esquerdo (fundo) continua BRANCO (não ficou preto!)
            # - centro do logo vermelho continua VERMELHO (logo não sumiu!)
            check_doc = fitz.open(str(pdf_path))
            self.assertEqual(len(check_doc), 1)
            pix = check_doc[0].get_pixmap(dpi=72, alpha=False)
            check_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            check_doc.close()

            bg_r, bg_g, bg_b = check_img.getpixel((10, 10))
            self.assertGreater(bg_r, 240)
            self.assertGreater(bg_g, 240)
            self.assertGreater(bg_b, 240)

            logo_r, logo_g, logo_b = check_img.getpixel((480, 80))
            self.assertGreater(logo_r, 150)
            self.assertLess(logo_g, 80)


if __name__ == "__main__":
    unittest.main()
