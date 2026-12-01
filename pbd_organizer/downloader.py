"""Motor de autenticação, navegação e download em lote do PBdoc (SIGA-Doc)."""
from __future__ import annotations

import asyncio
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote, urljoin

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from .compressor import comprimir_pdf_ate_limite
from .config import config, get_download_dir, get_session_file
from .state import (
    BatchJob,
    ProcessoItem,
    gerar_relatorios_lote,
    salvar_metadados_processo,
    sanitize_filename,
)

LogCallback = Callable[[str, str], None]  # (level, message)
UpdateCallback = Callable[[BatchJob], None]


class PBDocDownloader:
    """Gerencia sessão híbrida e download de PDFs completos de processos do PBdoc."""

    def __init__(
        self,
        headless: Optional[bool] = None,
        download_dir: Optional[Path] = None,
        session_file: Optional[Path] = None,
        cfg: Optional[dict[str, Any]] = None,
        on_log: Optional[LogCallback] = None,
    ):
        self.cfg = cfg or config
        dl_cfg = self.cfg["pbd"]["download"]
        self.headless = dl_cfg["headless"] if headless is None else headless
        self.timeout = int(dl_cfg.get("timeout", 45000))
        self.pdf_timeout = int(dl_cfg.get("pdf_timeout", 90000))
        self.max_retries = max(1, int(dl_cfg.get("max_retries", 3)))
        self.delay = float(dl_cfg.get("delay_between_requests", 1.5))

        self.download_dir = Path(download_dir) if download_dir else get_download_dir(self.cfg)
        self.download_dir.mkdir(parents=True, exist_ok=True)

        self.session_file = Path(session_file) if session_file else get_session_file(self.cfg)
        self.session_file.parent.mkdir(parents=True, exist_ok=True)

        self.on_log = on_log
        self.playwright: Optional[Playwright] = None
        self.browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None

    def _log(self, msg: str, level: str = "info") -> None:
        if self.on_log:
            self.on_log(level, msg)
        else:
            print(msg)

    async def __aenter__(self) -> PBDocDownloader:
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.close()

    async def start(self, load_session: bool = True) -> None:
        """Inicia o Chromium via Playwright, carregando sessão salva se existir."""
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(headless=self.headless)

        context_kwargs: dict[str, Any] = {
            "accept_downloads": True,
            "viewport": {"width": 1366, "height": 820},
        }
        if load_session and self.session_file.exists():
            context_kwargs["storage_state"] = str(self.session_file)
            self._log(f"Sessão anterior carregada de {self.session_file.name}")

        self.context = await self.browser.new_context(**context_kwargs)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(self.timeout)

    async def close(self) -> None:
        """Encerra browser e Playwright com segurança."""
        try:
            if self.context:
                await self.context.close()
        except Exception:
            pass
        try:
            if self.browser:
                await self.browser.close()
        except Exception:
            pass
        try:
            if self.playwright:
                await self.playwright.stop()
        except Exception:
            pass
        self.context = None
        self.browser = None
        self.page = None
        self.playwright = None

    async def salvar_sessao(self) -> Path:
        """Salva cookies e localStorage da sessão autenticada."""
        assert self.context is not None
        self.session_file.parent.mkdir(parents=True, exist_ok=True)
        await self.context.storage_state(path=str(self.session_file))
        self._log("Sessão do PBdoc salva localmente com sucesso.", "success")
        return self.session_file

    async def _esta_na_tela_de_login(self) -> bool:
        """Detecta se a página atual é a tela de autenticação."""
        assert self.page is not None
        url = self.page.url.lower()
        if any(k in url for k in ("login", "autenticacao", "auth", "sso", "keycloak")):
            return True
        try:
            pwd_count = await self.page.locator("input[type='password']").count()
            if pwd_count > 0:
                visible = await self.page.locator("input[type='password']").first.is_visible()
                if visible:
                    return True
        except Exception:
            pass
        return False

    async def verificar_sessao(self) -> bool:
        """Verifica se a sessão atual está autenticada no PBdoc."""
        assert self.page is not None
        login_url = self.cfg["pbd"]["login_url"]
        try:
            await self.page.goto(login_url, wait_until="domcontentloaded", timeout=self.timeout)
            await self.page.wait_for_timeout(1200)
            if await self._esta_na_tela_de_login():
                return False
            # Confirma que estamos dentro do domínio PBdoc / SIGA
            return "pbdoc" in self.page.url.lower() or "/siga" in self.page.url.lower()
        except Exception as e:
            self._log(f"Não foi possível verificar a sessão: {e}", "warning")
            return False

    async def login(self, username: Optional[str] = None, password: Optional[str] = None) -> bool:
        """Faz login automático com CPF/usuário e senha e salva a sessão."""
        assert self.page is not None
        creds = self.cfg.get("credentials", {})
        user = username or creds.get("username")
        pwd = password or creds.get("password")

        if not user or not pwd:
            self._log(
                "Credenciais não informadas. Preencha .env (PBDOC_USERNAME / PBDOC_PASSWORD) "
                "ou use o login manual pelo navegador.",
                "error",
            )
            return False

        login_url = self.cfg["pbd"]["login_url"]
        selectors = self.cfg["pbd"]["selectors"]
        self._log(f"Acessando PBdoc para login automático: {login_url}")

        try:
            await self.page.goto(login_url, wait_until="domcontentloaded", timeout=self.timeout)
            await self.page.wait_for_timeout(1000)

            # Se já entrou autenticado via sessão salva
            if not await self._esta_na_tela_de_login():
                self._log("Sessão já autenticada!", "success")
                await self.salvar_sessao()
                return True

            user_loc = self.page.locator(selectors["username"]).first
            pwd_loc = self.page.locator(selectors["password"]).first
            submit_loc = self.page.locator(selectors["submit"]).first

            await user_loc.wait_for(state="visible", timeout=15000)
            await user_loc.fill(user)
            await pwd_loc.fill(pwd)
            await submit_loc.click()

            # Aguarda sair da tela de login
            for _ in range(30):
                await self.page.wait_for_timeout(500)
                if not await self._esta_na_tela_de_login():
                    self._log("Login automático realizado com sucesso.", "success")
                    await self.salvar_sessao()
                    return True

            # Tenta capturar mensagem de erro sem travar por timeout
            err_loc = self.page.locator(".alert-danger, .text-danger, [role='alert'], .mensagem-erro")
            if await err_loc.count() > 0:
                msg = (await err_loc.first.text_content() or "").strip()
                if msg:
                    self._log(f"Erro retornado pelo PBdoc: {msg}", "error")
            else:
                self._log("Login não completou (verifique credenciais ou use login manual).", "error")
            return False

        except Exception as e:
            self._log(f"Falha no login automático: {e}", "error")
            return False

    async def login_manual(
        self,
        timeout_seconds: int = 300,
        confirm_event: Optional[asyncio.Event] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> bool:
        """Abre o navegador visível para login manual, com suporte a confirmação/cancelamento."""
        assert self.page is not None
        login_url = self.cfg["pbd"]["login_url"]
        self._log(f"Abrindo navegador em {login_url}...", "info")
        try:
            await self.page.bring_to_front()
            await self.page.goto(login_url, wait_until="domcontentloaded", timeout=self.timeout)
        except Exception as e:
            self._log(f"Erro ao abrir {login_url}: {e}", "error")
            return False

        self._log(
            "Navegador aberto! Faça login no PBdoc e clique em 'Já fiz login — Salvar Sessão' "
            "(ou aguarde a detecção automática).",
            "info",
        )

        # Marca se inicialmente estamos na tela de login para evitar salvar antes do usuário entrar
        estava_em_login = await self._esta_na_tela_de_login()

        elapsed = 0.0
        interval = 0.5
        while elapsed < timeout_seconds:
            if cancel_event and cancel_event.is_set():
                self._log("Login manual cancelado pelo usuário.", "warning")
                return False

            if confirm_event and confirm_event.is_set():
                await self.salvar_sessao()
                self._log("Sessão salva por confirmação manual!", "success")
                return True

            if self.page.is_closed():
                self._log("Janela do navegador foi fechada antes de salvar a sessão.", "warning")
                return False

            try:
                agora_em_login = await self._esta_na_tela_de_login()
                if estava_em_login and not agora_em_login:
                    await self.page.wait_for_timeout(1500)
                    if not await self._esta_na_tela_de_login():
                        await self.salvar_sessao()
                        self._log("Login manual detectado automaticamente e sessão salva!", "success")
                        return True
                elif not estava_em_login and agora_em_login:
                    estava_em_login = True
            except Exception:
                pass

            await asyncio.sleep(interval)
            elapsed += interval

        self._log("Tempo limite do login manual esgotado.", "error")
        return False

    async def garantir_autenticado(
        self,
        username: Optional[str] = None,
        password: Optional[str] = None,
        permitir_manual: bool = False,
    ) -> bool:
        """Garante sessão válida: tenta sessão salva -> login automático -> manual (se permitido)."""
        if self.session_file.exists():
            self._log("Verificando sessão salva do PBdoc...")
            if await self.verificar_sessao():
                self._log("Sessão salva está ativa e válida.", "success")
                return True
            self._log("Sessão salva expirou; tentando nova autenticação.", "warning")

        creds = self.cfg.get("credentials", {})
        if (username or creds.get("username")) and (password or creds.get("password")):
            if await self.login(username=username, password=password):
                return True

        if permitir_manual and not self.headless:
            return await self.login_manual()

        return False

    # ------------------------------------------------------------------
    # Download de PDF completo por sigla de processo
    # ------------------------------------------------------------------

    def _caminho_pdf_processo(self, item: ProcessoItem, pasta_unica: bool = False) -> Path:
        safe_sigla = sanitize_filename(item.numero)
        if item.nome_arquivo:
            nome = item.nome_arquivo
            if not nome.lower().endswith(".pdf"):
                nome += ".pdf"
        else:
            nome = f"{safe_sigla}_completo.pdf"

        if pasta_unica:
            return self.download_dir / nome
        return self.download_dir / safe_sigla / nome

    async def _baixar_bytes_pdf(self, url: str) -> Optional[bytes]:
        """Baixa URL via APIRequestContext (com cookies e Referer) e valida %PDF-."""
        assert self.context is not None
        headers = {}
        if self.page and self.page.url:
            headers["Referer"] = self.page.url
        try:
            resp = await self.context.request.get(url, headers=headers, timeout=self.pdf_timeout)
            if not resp.ok:
                self._log(f"GET {url} retornou HTTP {resp.status}", "warning")
                return None
            data = await resp.body()
            content_type = (resp.headers.get("content-type") or "").lower()
            if b"%PDF-" in data[:32] or ("application/pdf" in content_type and len(data) > 512):
                return data
            return None
        except Exception as e:
            self._log(f"Erro ao baixar {url}: {e}", "warning")
            return None

    async def _baixar_pdf_via_nova_aba(self, url: str) -> Optional[bytes]:
        """Abre a URL do PDF em nova aba para lidar com telas intermediárias de geração assíncrona do SIGA-Doc."""
        assert self.context is not None
        captured: list[bytes] = []
        new_page = await self.context.new_page()
        new_page.set_default_timeout(self.pdf_timeout)

        async def on_response(resp):
            try:
                ct = (resp.headers.get("content-type") or "").lower()
                if resp.status == 200 and ("application/pdf" in ct or ".pdf" in resp.url.lower()):
                    body = await resp.body()
                    if b"%PDF-" in body[:32]:
                        captured.append(body)
            except Exception:
                pass

        new_page.on("response", on_response)
        try:
            # Tenta navegar; se disparar download direto, captura o arquivo
            try:
                async with new_page.expect_download(timeout=15000) as dl_info:
                    await new_page.goto(url, wait_until="domcontentloaded", timeout=self.pdf_timeout)
                dl = await dl_info.value
                tmp_path = await dl.path()
                if tmp_path:
                    data = Path(tmp_path).read_bytes()
                    if b"%PDF-" in data[:32]:
                        return data
            except Exception:
                # Se não foi download direto, pode ter aberto PDF inline ou tela de espera ("Gerando PDF...")
                if not captured:
                    try:
                        await new_page.goto(url, wait_until="domcontentloaded", timeout=self.pdf_timeout)
                    except Exception:
                        pass

            # Aguarda geração assíncrona / redirects do PBdoc (até 60s para processos grandes)
            for _ in range(120):
                if captured:
                    # Retorna o maior PDF capturado (caso haja mais de uma resposta)
                    return max(captured, key=len)
                if new_page.is_closed():
                    break
                # Se a URL final mudou (ex: redirecionou para o PDF gerado), tenta baixar direto
                curr_url = new_page.url
                if curr_url and curr_url != "about:blank" and curr_url != url:
                    data = await self._baixar_bytes_pdf(curr_url)
                    if data:
                        return data
                await asyncio.sleep(0.5)

            # Última tentativa na URL atual da aba
            if not new_page.is_closed() and new_page.url and new_page.url != "about:blank":
                data = await self._baixar_bytes_pdf(new_page.url)
                if data:
                    return data
        finally:
            new_page.remove_listener("response", on_response)
            if not new_page.is_closed():
                try:
                    await new_page.close()
                except Exception:
                    pass

        return captured[0] if captured else None

    async def _extrair_metadados_pagina(self, sigla: str, item: ProcessoItem) -> None:
        """Extrai metadados disponíveis na tela do processo no PBdoc/SIGA."""
        assert self.page is not None
        # Órgão direto da sigla (ex: COD-PRC-00014/2021 -> COD)
        m_org = re.match(r"^([A-Z0-9]{2,12})-[A-Z]{2,6}-", sigla.upper())
        if m_org and not item.orgao:
            item.orgao = m_org.group(1)

        # Ano direto da sigla
        m_ano = re.search(r"(20\d{2})", sigla)
        if m_ano and not item.data_processo:
            item.data_processo = m_ano.group(1)

        try:
            texto = await self.page.locator("body").inner_text(timeout=5000)
        except Exception:
            return

        # Tenta extrair campos comuns do cabeçalho SIGA-Doc
        patterns = {
            "assunto": [
                r"Descri[çc][aã]o\s*:\s*([^\n\r]{3,160})",
                r"Assunto\s*:\s*([^\n\r]{3,160})",
            ],
            "tipo": [
                r"Esp[eé]cie\s*:\s*([^\n\r]{3,80})",
                r"Modelo\s*:\s*([^\n\r]{3,80})",
                r"Tipo\s*:\s*([^\n\r]{3,80})",
            ],
            "data_processo": [
                r"Data\s*(?:de\s*autua[çc][aã]o|do\s*documento)?\s*:\s*(\d{2}/\d{2}/\d{4})",
            ],
        }
        for campo, regexes in patterns.items():
            for rgx in regexes:
                m = re.search(rgx, texto, re.IGNORECASE)
                if m:
                    val = re.sub(r"\s+", " ", m.group(1)).strip()
                    if val:
                        setattr(item, campo, val)
                        break

    def _variacoes_sigla(self, sigla: str) -> list[str]:
        """Gera variações da sigla aceitas pelo PBdoc (ex: hífen -> barra)."""
        s = sigla.strip().upper()
        variacoes = []
        # Se vier como ORGAO-TIPO-AAAA-NNNNN, prioriza com barra '/'
        m = re.match(r"^([A-Z0-9]{2,12}-[A-Z]{2,6})-(\d{4}|\d{1,8})-(\d{1,8}|\d{4})(-[A-Z0-9]{1,5})?$", s)
        if m:
            prefixo, p1, p2, suf = m.groups()
            variacoes.append(f"{prefixo}-{p1}/{p2}{suf or ''}")
        variacoes.append(s)
        # Variação compacta sem pontuação (o SIGAEX também costuma aceitar)
        compacta = re.sub(r"[^A-Z0-9]", "", s)
        if compacta:
            variacoes.append(compacta)
        return list(dict.fromkeys(variacoes))

    async def _abrir_pagina_processo(self, sigla: str) -> tuple[bool, str]:
        """Navega até a página do processo via URL direta SIGAEX (testando variações) ou busca rápida."""
        assert self.page is not None
        base_url = self.cfg["pbd"]["base_url"]
        exibir_tpl = self.cfg["pbd"].get(
            "exibir_url_template",
            f"{base_url}/sigaex/app/expediente/doc/exibir?sigla={{sigla}}",
        )

        erros_nao_encontrado = [
            "operação inválida",
            "operacao invalida",
            "documento não informado",
            "documento nao informado",
            "documento não encontrado",
            "documento nao encontrado",
            "processo não encontrado",
            "processo nao encontrado",
            "documento inexistente",
            "sigla inválida",
            "sigla invalida",
        ]
        erros_permissao = [
            "não tem permissão",
            "nao tem permissao",
            "você não possui permissão",
            "acesso negado",
            "acesso não autorizado",
            "sem permissão para visualizar",
        ]

        ultimo_motivo = "Processo não encontrado no PBdoc"

        for sigla_var in self._variacoes_sigla(sigla):
            url_direta = exibir_tpl.format(sigla=quote(sigla_var, safe="/-"))
            await self.page.goto(url_direta, wait_until="domcontentloaded", timeout=self.timeout)
            await self.page.wait_for_timeout(800)

            if await self._esta_na_tela_de_login():
                return False, "Sessão expirada durante o download"

            # Verifica se a página realmente carregou o documento/processo
            try:
                if await self.page.locator(
                    "a[href*='arquivo/exibir'], a:has-text('Ver Documento Completo'), "
                    "a:has-text('Movimentações'), a:has-text('Visualizar'), a[href*='completo=1']"
                ).count() > 0:
                    return True, self.page.url
            except Exception:
                pass

            body_text = ""
            try:
                body_text = (await self.page.locator("body").inner_text(timeout=5000)).lower()
            except Exception:
                pass

            if any(e in body_text for e in erros_permissao):
                return False, "Sem permissão para visualizar este processo"

            if not any(e in body_text for e in erros_nao_encontrado):
                return True, self.page.url

            if "documento não informado" in body_text or "operação inválida" in body_text:
                ultimo_motivo = f"Sigla rejeitada pelo PBdoc ({sigla_var})"

        # Fallback: tenta busca rápida na página principal
        busca_sel = self.cfg["pbd"]["selectors"].get("busca_rapida")
        if busca_sel:
            try:
                await self.page.goto(self.cfg["pbd"]["login_url"], wait_until="domcontentloaded")
                campo = self.page.locator(busca_sel).first
                if await campo.count() > 0 and await campo.is_visible():
                    await campo.fill(self._variacoes_sigla(sigla)[0])
                    await campo.press("Enter")
                    await self.page.wait_for_load_state("domcontentloaded", timeout=self.timeout)
                    await self.page.wait_for_timeout(800)
                    body_text2 = (await self.page.locator("body").inner_text(timeout=5000)).lower()
                    if not any(e in body_text2 for e in erros_nao_encontrado):
                        return True, self.page.url
            except Exception:
                pass

        return False, ultimo_motivo

    async def _coletar_links_pdf_pagina(self) -> list[str]:
        """Coleta URLs candidatas de PDF completo na página atual (exibir ou exibirProcesso)."""
        assert self.page is not None
        selectors = self.cfg["pbd"]["selectors"]
        candidatos: list[str] = []

        for sel in (
            "#pdflink",
            "a[href*='arquivo/exibir'][href*='completo=1']",
            "a[href*='completo=1'][href*='.pdf']",
            selectors.get("botao_pdf", ""),
            "a[href*='arquivo/exibir'][href*='.pdf']",
        ):
            if not sel:
                continue
            try:
                locs = await self.page.locator(sel).all()
                for loc in locs:
                    href = await loc.get_attribute("href")
                    if not href or href.startswith("javascript"):
                        continue
                    # Ignora anexos individuais com ':' (ex: ORGOFN202600001A:100000001.pdf)
                    if ":" in href.split("arquivo=")[-1] and "completo=1" not in href.lower():
                        continue
                    full = urljoin(self.page.url, href)
                    if full not in candidatos:
                        candidatos.append(full)
            except Exception:
                pass

        # Prioriza sempre completo=1 (dossiê consolidado), depois documento principal (.pdf)
        candidatos.sort(
            key=lambda u: (0 if "completo=1" in u.lower() else 1, 0 if ".pdf" in u.lower() else 1)
        )
        return candidatos

    async def _localizar_e_baixar_pdf_completo(self, sigla: str) -> Optional[bytes]:
        """Obtém o PDF COMPLETO (consolidado) do processo, priorizando sempre completo=1 e maior arquivo."""
        assert self.page is not None and self.context is not None
        base_url = self.cfg["pbd"]["base_url"]
        selectors = self.cfg["pbd"]["selectors"]

        # 1. Se ainda não estamos na tela exibirProcesso, navega até ela (Ver Dossiê / Documento Completo)
        if "exibirprocesso" not in self.page.url.lower():
            ver_completo_sel = selectors.get("ver_completo")
            if ver_completo_sel:
                try:
                    btn = self.page.locator(ver_completo_sel).first
                    if await btn.count() > 0:
                        href_vc = await btn.get_attribute("href")
                        if href_vc and not href_vc.startswith("javascript"):
                            full_vc = urljoin(self.page.url, href_vc)
                            await self.page.goto(full_vc, wait_until="domcontentloaded", timeout=self.timeout)
                        else:
                            await btn.click()
                            await self.page.wait_for_load_state("domcontentloaded", timeout=self.timeout)
                        await self.page.wait_for_timeout(1000)
                except Exception:
                    pass

        # 2. Separa explicitamente links de PDF COMPLETO (completo=1) dos demais
        candidatos_href = await self._coletar_links_pdf_pagina()
        links_completos = [u for u in candidatos_href if "completo=1" in u.lower()]
        links_simples = [u for u in candidatos_href if "completo=1" not in u.lower()]

        # FASE A: Esgota TODAS as tentativas nos links completo=1 (GET direto + nova aba assíncrona)
        pdfs_completos: list[bytes] = []
        for pdf_url in links_completos:
            self._log("Baixando PDF completo consolidado (completo=1)...", "info")
            data = await self._baixar_bytes_pdf(pdf_url)
            if not data:
                data = await self._baixar_pdf_via_nova_aba(pdf_url)
            if data:
                pdfs_completos.append(data)

        if pdfs_completos:
            return max(pdfs_completos, key=len)

        # FASE B: Na tela exibirProcesso, clica em "COMPLETO" na barra esquerda + radioPDF e captura #pdflink
        try:
            doc_completo_btn = self.page.locator("a.js-siga-info-doc-completo, a:has-text('COMPLETO')").first
            if await doc_completo_btn.count() > 0:
                await doc_completo_btn.click()
                await self.page.wait_for_timeout(800)

            radio_pdf = self.page.locator("#radioPDF")
            if await radio_pdf.count() > 0:
                await radio_pdf.check()
                await self.page.wait_for_timeout(1500)

            pdflink = self.page.locator("#pdflink").first
            if await pdflink.count() > 0:
                href = await pdflink.get_attribute("href")
                if href:
                    full = urljoin(self.page.url, href)
                    data = await self._baixar_bytes_pdf(full) or await self._baixar_pdf_via_nova_aba(full)
                    if data:
                        return data
        except Exception:
            pass

        # FASE C: Tenta URL padrão SIGAEX com completo=1 usando variações de sigla
        pdf_tpl = self.cfg["pbd"].get(
            "pdf_url_template",
            f"{base_url}/sigaex/app/arquivo/exibir?arquivo={{sigla_arquivo}}.pdf&completo=1",
        )
        sigla_limpa = sigla.strip().upper()
        compacta = re.sub(r"[^A-Z0-9]", "", sigla_limpa)
        for var in dict.fromkeys([f"{compacta}A", compacta, sigla_limpa.replace("/", "-")]):
            url_tentativa = pdf_tpl.format(sigla_arquivo=quote(var, safe=""))
            data = await self._baixar_bytes_pdf(url_tentativa) or await self._baixar_pdf_via_nova_aba(url_tentativa)
            if data:
                return data

        # FASE D (Fallback): Se o documento não tiver completo=1, testa os demais PDFs e fica com o MAIOR
        pdfs_fallback: list[bytes] = []
        for pdf_url in links_simples[:5]:
            data = await self._baixar_bytes_pdf(pdf_url)
            if data:
                pdfs_fallback.append(data)

        if pdfs_fallback:
            maior = max(pdfs_fallback, key=len)
            self._log(
                f"Aviso: 'completo=1' indisponível; salvo o maior PDF encontrado ({round(len(maior)/1024, 1)} KB).",
                "warning",
            )
            return maior

        return None

    async def _clicar_e_capturar_pdf(self, locator) -> Optional[bytes]:
        """Clica em um botão de PDF e captura tanto evento download quanto nova aba PDF."""
        assert self.page is not None and self.context is not None
        captured_bytes: list[bytes] = []

        async def handle_response(resp):
            try:
                ct = (resp.headers.get("content-type") or "").lower()
                if "application/pdf" in ct and resp.status == 200:
                    body = await resp.body()
                    if body.startswith(b"%PDF-"):
                        captured_bytes.append(body)
            except Exception:
                pass

        self.page.on("response", handle_response)
        new_page: Optional[Page] = None
        try:
            # Tenta capturar download direto
            try:
                async with self.page.expect_download(timeout=12000) as dl_info:
                    await locator.click()
                dl = await dl_info.value
                tmp_path = await dl.path()
                if tmp_path:
                    data = Path(tmp_path).read_bytes()
                    if data.startswith(b"%PDF-"):
                        return data
            except Exception:
                pass

            if captured_bytes:
                return captured_bytes[0]

            # Verifica se abriu nova aba no contexto
            pages = self.context.pages
            if len(pages) > 1:
                new_page = pages[-1]
                await new_page.wait_for_load_state("domcontentloaded", timeout=15000)
                data = await self._baixar_bytes_pdf(new_page.url)
                if data:
                    return data
        finally:
            self.page.remove_listener("response", handle_response)
            if new_page and not new_page.is_closed():
                try:
                    await new_page.close()
                except Exception:
                    pass

        return captured_bytes[0] if captured_bytes else None

    async def baixar_processo_completo(
        self,
        item: ProcessoItem,
        pular_existentes: bool = True,
        pasta_unica: bool = False,
        comprimir_max_mb: float = 0.0,
    ) -> ProcessoItem:
        """Baixa o PDF completo de um processo com retry, compressão opcional e metadados."""
        destino_pdf = self._caminho_pdf_processo(item, pasta_unica=pasta_unica)

        if pular_existentes and destino_pdf.exists() and destino_pdf.stat().st_size > 512:
            item.status = "pulado"
            item.arquivo = str(destino_pdf)
            item.tamanho_original_bytes = destino_pdf.stat().st_size
            item.tamanho_bytes = item.tamanho_original_bytes
            if comprimir_max_mb > 0 and item.tamanho_bytes > int(comprimir_max_mb * 1024 * 1024):
                comp = await asyncio.to_thread(
                    comprimir_pdf_ate_limite,
                    destino_pdf,
                    comprimir_max_mb,
                    True,
                    self._log,
                )
                item.tamanho_bytes = comp.tamanho_final
                item.comprimido = comp.comprimido
            item.atualizado_em = datetime.now().isoformat(timespec="seconds")
            self._log(f"[{item.numero}] Já existe localmente ({destino_pdf.name}) — pulado.", "info")
            return item

        item.status = "baixando"
        ultimo_erro = ""

        for tentativa in range(1, self.max_retries + 1):
            item.tentativas = tentativa
            try:
                ok, info = await self._abrir_pagina_processo(item.numero)
                if not ok:
                    ultimo_erro = info
                    # Não adianta repetir se não existe ou não tem permissão
                    if "não encontrado" in info.lower() or "permissão" in info.lower():
                        break
                    await asyncio.sleep(2 * tentativa)
                    continue

                item.url = info
                await self._extrair_metadados_pagina(item.numero, item)

                pdf_bytes = await self._localizar_e_baixar_pdf_completo(item.numero)
                if pdf_bytes:
                    destino_pdf.parent.mkdir(parents=True, exist_ok=True)
                    destino_pdf.write_bytes(pdf_bytes)
                    item.tamanho_original_bytes = len(pdf_bytes)
                    item.tamanho_bytes = len(pdf_bytes)
                    item.comprimido = False

                    if comprimir_max_mb > 0 and len(pdf_bytes) > int(comprimir_max_mb * 1024 * 1024):
                        self._log(
                            f"[{item.numero}] Arquivo com {len(pdf_bytes)/(1024*1024):.2f} MB "
                            f"(acima de {comprimir_max_mb:.1f} MB) — comprimindo...",
                            "info",
                        )
                        comp = await asyncio.to_thread(
                            comprimir_pdf_ate_limite,
                            destino_pdf,
                            comprimir_max_mb,
                            True,
                            self._log,
                        )
                        item.tamanho_bytes = comp.tamanho_final
                        item.comprimido = comp.comprimido

                    item.status = "concluido"
                    item.arquivo = str(destino_pdf)
                    item.erro = ""
                    item.atualizado_em = datetime.now().isoformat(timespec="seconds")
                    if not pasta_unica:
                        salvar_metadados_processo(destino_pdf.parent, item)
                    mb = item.tamanho_bytes / (1024 * 1024)
                    self._log(f"[{item.numero}] Salvo como '{destino_pdf.name}' ({mb:.2f} MB).", "success")
                    return item

                ultimo_erro = "Link/botão de PDF completo não encontrado na página do processo"
                # Salva snapshot HTML para diagnóstico rápido caso o seletor precise de ajuste
                try:
                    debug_dir = self.download_dir / "_debug"
                    debug_dir.mkdir(parents=True, exist_ok=True)
                    debug_file = debug_dir / f"{sanitize_filename(item.numero)}.html"
                    debug_file.write_text(await self.page.content(), encoding="utf-8")
                except Exception:
                    pass
            except Exception as e:
                ultimo_erro = str(e)

            if tentativa < self.max_retries:
                espera = min(10, 2 * tentativa)
                self._log(
                    f"[{item.numero}] Tentativa {tentativa}/{self.max_retries} falhou ({ultimo_erro}). "
                    f"Tentando novamente em {espera}s...",
                    "warning",
                )
                await asyncio.sleep(espera)

        item.status = "erro"
        item.erro = ultimo_erro or "Erro desconhecido ao baixar PDF"
        item.atualizado_em = datetime.now().isoformat(timespec="seconds")
        self._log(f"[{item.numero}] Falha: {item.erro}", "error")
        return item

    async def executar_lote(
        self,
        job: BatchJob,
        pular_existentes: bool = True,
        organizar_por: Optional[str] = None,
        pasta_unica: bool = False,
        comprimir_max_mb: float = 0.0,
        username: Optional[str] = None,
        password: Optional[str] = None,
        permitir_manual: bool = False,
        cancel_event: Optional[asyncio.Event] = None,
        on_update: Optional[UpdateCallback] = None,
    ) -> BatchJob:
        """Executa o download em lote de todos os processos de um BatchJob."""
        job.status = "executando"
        job.pasta_saida = str(self.download_dir)
        job.organizar_por = organizar_por or ""
        job.pasta_unica = pasta_unica
        if on_update:
            on_update(job)

        autenticado = await self.garantir_autenticado(
            username=username,
            password=password,
            permitir_manual=permitir_manual,
        )
        if not autenticado:
            job.status = "erro"
            job.mensagem = (
                "Falha na autenticação do PBdoc. Faça login manual pelo navegador "
                "ou verifique suas credenciais."
            )
            self._log(job.mensagem, "error")
            if on_update:
                on_update(job)
            return job

        self._log(f"Iniciando download de {job.total} processo(s)...", "info")

        for idx, item in enumerate(job.itens, 1):
            if cancel_event and cancel_event.is_set():
                job.status = "cancelado"
                job.mensagem = "Download cancelado pelo usuário."
                self._log(job.mensagem, "warning")
                break

            if item.status in ("concluido", "pulado"):
                continue

            item.status = "baixando"
            if on_update:
                on_update(job)

            self._log(f"({idx}/{job.total}) Processando {item.numero}...", "info")
            await self.baixar_processo_completo(
                item,
                pular_existentes=pular_existentes,
                pasta_unica=pasta_unica,
                comprimir_max_mb=comprimir_max_mb,
            )

            if on_update:
                on_update(job)

            if self.delay > 0 and idx < job.total:
                if cancel_event and cancel_event.is_set():
                    continue
                await asyncio.sleep(self.delay)

        if job.status == "executando":
            job.status = "concluido"
            job.mensagem = "Lote finalizado."

        # Organização automática opcional
        if organizar_por and job.status in ("concluido", "cancelado"):
            try:
                from .organizer import ProcessoOrganizer

                org = ProcessoOrganizer(base_dir=self.download_dir, criterio=organizar_por)
                res_org = org.organizar_tudo()
                self._log(
                    f"Organização automática ({organizar_por}): {res_org['movidos']} arquivo(s) organizados.",
                    "success",
                )
            except Exception as e:
                self._log(f"Erro na organização automática: {e}", "warning")

        # Gera relatórios CSV, JSON e Excel (.xlsx)
        csv_path, _, xlsx_path = gerar_relatorios_lote(job, self.download_dir)
        self._log(f"Relatórios gerados: {xlsx_path.name} e {csv_path.name}", "success")

        if on_update:
            on_update(job)

        return job
