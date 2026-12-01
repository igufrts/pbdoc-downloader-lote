"""CLI principal do PBdoc Batch Downloader & Organizer."""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

from .batch_parser import extrair_processos_de_arquivo, extrair_processos_de_texto
from .compressor import comprimir_pasta_pdfs
from .config import config, get_download_dir
from .downloader import PBDocDownloader
from .organizer import ProcessoOrganizer
from .state import BatchJob, ProcessoItem
from .web.server import run_web_server


def cmd_web(args: argparse.Namespace) -> None:
    """Inicia a interface Web local."""
    run_web_server(host=args.host, port=args.port, open_browser=not args.no_browser)


def cmd_login(args: argparse.Namespace) -> None:
    """Autentica no PBdoc (manual ou automático) e salva a sessão localmente."""

    async def run() -> int:
        headless = args.modo == "auto" and not args.visible
        async with PBDocDownloader(headless=headless) as dl:
            if args.modo == "manual":
                ok = await dl.login_manual(timeout_seconds=args.timeout)
            else:
                ok = await dl.login()
            return 0 if ok else 1

    sys.exit(asyncio.run(run()))


def cmd_lote(args: argparse.Namespace) -> None:
    """Baixa o PDF completo de uma lista ou planilha estruturada (.txt, .csv, .xlsx)."""
    itens: list[ProcessoItem] = []
    estruturado = False

    if args.arquivo:
        res = extrair_processos_de_arquivo(args.arquivo)
        estruturado = res.estruturado
        for row in res.itens:
            itens.append(
                ProcessoItem(
                    numero=row.numero,
                    ap=row.ap,
                    ne=row.ne,
                    credor=row.credor,
                    historico=row.historico,
                    nome_arquivo=row.nome_arquivo,
                )
            )
        tipo_txt = "planilha estruturada" if res.estruturado else "lista simples"
        print(
            f"📄 Arquivo lido ({tipo_txt}): {len(res.itens)} válido(s), "
            f"{res.duplicados} duplicado(s), {len(res.ignorados)} ignorado(s)."
        )

    if args.processos:
        res_cli = extrair_processos_de_texto("\n".join(args.processos))
        existentes = {i.numero for i in itens}
        for p in res_cli.processos:
            if p not in existentes:
                itens.append(ProcessoItem(numero=p))
                existentes.add(p)

    if not itens:
        print("❌ Nenhum número de processo válido informado.")
        sys.exit(1)

    pasta_unica = bool(args.pasta_unica or estruturado)
    job = BatchJob(
        job_id=datetime.now().strftime("%Y%m%d_%H%M%S"),
        criado_em=datetime.now().isoformat(timespec="seconds"),
        itens=itens,
        pasta_unica=pasta_unica,
    )

    async def run() -> int:
        headless = not args.visible
        async with PBDocDownloader(headless=headless) as dl:
            if args.delay is not None:
                dl.delay = args.delay
            await dl.executar_lote(
                job=job,
                pular_existentes=not args.forcar,
                organizar_por=args.organizar or None,
                pasta_unica=pasta_unica,
                comprimir_max_mb=args.comprimir_mb,
                permitir_manual=args.visible,
            )

        resumo = job.resumo()
        counts = resumo["counts"]
        print("\n" + "=" * 54)
        print("RESUMO DO LOTE")
        print("=" * 54)
        print(f"Status final : {resumo['status']}")
        print(f"Total        : {resumo['total']}")
        print(f"Concluídos   : {counts['concluido']}")
        print(f"Pulados      : {counts['pulado']}")
        print(f"Erros        : {counts['erro']}")
        if resumo["relatorio_xlsx"]:
            print(f"Planilha XLSX: {resumo['relatorio_xlsx']}")
        if resumo["relatorio_csv"]:
            print(f"Relatório CSV: {resumo['relatorio_csv']}")
        return 0 if counts["erro"] == 0 and resumo["status"] == "concluido" else 1

    sys.exit(asyncio.run(run()))


def cmd_comprimir(args: argparse.Namespace) -> None:
    """Comprime PDFs já baixados que ultrapassem o limite em MB."""
    pasta = args.pasta or get_download_dir()
    print(f"🗜️  Comprimindo PDFs em {pasta} acima de {args.max_mb:.1f} MB...")
    res = comprimir_pasta_pdfs(
        pasta,
        max_mb=args.max_mb,
        somente_se_maior=not args.todos,
    )
    econ_mb = res["bytes_economizados"] / (1024 * 1024)
    print(
        f"✅ Analisados: {res['analisados']} | Comprimidos: {res['comprimidos']} | "
        f"Economizados: {econ_mb:.2f} MB"
    )


def cmd_organizar(args: argparse.Namespace) -> None:
    """Organiza arquivos já baixados em pastas padronizadas."""
    criterio = args.criterio or config["pbd"].get("organizar_por", "orgao")
    organizer = ProcessoOrganizer(criterio=criterio)
    print(f"🗂️  Organizando em {organizer.base_dir} (critério: {organizer.criterio})")
    resultado = organizer.organizar_tudo()
    print(f"✅ Concluído: {resultado['movidos']} arquivo(s) movidos, {resultado['erros']} erro(s)")


def cmd_debug(args: argparse.Namespace) -> None:
    """Abre o navegador visível com a sessão carregada para inspecionar o PBdoc."""

    async def run() -> None:
        async with PBDocDownloader(headless=False) as dl:
            ok = await dl.garantir_autenticado(permitir_manual=True)
            if ok:
                print("✅ Autenticado. Browser aberto para inspeção (F12).")
            else:
                print("⚠️  Não autenticado automaticamente; navegue manualmente no browser.")
            print("   Pressione Enter aqui quando quiser fechar...")
            input()

    asyncio.run(run())


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="pbd_organizer",
        description="PBdoc Batch Downloader — Download em lote de PDFs completos e organização de processos",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Exemplos:
  python -m pbd_organizer web                           # Abre a interface Web local (recomendado)
  python -m pbd_organizer login --modo manual           # Faz login no navegador e salva a sessão
  python -m pbd_organizer lote -a lista.xlsx            # Baixa PDFs completos de uma planilha
  python -m pbd_organizer lote SEAD-PRC-2024/00123      # Baixa um ou mais processos direto
  python -m pbd_organizer organizar --criterio orgao    # Organiza PDFs já baixados
        """,
    )
    subparsers = parser.add_subparsers(dest="comando", required=True)

    # Web UI
    p_web = subparsers.add_parser("web", help="Inicia a interface Web local")
    p_web.add_argument("--host", default=None, help="Host de escuta (padrão: 127.0.0.1)")
    p_web.add_argument("--port", type=int, default=None, help="Porta HTTP (padrão: 8765)")
    p_web.add_argument("--no-browser", action="store_true", help="Não abrir navegador automaticamente")
    p_web.set_defaults(func=cmd_web)

    # Login
    p_login = subparsers.add_parser("login", help="Autentica no PBdoc e salva a sessão")
    p_login.add_argument("--modo", choices=["manual", "auto"], default="manual", help="Modo de login")
    p_login.add_argument("--visible", action="store_true", help="Mostra navegador no login automático")
    p_login.add_argument("--timeout", type=int, default=300, help="Tempo limite do login manual (s)")
    p_login.set_defaults(func=cmd_login)

    # Download em lote
    p_lote = subparsers.add_parser("lote", help="Baixa PDF completo de vários processos")
    p_lote.add_argument("processos", nargs="*", help="Números/siglas de processos")
    p_lote.add_argument("-a", "--arquivo", type=Path, help="Arquivo .txt, .csv ou .xlsx com a lista")
    p_lote.add_argument("--visible", action="store_true", help="Mostra navegador durante execução")
    p_lote.add_argument("--forcar", action="store_true", help="Rebaixa mesmo se o PDF já existir")
    p_lote.add_argument("--pasta-unica", action="store_true", help="Salva todos os PDFs juntos na mesma pasta")
    p_lote.add_argument(
        "--comprimir-mb",
        type=float,
        default=10.0,
        help="Comprime automaticamente PDFs acima deste limite em MB (0 = desativado, padrão: 10)",
    )
    p_lote.add_argument(
        "--organizar",
        choices=["orgao", "tipo", "data", "numero"],
        help="Organiza automaticamente após o download",
    )
    p_lote.add_argument("--delay", type=float, default=None, help="Intervalo entre processos (segundos)")
    p_lote.set_defaults(func=cmd_lote)

    # Comprimir
    p_comp = subparsers.add_parser("comprimir", help="Comprime PDFs já baixados até o limite em MB")
    p_comp.add_argument("--max-mb", type=float, default=10.0, help="Limite máximo por arquivo em MB (padrão: 10)")
    p_comp.add_argument("--todos", action="store_true", help="Comprime mesmo arquivos já menores que o limite")
    p_comp.add_argument("--pasta", type=Path, default=None, help="Pasta com PDFs (padrão: downloads/)")
    p_comp.set_defaults(func=cmd_comprimir)

    # Organizar
    p_org = subparsers.add_parser("organizar", help="Organiza arquivos já baixados")
    p_org.add_argument("--criterio", choices=["orgao", "tipo", "data", "numero"], help="Critério de organização")
    p_org.set_defaults(func=cmd_organizar)

    # Debug
    p_dbg = subparsers.add_parser("debug", help="Abre browser visível para inspecionar interface")
    p_dbg.set_defaults(func=cmd_debug)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
