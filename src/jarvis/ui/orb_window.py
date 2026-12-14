"""Janela do orb: mostra o Jarvis com um dos visuais animados, reagindo ao estado e a voz.

Usa o ``pywebview`` (no Windows, o WebView2 do Edge, que ja vem no Windows 10/11).
O ``pywebview`` so e importado quando a janela e criada, para que testes e o modo
terminal funcionem sem ele.

O pywebview recebe o HTML como texto (sem arquivos relativos), entao ``montar_html()``
injeta no ``orb.html`` a configuracao inicial (``window.JARVIS_CONFIG``) e o codigo de cada
visual de ``ui/visuais/*.js``.
"""

from __future__ import annotations

import html
import json
import logging
import math
import queue
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jarvis.assistants.observer import Speaker, State
from jarvis.config import pasta_pacote
from jarvis.errors import ConfigError
from jarvis.ui import preferencias
from jarvis.ui.api_config import ApiJs, estado_config, ponte_js

if TYPE_CHECKING:
    from jarvis.config import Settings

logger = logging.getLogger(__name__)

UI_DIR = pasta_pacote() / "ui"  # congelado: sys._MEIPASS/jarvis/ui
ORB_HTML = UI_DIR / "orb.html"
VISUAIS_DIR = UI_DIR / "visuais"
ICON_FILE = UI_DIR / "jarvis.ico"

WINDOW_SIZE = (1280, 760)
MIN_SIZE = (900, 600)
BACKGROUND = "#030605"
LEVEL_INTERVAL_S = 1 / 30  # no maximo 30 atualizacoes de volume por segundo
LEVEL_MIN_CHANGE = 0.02
ABAS_CONFIG: tuple[str, ...] = ("geral", "permissoes", "chave", "elevenlabs", "sobre")

MARCADOR_CONFIG = "/*JARVIS_CONFIG*/"
MARCADOR_VISUAIS = "<!--JARVIS_VISUAIS-->"
_FIM_DE_SCRIPT = re.compile(r"</(script)", re.IGNORECASE)


def montar_config(settings: Settings | None = None) -> dict[str, Any]:
    """Monta o ``window.JARVIS_CONFIG`` que o orb.html le ao abrir.

    Args:
        settings: configuracoes do Jarvis; None usa so a preferencia salva e ``info`` vazio.

    Returns:
        ``{"visual": id, "primeiraVez": bool, "info": {...}, "config": {...},
        "precisaConfigurar": bool}``. Sem nada escolhido (nem no .env nem salvo), ``visual``
        e ``preferencias.VISUAL_PADRAO`` (a Galaxia Neural) e ``primeiraVez`` e True; a janela
        abre direto no visual e a pessoa troca pelo botao. ``config`` e o mesmo objeto de
        ``estado_config()`` (sem chaves); ``precisaConfigurar`` e True quando nao ha chave do
        Google em nenhuma fonte (a janela mostra o assistente de configuracao).
    """
    forcado = settings.visual if settings is not None else ""
    escolhido = preferencias.visual_inicial(forcado)
    visual = escolhido or preferencias.VISUAL_PADRAO
    info: dict[str, Any] = {}
    if settings is not None:
        info = {
            "voz": "ElevenLabs" if settings.uses_elevenlabs else settings.voice,
            "modelo": settings.live_model,
            "fone": settings.headphones,
            "nome": settings.user_name,
        }
    config: dict[str, Any] = {}
    if settings is not None:
        try:
            config = estado_config(settings)
        except Exception:  # noqa: BLE001 - a janela abre mesmo sem o resumo
            logger.warning("nao consegui montar o estado da configuracao", exc_info=True)
    return {
        "visual": visual,
        "primeiraVez": escolhido is None,
        "info": info,
        "config": config,
        "precisaConfigurar": settings is None or not settings.has_api_key,
    }


def _json_para_script(valor: Any) -> str:
    """Serializa em JSON seguro para ficar dentro de um ``<script>`` (sem ``</`` nem ``<!--``)."""
    texto = json.dumps(valor, ensure_ascii=False)
    return texto.replace("</", "<\\/").replace("<!--", "<\\u0021--")


def _scripts_dos_visuais(pasta: Path) -> str:
    """Um ``<script>`` por ``visuais/*.js``, em ordem alfabetica do nome do arquivo."""
    try:
        arquivos = sorted(pasta.glob("*.js"), key=lambda caminho: caminho.name)
    except OSError:
        logger.warning("nao consegui listar a pasta de visuais %s", pasta, exc_info=True)
        return ""
    blocos: list[str] = []
    for arquivo in arquivos:
        try:
            codigo = arquivo.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            logger.warning("nao consegui ler o visual %s", arquivo.name, exc_info=True)
            continue
        # Um "</script" dentro do codigo fecharia a tag antes da hora.
        codigo = _FIM_DE_SCRIPT.sub(r"<\\/\1", codigo)
        nome = html.escape(arquivo.stem, quote=True)
        blocos.append(f'<script data-visual="{nome}">\n{codigo}\n</script>')
    return "\n".join(blocos)


def montar_html(
    config: dict[str, Any],
    *,
    html_path: Path | None = None,
    visuais_dir: Path | None = None,
) -> str:
    """Le o orb.html e injeta a configuracao e os visuais nos marcadores.

    Substitui ``/*JARVIS_CONFIG*/`` por ``window.JARVIS_CONFIG = {...};`` e
    ``<!--JARVIS_VISUAIS-->`` por um ``<script>`` para cada visual. Se um marcador nao existir,
    o HTML segue sem aquela parte (e fica um aviso no log).

    Args:
        config: o objeto ``JARVIS_CONFIG`` (veja ``montar_config``).
        html_path: arquivo HTML; None usa ``ORB_HTML``.
        visuais_dir: pasta dos .js; None usa ``VISUAIS_DIR``.

    Returns:
        O HTML pronto para o ``webview.create_window(html=...)``.
    """
    pagina = (html_path or ORB_HTML).read_text(encoding="utf-8")
    if MARCADOR_CONFIG in pagina:
        injecao = f"window.JARVIS_CONFIG = {_json_para_script(config)};"
        pagina = pagina.replace(MARCADOR_CONFIG, injecao, 1)
    else:
        logger.warning("orb.html sem o marcador %s: configuracao nao injetada", MARCADOR_CONFIG)
    if MARCADOR_VISUAIS in pagina:
        scripts = _scripts_dos_visuais(visuais_dir or VISUAIS_DIR)
        pagina = pagina.replace(MARCADOR_VISUAIS, scripts, 1)
    else:
        logger.warning("orb.html sem o marcador %s: visuais nao injetados", MARCADOR_VISUAIS)
    return pagina


def _objeto_descartado(erro: BaseException) -> bool:
    """True quando o erro e' "objeto descartado" (a janela foi destruida).

    O pywebview nao passa a excecao do .NET: ele registra e devolve None. A mensagem
    chega pelo log do pywebview, entao a deteccao olha o texto do erro.
    """
    texto = f"{type(erro).__name__}: {erro}".lower()
    return "descar" in texto or "disposed" in texto


class OrbWindow:
    """Janela do orb (1280x760, minimo 900x600). Implementa o ``AssistantObserver``.

    Todos os metodos ``on_*`` podem ser chamados de qualquer thread, nunca levantam e
    nunca bloqueiam: eles so enfileiram o comando. Uma thread propria envia o JavaScript
    para a janela. Assim a animacao nunca atrasa o audio (o ``evaluate_js`` espera a
    janela responder, e isso nao pode acontecer no loop de voz).
    Se a janela ainda nao carregou, o ultimo estado fica guardado e e aplicado depois.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        title: str = "Jarvis",
        api: ApiJs | None = None,
    ) -> None:
        try:
            import webview
        except ImportError as error:  # pragma: no cover - depende do ambiente
            raise ConfigError(
                "O modo orb precisa do pywebview. Instale com: python -m pip install pywebview "
                "(ou use jarvis --modo voz)."
            ) from error
        self._webview = webview
        self._ready = threading.Event()
        # A janela fechada: o WebView2 e' descartado e nao aceita mais JavaScript.
        self._closed = threading.Event()
        # Lock so do JavaScript (o estado usa o ``_lock``).
        self._js_lock = threading.Lock()
        self._lock = threading.Lock()
        self._state: State = "idle"
        self._last_level = 0.0
        self._last_level_at = 0.0
        self._commands: queue.Queue[str] = queue.Queue()  # estado, legendas e acoes, em ordem
        self._pending_level: str | None = None  # volume: so o mais recente importa
        self._pending_mic: str | None = None  # teste do microfone: so o mais recente importa
        self._api = api if api is not None else ApiJs()
        self._api._ligar(janela=self)
        self._wake = threading.Event()
        threading.Thread(target=self._dispatch_loop, name="orb-js", daemon=True).start()
        self._window: Any = webview.create_window(
            title,
            html=montar_html(montar_config(settings)),
            js_api=ponte_js(self._api),
            width=WINDOW_SIZE[0],
            height=WINDOW_SIZE[1],
            min_size=MIN_SIZE,
            background_color=BACKGROUND,
        )
        self._window.events.loaded += self._on_loaded
        # O "closing" dispara ANTES de o WebView2 ser descartado (o "closed" vem depois,
        # e nesse meio tempo o evaluate_js estoura ObjectDisposedException).
        if hasattr(self._window.events, "closing"):
            self._window.events.closing += self._on_closing

    # ------------------------------------------------------------------ ciclo de vida
    def start(self, worker: Callable[[], None]) -> None:
        """Abre a janela (bloqueia ate ela ser fechada) e roda ``worker`` numa thread.

        Args:
            worker: funcao que roda o assistente (ex.: o loop do LiveAssistant).
        """
        thread = threading.Thread(target=worker, name="jarvis-assistente", daemon=True)
        icon = str(ICON_FILE) if ICON_FILE.exists() else None
        try:
            self._webview.start(thread.start, icon=icon)
        finally:
            self._closed.set()  # a janela morreu: nada mais de JavaScript para ela
            self._api._encerrar()  # janela fechada: solta o microfone do teste

    def _on_loaded(self) -> None:
        self._ready.set()
        self._enqueue(f"window.jarvis.setState({json.dumps(self._state)})")

    def _on_closing(self) -> None:
        """A janela esta fechando: o WebView2 sera descartado e nao aceita mais JavaScript."""
        self._closed.set()

    # ------------------------------------------------------------ AssistantObserver
    def on_state(self, state: State) -> None:
        """Muda a animacao do orb (em espera, ouvindo, pensando, falando, sem conexao)."""
        with self._lock:
            if state == self._state:
                return
            self._state = state
        self._enqueue(f"window.jarvis.setState({json.dumps(state)})")

    def on_level(self, level: float) -> None:
        """Atualiza o volume (0 a 1), com limite de frequencia para nao pesar."""
        now = time.monotonic()
        with self._lock:
            changed = abs(level - self._last_level) >= LEVEL_MIN_CHANGE or level == 0.0
            if not changed or (now - self._last_level_at < LEVEL_INTERVAL_S and level != 0.0):
                return
            self._last_level, self._last_level_at = level, now
            self._pending_level = f"window.jarvis.setLevel({level:.3f})"
        self._wake.set()

    def on_transcript(self, speaker: Speaker, text: str) -> None:
        """Mostra a ultima fala como legenda embaixo do orb."""
        self._enqueue(f"window.jarvis.addLine({json.dumps(speaker)}, {json.dumps(text)})")

    def on_tool(self, name: str, ok: bool) -> None:
        """Mostra a acao executada no log "Atividade" do HUD."""
        try:
            code = f"window.jarvis.addTool({json.dumps(str(name))}, {json.dumps(bool(ok))})"
        except Exception:  # noqa: BLE001 - nunca levanta para o assistente
            logger.debug("acao invalida para o orb: %r", name, exc_info=True)
            return
        self._enqueue(code)

    def on_latency(self, seconds: float) -> None:
        """Mostra o atraso ate a resposta (grafico e numero de latencia do HUD)."""
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value) or value < 0:
            return
        self._enqueue(f"window.jarvis.setLatency({json.dumps(round(value, 3))})")

    # ------------------------------------------------------------- configuracao
    def on_mic_teste(self, level: float) -> None:
        """Nivel do teste do microfone (0 a 1) para a barra da tela "Microfone"."""
        try:
            value = float(level)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value):
            return
        value = max(0.0, min(1.0, value))
        with self._lock:
            self._pending_mic = f"window.jarvis.setMicTeste({value:.3f})"
        self._wake.set()

    def on_aviso_chave(self, message: str) -> None:
        """A chave do Google parou de funcionar: a janela mostra o aviso "Atualizar chave"."""
        self._enqueue(f"window.jarvis.avisoChave({json.dumps(str(message))})")

    def abrir_configuracao(self, aba: str | None = None) -> None:
        """Abre o painel da engrenagem (``aba`` em ``ABAS_CONFIG``; None = a primeira)."""
        if aba is not None and aba not in ABAS_CONFIG:
            aba = None
        argumento = json.dumps(aba) if aba is not None else ""
        self._enqueue(f"window.jarvis.abrirConfiguracao({argumento})")

    # ------------------------------------------------------------------ utilitario
    def _enqueue(self, code: str) -> None:
        """Agenda um comando para a janela (nao bloqueia quem chamou)."""
        self._commands.put(code)
        self._wake.set()

    def _dispatch_loop(self) -> None:
        """Thread que envia os comandos a janela: estados/legendas em ordem, volume mais recente."""
        # Ate a pagina carregar, os comandos ficam na fila (nao sao descartados): o aviso de
        # chave recusada pode chegar antes de o WebView2 terminar de carregar a pagina.
        self._ready.wait()
        while True:
            self._wake.wait()
            self._wake.clear()
            while not self._commands.empty():
                self._run_js(self._commands.get_nowait())
            with self._lock:
                level, self._pending_level = self._pending_level, None
                mic, self._pending_mic = self._pending_mic, None
            if level is not None:
                self._run_js(level)
            if mic is not None:
                self._run_js(mic)

    def _run_js(self, code: str) -> None:
        """Executa JavaScript na janela; ignora erros (janela fechando, ainda carregando).

        O lock e' so do JavaScript: a janela pode travar no ``evaluate_js``, e o
        assistente nao pode ficar esperando por isso (o estado e' guardado em outro
        lock, que este nao segura).

        Se a janela for destruida no meio (o WebView2 e' descartado antes do aviso de
        fechamento), o erro e' de objeto descartado: e' o fim da janela, nao uma falha.
        """
        if not self._ready.is_set() or self._closed.is_set():
            return
        try:
            with self._js_lock:
                if self._closed.is_set():
                    return
                self._window.evaluate_js(code)
        except Exception as erro:  # noqa: BLE001 - a interface nunca pode derrubar o assistente
            if _objeto_descartado(erro):
                self._closed.set()
                return
            logger.debug("falha ao atualizar o orb", exc_info=True)
