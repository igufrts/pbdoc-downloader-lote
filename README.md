# PBdoc Downloader em Lote

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Playwright](https://img.shields.io/badge/Playwright-Chromium-2EAD33?logo=playwright&logoColor=white)
![PyMuPDF](https://img.shields.io/badge/PyMuPDF-Compress%C3%A3o%20Fiel-0F172A)
![Interface](https://img.shields.io/badge/Interface-Web%20Local%20%2B%20CLI-2563EB)

Ferramenta completa (**Interface Web local + CLI**) para **baixar em lote o PDF completo consolidado** de múltiplos processos administrativos do **PBdoc** (Sistema de Protocolo Eletrônico do Governo do Estado da Paraíba / SIGA-Doc), **renomear automaticamente a partir de planilhas de controle**, **comprimir PDFs com fidelidade visual até 10 MB** e **exportar relatórios prontos em Excel (`.xlsx`), CSV e JSON**.

---

## O problema que resolve

Na rotina administrativa e financeira com o **PBdoc**, baixar dezenas de processos manualmente exige:
1. Pesquisar processo por processo;
2. Abrir a visualização do dossiê (`exibirProcesso`), aguardar a geração do PDF completo (`completo=1`) e baixar;
3. Renomear manualmente cada arquivo com dados de controle (como `AP`, `NE`, `Credor` e `Histórico`);
4. Comprimir manualmente arquivos que ultrapassam o limite de **10 MB** exigido por sistemas governamentais — sem destruir logos, assinaturas ou deixar páginas pretas.

O **PBdoc Downloader em Lote** automatiza todo esse fluxo em uma única execução com acompanhamento ao vivo.

---

## Principais Funcionalidades

### 1. Entrada flexível e suporte nativo a planilhas estruturadas
- Aceita **texto colado**, **`.txt`**, **`.csv`** e **`.xlsx`** (incluindo leitura de múltiplas abas sem depender de bibliotecas externas).
- **Normalização automática de siglas PBdoc**: aceita tanto `ORG-OFN-2026/00001` quanto `ORG-OFN-2026-00001` (convertendo automaticamente hífen para barra no padrão aceito pelo SIGA-Doc) e remove duplicados.
- **Modo Planilha Estruturada (`CONTROLE - PAGAMENTOS`)**: detecta automaticamente o cabeçalho mesmo com títulos/logos nas linhas superiores e mapeia as colunas:

| AP | NE | PROCESSO - PBDOC | CREDOR | HISTORICO |
|---|---|---|---|---|
| `10001` | `20001` | `ORG-OFN-2026/00001` | `EMPRESA EXEMPLO A LTDA` | `Prestação de Serviços` |
| `10002` | `20002` | `ORG-PRC-2026/00002` | `EMPRESA EXEMPLO B LTDA` | `Aquisição de Materiais` |

Cada PDF baixado é salvo automaticamente com o nome padronizado e sanitizado para o Windows:
```text
AP 10001 - NE 20001 - Processo ORG-OFN-2026-00001 - Credor EMPRESA EXEMPLO A LTDA - Prestação de Serviços.pdf
```
*(O template de nome também pode ser personalizado diretamente na interface Web usando `{ap}`, `{ne}`, `{processo}`, `{credor}` e `{historico}`.)*

### 2. Autenticação Híbrida com Sessão Persistente
- **Login no Navegador (recomendado)**: abre o Chromium no PBdoc para você autenticar normalmente (CPF/senha, Gov.br ou 2FA), com detecção automática e botão manual *"Já fiz login — Salvar Sessão"*.
- **Login Automático**: utiliza credenciais locais do `.env` (`PBDOC_USERNAME` / `PBDOC_PASSWORD`) ou informadas no modal da tela.
- A sessão autenticada fica salva em `session/storage_state.json`, evitando relogar a cada execução.

### 3. Motor de Download Resiliente (PDF Completo Consolidado)
- Acessa diretamente a rota SIGAEX (`/sigaex/app/expediente/doc/exibir?sigla=...` → `exibirProcesso`).
- Prioriza exclusivamente o **PDF completo consolidado (`completo=1` / `#pdflink`)**, aguardando a geração assíncrona do PBdoc em aba auxiliar quando necessário e validando o cabeçalho binário `%PDF-`.
- Possui **retentativas automáticas**, intervalo configurável entre requisições, **retomada inteligente** (*pular processos já baixados*), **cancelamento limpo** e **reprocessamento apenas dos erros**.

### 4. Compressão Adaptativa Fiel até 10 MB (PyMuPDF + Pillow)
- Atua **somente** nos arquivos que ultrapassam o limite definido (padrão **10 MB**), preservando intactos os arquivos já dentro do limite.
- Aplica estágios progressivos e para assim que o arquivo atinge `<= 10 MB`:
  1. `lossless`: deduplicação de objetos e compactação de streams sem perda visual;
  2. `leve` → `equilibrada` → `forte`: recompactação apenas de fotos/escaneamentos grandes RGB/Gray opacos — **nunca altera** imagens com transparência (`SMask`/`Mask` como logos PNG e assinaturas), páginas 1-bit (`CCITT`/`JBIG2`), espaços CMYK/Indexed ou selos/QR codes pequenos, evitando páginas pretas ou sumiço de brasões;
  3. `renderizacao_135dpi` / `110dpi` (último recurso): renderização fiel sobre fundo branco (`alpha=False`) pelo motor MuPDF caso o processo ainda exceda o limite.
- Também permite comprimir em lote PDFs já baixados anteriormente sem precisar baixar de novo.

### 5. Interface Web Local em Tempo Real + Exportação Excel
- Servidor HTTP local com **Server-Sent Events (SSE)** exibindo barra de progresso, status por processo, redução de tamanho (`Antes → Depois`), filtros, console de logs ao vivo e botão para abrir a pasta de downloads no Explorer.
- Exportação automática ao final de cada lote em:
  - **Excel (`.xlsx`)**: planilha pronta com `AP`, `NE`, `PROCESSO - PBDOC`, `CREDOR`, `HISTORICO`, `NOME DO ARQUIVO`, `STATUS`, `TAMANHO (KB)`, `COMPRIMIDO` e `ERRO / OBSERVACAO`.
  - **CSV (UTF-8 BOM, separador `;`)** e **JSON**.
- Inclui botão para baixar uma **Planilha Modelo (`.xlsx`)** já formatada.

---

## Arquitetura do Projeto

```text
Organizador de download - PBDOC/
├── iniciar_web.bat              # Atalho Windows (duplo-clique para abrir a interface Web)
├── config.json                  # URLs, seletores PBdoc v10, timeouts e preferências
├── requirements.txt             # Dependências Python
├── .env.example                 # Modelo de credenciais locais (opcional)
├── pbd_organizer/
│   ├── __main__.py              # Entry point (python -m pbd_organizer)
│   ├── cli.py                   # Interface de linha de comando (web, login, lote, comprimir, organizar, debug)
│   ├── config.py                # Carregamento seguro de config.json + .env com defaults
│   ├── batch_parser.py          # Leitor de texto/.txt/.csv/.xlsx (estruturado e simples) + normalizador de siglas
│   ├── downloader.py            # Automação Playwright (login híbrido, exibirProcesso, PDF completo, retries)
│   ├── compressor.py            # Motor adaptativo PyMuPDF + Pillow até o limite em MB
│   ├── organizer.py             # Organizador por Órgão/Ano, Tipo, Data ou Número usando metadados reais
│   ├── state.py                 # Estado de lotes, metadados e gerador nativo de .xlsx / .csv / .json
│   └── web/
│       ├── server.py            # Servidor Web local (ThreadingHTTPServer + SSE + REST API)
│       └── static/
│           ├── index.html       # Interface Web (Download em Lote, Organizador/Compressor, Configurações)
│           ├── styles.css       # Estilização responsiva
│           └── app.js           # Lógica de frontend, drag-and-drop, prévia e SSE ao vivo
└── tests/
    └── test_core.py             # Testes unitários (parser, planilha real, organizador, compressor, API Web)
```

---

## Instalação

### Requisitos
- **Python 3.10+**
- **Playwright (Chromium)**
- Acesso válido ao **PBdoc**

### Passo a passo (Windows / PowerShell)

```powershell
# 1. Clone o repositório
git clone https://github.com/igufrts/pbdoc-downloader-lote.git
cd pbdoc-downloader-lote

# 2. Crie e ative o ambiente virtual
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Instale as dependências
pip install -r requirements.txt

# 4. Instale o navegador Chromium do Playwright
playwright install chromium

# 5. (Opcional) Configure login automático via .env
copy .env.example .env
```

---

## Como Usar

### Modo 1 — Interface Web Local (recomendado)

Dê duplo-clique em **`iniciar_web.bat`** ou rode no terminal:

```powershell
python -m pbd_organizer web
```

A interface abrirá automaticamente em **http://127.0.0.1:8765**:
1. Clique em **Login no Navegador** (ou **CPF / Senha**) e conclua o acesso ao PBdoc para salvar a sessão.
2. Arraste sua planilha `.xlsx` / `.csv` / `.txt` (ou cole os números dos processos) e confira a prévia dos nomes finais.
3. Ajuste as opções desejadas (ex: *Salvar todos os PDFs juntos na mesma pasta*, *Comprimir PDFs acima de 10 MB*).
4. Clique em **Iniciar Download em Lote** e acompanhe em tempo real.
5. Ao concluir, clique em **Exportar Planilha (.xlsx)** ou **Abrir pasta de downloads**.

### Modo 2 — Linha de Comando (CLI)

```powershell
# Autenticar manualmente no navegador e salvar sessão
python -m pbd_organizer login --modo manual

# Baixar processos a partir de uma planilha .xlsx com compressão até 10 MB
python -m pbd_organizer lote --arquivo controle_pagamentos.xlsx --pasta-unica --comprimir-mb 10

# Baixar processos passando siglas diretamente
python -m pbd_organizer lote ORG-OFN-2026/00001 ORG-PRC-2026/00002 --visible

# Comprimir PDFs já baixados que estejam acima de 10 MB
python -m pbd_organizer comprimir --max-mb 10

# Organizar PDFs já baixados em pastas por Órgão/Ano, Tipo, Data ou Número
python -m pbd_organizer organizar --criterio orgao

# Abrir navegador autenticado para inspecionar seletores (F12)
python -m pbd_organizer debug
```

---

## Testes Automatizados

Execute a suíte de testes unitários (cobrindo parser de texto/CSV/XLSX, layout da planilha `CONTROLE - PAGAMENTOS`, organizador com metadados, compressor PyMuPDF com verificação pixel a pixel de transparência/logo e endpoints da API Web):

```powershell
python -m unittest discover -s tests -v
```

---

## Segurança e Privacidade

- **Nenhuma credencial ou sessão é versionada**: `.env`, `session/`, `downloads/` e `.venv/` estão protegidos no `.gitignore`.
- Senhas digitadas na interface nunca são gravadas em `config.json`.
- A ferramenta executa 100% localmente na máquina do usuário (`127.0.0.1`).

---

## Licença

Uso administrativo/interno e aberto para estudo e adaptação em fluxos baseados em **PBdoc / SIGA-Doc**.
