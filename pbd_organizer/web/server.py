"""Servidor Web local (stdlib ThreadingHTTPServer + SSE) para o Organizador PBdoc."""
from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import os
import queue
import threading
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from ..batch_parser import (
    DEFAULT_FILENAME_TEMPLATE,
    extrair_processos_de_bytes,
    extrair_processos_de_texto,
    montar_nome_arquivo,
)
from ..compressor import comprimir_pasta_pdfs
from ..config import config, get_download_dir, get_session_file, load_config, save_config
from ..downloader import PBDocDownloader
from ..organizer import ProcessoOrganizer
from ..state import BatchJob, ProcessoItem, gerar_planilha_modelo_bytes

STATIC_DIR = Path(__file__).resolve().parent / "static"


class AppRuntime:
    """Mantém o estado em memória do lote ativo, logs e assinantes SSE."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.current_job: Optional[BatchJob] = None
        self.logs: list[dict[str, str]] = []
        self._subscribers: list[queue.Queue[str]] = []
        self._worker_thread: Optional[threading.Thread] = None
        self._auth_thread: Optional[threading.Thread] = None
        self._cancel_event: Optional[asyncio.Event] = None
        self._worker_loop: Optional[asyncio.AbstractEventLoop] = None
        self.auth_busy: bool = False
        self.auth_mode: str = ""
        self.auth_message: str = ""
        self._auth_loop: Optional[asyncio.AbstractEventLoop] = None
        self._auth_confirm_event: Optional[asyncio.Event] = None
        self._auth_cancel_event: Optional[asyncio.Event] = None

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _broadcast(self, event: str, payload: dict[str, Any]) -> None:
        msg = f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        with self._lock:
            dead: list[queue.Queue[str]] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._subscribers.remove(q)

    def add_log(self, level: str, message: str) -> None:
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "message": message,
        }
        with self._lock:
            self.logs.append(entry)
            if len(self.logs) > 400:
                self.logs = self.logs[-400:]
        self._broadcast("log", entry)

    def publish_job(self, job: BatchJob) -> None:
        with self._lock:
            self.current_job = job
            data = job.resumo()
        self._broadcast("job_update", data)

    def session_info(self) -> dict[str, Any]:
        sess = get_session_file()
        exists = sess.exists()
        updated = ""
        if exists:
            updated = datetime.fromtimestamp(sess.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
        creds = config.get("credentials", {})
        return {
            "has_session": exists,
            "session_updated": updated,
            "has_env_credentials": bool(creds.get("username") and creds.get("password")),
            "auth_busy": self.auth_busy,
            "auth_mode": self.auth_mode,
            "auth_message": self.auth_message,
        }

    def publish_session(self) -> None:
        self._broadcast("session_update", self.session_info())

    def is_job_running(self) -> bool:
        return self._worker_thread is not None and self._worker_thread.is_alive()

    def start_batch(
        self,
        processos: list[str],
        itens_estruturados: Optional[list[dict[str, Any]]] = None,
        pular_existentes: bool = True,
        organizar_por: str = "",
        pasta_unica: bool = False,
        comprimir_max_mb: float = 0.0,
        headless: bool = True,
        delay: Optional[float] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        reusar_job: Optional[BatchJob] = None,
    ) -> BatchJob:
        if self.is_job_running():
            raise RuntimeError("Já existe um download em lote em andamento.")

        if reusar_job is not None:
            job = reusar_job
            pasta_unica = job.pasta_unica
            for item in job.itens:
                if item.status == "erro":
                    item.status = "pendente"
                    item.erro = ""
            job.status = "aguardando"
            job.mensagem = "Reprocessando itens com erro..."
        else:
            job_id = datetime.now().strftime("%Y%m%d_%H%M%S")
            if itens_estruturados:
                job_itens = [
                    ProcessoItem(
                        numero=str(it.get("numero", "")).strip(),
                        ap=str(it.get("ap", "")).strip(),
                        ne=str(it.get("ne", "")).strip(),
                        credor=str(it.get("credor", "")).strip(),
                        historico=str(it.get("historico", "")).strip(),
                        nome_arquivo=str(it.get("nome_arquivo", "")).strip(),
                    )
                    for it in itens_estruturados
                    if str(it.get("numero", "")).strip()
                ]
            else:
                job_itens = [ProcessoItem(numero=n) for n in processos]

            job = BatchJob(
                job_id=job_id,
                criado_em=datetime.now().isoformat(timespec="seconds"),
                itens=job_itens,
                pasta_saida=str(get_download_dir()),
                organizar_por=organizar_por,
                pasta_unica=pasta_unica,
            )

        self.publish_job(job)

        def runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            cancel_evt = asyncio.Event()
            with self._lock:
                self._worker_loop = loop
                self._cancel_event = cancel_evt

            async def run_async() -> None:
                cfg_copy = load_config()
                if delay is not None:
                    cfg_copy["pbd"]["download"]["delay_between_requests"] = float(delay)
                try:
                    async with PBDocDownloader(
                        headless=headless,
                        cfg=cfg_copy,
                        on_log=self.add_log,
                    ) as dl:
                        await dl.executar_lote(
                            job=job,
                            pular_existentes=pular_existentes,
                            organizar_por=organizar_por or None,
                            pasta_unica=pasta_unica,
                            comprimir_max_mb=comprimir_max_mb,
                            username=username,
                            password=password,
                            permitir_manual=not headless,
                            cancel_event=cancel_evt,
                            on_update=self.publish_job,
                        )
                except Exception as e:
                    job.status = "erro"
                    job.mensagem = f"Erro inesperado: {e}"
                    self.add_log("error", job.mensagem)
                    self.publish_job(job)
                finally:
                    self.publish_session()

            try:
                loop.run_until_complete(run_async())
            finally:
                with self._lock:
                    self._worker_loop = None
                    self._cancel_event = None
                loop.close()

        self._worker_thread = threading.Thread(target=runner, daemon=True)
        self._worker_thread.start()
        return job

    def cancel_batch(self) -> bool:
        with self._lock:
            loop = self._worker_loop
            evt = self._cancel_event
        if loop and evt:
            loop.call_soon_threadsafe(evt.set)
            self.add_log("warning", "Solicitação de cancelamento enviada...")
            return True
        return False

    def start_auth(self, mode: str, username: str = "", password: str = "") -> None:
        if self.auth_busy or self.is_job_running():
            raise RuntimeError("Aguarde a operação atual finalizar.")

        self.auth_busy = True
        self.auth_mode = mode
        self.auth_message = (
            "Abrindo navegador para login manual..." if mode == "manual" else "Autenticando no PBdoc..."
        )
        self.publish_session()

        def on_auth_log(level: str, msg: str) -> None:
            self.auth_message = msg
            self.add_log(level, msg)
            self.publish_session()

        def runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            confirm_evt = asyncio.Event()
            cancel_evt = asyncio.Event()
            with self._lock:
                self._auth_loop = loop
                self._auth_confirm_event = confirm_evt
                self._auth_cancel_event = cancel_evt

            async def run_async() -> None:
                try:
                    headless = mode == "auto"
                    async with PBDocDownloader(headless=headless, on_log=on_auth_log) as dl:
                        if mode == "manual":
                            await dl.login_manual(
                                timeout_seconds=300,
                                confirm_event=confirm_evt,
                                cancel_event=cancel_evt,
                            )
                        else:
                            await dl.login(username=username or None, password=password or None)
                except Exception as e:
                    on_auth_log("error", f"Erro na autenticação: {e}")
                finally:
                    with self._lock:
                        self._auth_loop = None
                        self._auth_confirm_event = None
                        self._auth_cancel_event = None
                    self.auth_busy = False
                    self.auth_mode = ""
                    self.publish_session()

            try:
                loop.run_until_complete(run_async())
            finally:
                loop.close()

        self._auth_thread = threading.Thread(target=runner, daemon=True)
        self._auth_thread.start()

    def confirm_manual_auth(self) -> bool:
        with self._lock:
            loop = self._auth_loop
            evt = self._auth_confirm_event
        if loop and evt:
            loop.call_soon_threadsafe(evt.set)
            return True
        return False

    def cancel_auth(self) -> bool:
        with self._lock:
            loop = self._auth_loop
            evt = self._auth_cancel_event
        if loop and evt:
            loop.call_soon_threadsafe(evt.set)
            return True
        return False


def make_handler(runtime: AppRuntime):
    class PBDocRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            # Silencia log ruidoso por requisição no console
            return

        def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)
            self.close_connection = True

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            body = self.rfile.read(length)
            return json.loads(body.decode("utf-8"))

        def _serve_file(self, path: Path) -> None:
            if not path.exists() or not path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "Arquivo não encontrado")
                return
            mime, _ = mimetypes.guess_type(str(path))
            content = path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "/index.html":
                return self._serve_file(STATIC_DIR / "index.html")

            if path.startswith("/static/"):
                rel = path[len("/static/") :]
                safe = (STATIC_DIR / rel).resolve()
                if not str(safe).startswith(str(STATIC_DIR.resolve())):
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return
                return self._serve_file(safe)

            if path == "/api/status":
                return self._send_json(
                    {
                        "session": runtime.session_info(),
                        "job": runtime.current_job.resumo() if runtime.current_job else None,
                        "running": runtime.is_job_running(),
                        "logs": runtime.logs[-100:],
                        "download_dir": str(get_download_dir()),
                    }
                )

            if path == "/api/config":
                cfg_safe = load_config()
                cfg_safe["credentials"] = {}
                return self._send_json(cfg_safe)

            if path == "/api/reports/latest.csv":
                job = runtime.current_job
                if not job or not job.relatorio_csv or not Path(job.relatorio_csv).exists():
                    return self._send_json({"erro": "Nenhum relatório gerado ainda."}, HTTPStatus.NOT_FOUND)
                p = Path(job.relatorio_csv)
                content = p.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{p.name}"')
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(content)
                self.close_connection = True
                return

            if path == "/api/reports/latest.xlsx":
                job = runtime.current_job
                if not job or not job.relatorio_xlsx or not Path(job.relatorio_xlsx).exists():
                    return self._send_json({"erro": "Nenhuma planilha gerada ainda."}, HTTPStatus.NOT_FOUND)
                p = Path(job.relatorio_xlsx)
                content = p.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header(
                    "Content-Type",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
                self.send_header("Content-Disposition", f'attachment; filename="{p.name}"')
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(content)
                self.close_connection = True
                return

            if path == "/api/template.xlsx":
                content = gerar_planilha_modelo_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header(
                    "Content-Type",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
                self.send_header("Content-Disposition", 'attachment; filename="modelo_controle_pagamentos.xlsx"')
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(content)
                self.close_connection = True
                return

            if path == "/api/events":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                q = runtime.subscribe()
                try:
                    # Envia ping inicial
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=15)
                            self.wfile.write(msg.encode("utf-8"))
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keep-alive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    runtime.unsubscribe(q)
                return

            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            try:
                body = self._read_json()
            except Exception as e:
                return self._send_json({"erro": f"JSON inválido: {e}"}, HTTPStatus.BAD_REQUEST)

            if path == "/api/parse":
                try:
                    template = str(body.get("template") or DEFAULT_FILENAME_TEMPLATE)
                    if body.get("file_base64") and body.get("filename"):
                        raw_bytes = base64.b64decode(body["file_base64"])
                        res = extrair_processos_de_bytes(body["filename"], raw_bytes, template=template)
                    elif body.get("itens"):
                        # Reaplica template nos itens já importados da planilha
                        atualizados = []
                        for it in body["itens"]:
                            num = str(it.get("numero", "")).strip()
                            if not num:
                                continue
                            nome = montar_nome_arquivo(
                                processo=num,
                                ap=str(it.get("ap", "")),
                                ne=str(it.get("ne", "")),
                                credor=str(it.get("credor", "")),
                                historico=str(it.get("historico", "")),
                                template=template,
                            )
                            atualizados.append({**it, "nome_arquivo": nome})
                        return self._send_json(
                            {
                                "processos": [x["numero"] for x in atualizados],
                                "itens": atualizados,
                                "estruturado": True,
                                "total_validos": len(atualizados),
                                "duplicados": 0,
                                "ignorados": [],
                                "total_ignorados": 0,
                                "total_linhas": len(atualizados),
                            }
                        )
                    else:
                        res = extrair_processos_de_texto(body.get("texto", ""))
                    return self._send_json(res.to_dict())
                except Exception as e:
                    return self._send_json({"erro": f"Erro ao ler lista: {e}"}, HTTPStatus.BAD_REQUEST)

            if path == "/api/auth/manual":
                try:
                    runtime.start_auth("manual")
                    return self._send_json({"ok": True, "mensagem": "Navegador aberto para login manual."})
                except Exception as e:
                    return self._send_json({"erro": str(e)}, HTTPStatus.CONFLICT)

            if path == "/api/auth/auto":
                try:
                    runtime.start_auth(
                        "auto",
                        username=body.get("username", ""),
                        password=body.get("password", ""),
                    )
                    return self._send_json({"ok": True, "mensagem": "Iniciando login automático..."})
                except Exception as e:
                    return self._send_json({"erro": str(e)}, HTTPStatus.CONFLICT)

            if path == "/api/auth/confirm":
                ok = runtime.confirm_manual_auth()
                return self._send_json({"ok": ok})

            if path == "/api/auth/cancel":
                ok = runtime.cancel_auth()
                return self._send_json({"ok": ok})

            if path == "/api/auth/clear":
                sess = get_session_file()
                if sess.exists():
                    sess.unlink(missing_ok=True)
                runtime.add_log("info", "Sessão local removida.")
                runtime.publish_session()
                return self._send_json({"ok": True, "session": runtime.session_info()})

            if path == "/api/jobs/start":
                processos = body.get("processos") or []
                itens_est = body.get("itens") or None
                if (not isinstance(processos, list) or not processos) and not itens_est:
                    return self._send_json({"erro": "Informe ao menos um processo."}, HTTPStatus.BAD_REQUEST)
                try:
                    job = runtime.start_batch(
                        processos=[str(p).strip() for p in processos if str(p).strip()],
                        itens_estruturados=itens_est if isinstance(itens_est, list) and itens_est else None,
                        pular_existentes=bool(body.get("pular_existentes", True)),
                        organizar_por=str(body.get("organizar_por", "") or ""),
                        pasta_unica=bool(body.get("pasta_unica", False)),
                        comprimir_max_mb=float(body.get("comprimir_max_mb", 0) or 0),
                        headless=bool(body.get("headless", True)),
                        delay=body.get("delay"),
                        username=body.get("username") or None,
                        password=body.get("password") or None,
                    )
                    return self._send_json({"ok": True, "job": job.resumo()})
                except Exception as e:
                    return self._send_json({"erro": str(e)}, HTTPStatus.CONFLICT)

            if path == "/api/jobs/retry-errors":
                if not runtime.current_job:
                    return self._send_json({"erro": "Nenhum lote carregado."}, HTTPStatus.BAD_REQUEST)
                erros = [i for i in runtime.current_job.itens if i.status == "erro"]
                if not erros:
                    return self._send_json({"erro": "Não há processos com erro para reprocessar."}, HTTPStatus.BAD_REQUEST)
                try:
                    job = runtime.start_batch(
                        processos=[],
                        pular_existentes=True,
                        organizar_por=runtime.current_job.organizar_por,
                        headless=bool(body.get("headless", True)),
                        reusar_job=runtime.current_job,
                    )
                    return self._send_json({"ok": True, "job": job.resumo()})
                except Exception as e:
                    return self._send_json({"erro": str(e)}, HTTPStatus.CONFLICT)

            if path == "/api/jobs/cancel":
                ok = runtime.cancel_batch()
                return self._send_json({"ok": ok})

            if path == "/api/organize":
                criterio = body.get("criterio") or config["pbd"].get("organizar_por", "orgao")
                org = ProcessoOrganizer(criterio=criterio)
                res = org.organizar_tudo()
                runtime.add_log(
                    "success",
                    f"Organização ({criterio}): {res['movidos']} arquivo(s) movidos, {res['erros']} erro(s).",
                )
                return self._send_json(res)

            if path == "/api/compress":
                max_mb = float(body.get("max_mb", 10.0) or 10.0)
                somente_maiores = bool(body.get("somente_se_maior", True))
                res = comprimir_pasta_pdfs(
                    get_download_dir(),
                    max_mb=max_mb,
                    somente_se_maior=somente_maiores,
                    on_log=runtime.add_log,
                )
                econ_mb = round(res["bytes_economizados"] / (1024 * 1024), 2)
                runtime.add_log(
                    "success",
                    f"Compressão concluída: {res['comprimidos']}/{res['analisados']} comprimido(s), "
                    f"{econ_mb} MB economizados.",
                )
                return self._send_json(res)

            if path == "/api/open-folder":
                pasta = get_download_dir()
                pasta.mkdir(parents=True, exist_ok=True)
                try:
                    if os.name == "nt":
                        os.startfile(str(pasta))  # type: ignore[attr-defined]
                    return self._send_json({"ok": True, "path": str(pasta)})
                except Exception as e:
                    return self._send_json({"erro": str(e)}, HTTPStatus.INTERNAL_SERVER_ERROR)

            if path == "/api/config":
                try:
                    saved = save_config(body)
                    saved_safe = dict(saved)
                    saved_safe["credentials"] = {}
                    runtime.add_log("success", "Configurações salvas em config.json.")
                    return self._send_json({"ok": True, "config": saved_safe})
                except Exception as e:
                    return self._send_json({"erro": str(e)}, HTTPStatus.BAD_REQUEST)

            self.send_error(HTTPStatus.NOT_FOUND)

    return PBDocRequestHandler


def create_server(host: str = "127.0.0.1", port: int = 8765) -> tuple[ThreadingHTTPServer, AppRuntime]:
    runtime = AppRuntime()
    handler_cls = make_handler(runtime)
    server = ThreadingHTTPServer((host, port), handler_cls)
    return server, runtime


def run_web_server(host: Optional[str] = None, port: Optional[int] = None, open_browser: bool = True) -> None:
    web_cfg = config.get("web", {})
    bind_host = host or web_cfg.get("host", "127.0.0.1")
    bind_port = int(port or web_cfg.get("port", 8765))

    server, _ = create_server(bind_host, bind_port)
    url = f"http://{bind_host}:{bind_port}"
    print(f"🌐 PBdoc Downloader Web rodando em: {url}")
    print("   Pressione Ctrl+C para encerrar.")

    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n👋 Encerrando servidor...")
    finally:
        server.server_close()
