"""Revisa una URL desde distintos paises, con un navegador real.

Hay dos formas de conseguir que la peticion SALGA de otro pais, y las dos
estan implementadas aqui detras de la misma interfaz:

- "tor" (gratis, default): levanta un Tor por pais forzando el nodo de
  salida. No cuesta nada, pero la red de Tor casi no tiene salidas en
  Latinoamerica y algunos sitios bloquean IPs de Tor. Ver geo_tor.py.
- "proxy" (de paga): un gateway de proxies residenciales donde el pais va
  codificado en el username. Cubre todos los paises, pero necesita cuenta.
  Se configura con estas env vars (sin las tres, este proveedor da 503):

      PROXY_SERVER              host:puerto, ej. "geo.proveedor.com:12321"
      PROXY_USERNAME_TEMPLATE   plantilla con "{country}", ej. "usuario-country-{country}"
      PROXY_PASSWORD            password del proxy

  No asume ningun proveedor especifico, solo ese formato generico que casi
  todos comparten (IPRoyal, Smartproxy y similares).

Lo que ninguno de los dos puede ver: diferencias que no dependan de la IP
(cookies, sesion, idioma del navegador, fingerprint). Aqui solo se varia
de donde sale la peticion.

Antes de la captura se intenta cerrar el muro de cookies/consentimiento
(RGPD/UK) - Google y muchos sitios se lo muestran a CUALQUIER visitante
de la UE/Reino Unido sin cookie previa, no es deteccion de bot, y sin
esto la captura de esos paises es siempre el aviso legal, nunca la
pagina real. Ver `_cerrar_consentimiento`.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import os
import re
import socket
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import Browser, async_playwright

from .geo_tor import ErrorTor, InstanciaTor, calentar_cache, paises_disponibles, tor_instalado

CAPTURAS_DIR = Path(__file__).resolve().parent.parent / "output" / "capturas"
_LOTE_ID_RE = re.compile(r"[0-9a-f]{32}")

PAISES: dict[str, str] = {
    "mx": "México",
    "us": "Estados Unidos",
    "co": "Colombia",
    "br": "Brasil",
    "ar": "Argentina",
    "es": "España",
    "de": "Alemania",
    "gb": "Reino Unido",
    "in": "India",
    # Las que el usuario fue agregando a las regiones de chaturlist (mismo
    # patron ahi: base inicial + estas seis via tres commits dedicados
    # despues). Codigos ISO 3166-1 alpha-2 aqui (a diferencia de las claves
    # de chaturlist), porque estos SI se usan de verdad - van al
    # PROXY_USERNAME_TEMPLATE o al ExitNodes de Tor.
    "ec": "Ecuador",
    "gt": "Guatemala",
    "bz": "Belice",
    "cr": "Costa Rica",
    "py": "Paraguay",
    "uy": "Uruguay",
}

PROVEEDORES = ("tor", "proxy")
PROVEEDOR_DEFAULT = os.getenv("GEO_PROVEEDOR", "tor")

# No lanzar todos los navegadores/proxies de golpe - mismo motivo que el
# sweep de chaturlist: nada garantiza que el proveedor tolere una rafaga
# sin limite. Esto es lo que mantiene el "poco en poco": no hay tope a
# cuantos paises se piden, solo a cuantos corren a la vez.
MAX_PARALELO = 4

# Tor mete varios saltos antes de salir, asi que es bastante mas lento que
# un proxy directo - no usar el mismo timeout para los dos.
TIMEOUT_MS = {"tor": 60_000, "proxy": 25_000}

# Algunos sitios deciden el geo-redirect con JS despues del evento "load"
# (piden la IP a una API externa y entonces redirigen) - una pausa corta
# le da tiempo a eso antes de la captura, sin esperar "networkidle" (que
# nunca se cumple si el sitio tiene polling/websockets).
ESPERA_EXTRA_MS = 1500


class ErrorConfig(ValueError):
    """El proveedor pedido no se puede usar como esta configurado."""


@dataclass
class ResultadoPais:
    pais: str
    etiqueta: str
    status: int | None = None
    url_final: str | None = None
    screenshot_b64: str | None = None
    error: str | None = None
    # `error` = no se pudo revisar. `aviso` = SI se reviso y hay captura,
    # pero lo que se ve no es la pagina real (ej. muro anti-bot) - son
    # cosas distintas y mezclarlas haria ver un bloqueo como un exito.
    aviso: str | None = None


def _proxy_config() -> tuple[str, str, str]:
    server = os.getenv("PROXY_SERVER")
    plantilla = os.getenv("PROXY_USERNAME_TEMPLATE")
    password = os.getenv("PROXY_PASSWORD")
    if not server or not plantilla or not password:
        raise ErrorConfig(
            "Faltan PROXY_SERVER / PROXY_USERNAME_TEMPLATE / PROXY_PASSWORD en el entorno."
        )
    return server, plantilla, password


def estado_proveedores(paises: list[str] | None = None) -> dict:
    """Que puede ofrecer cada proveedor ahora mismo, para que la UI no mienta."""
    claves = paises or list(PAISES)
    try:
        _proxy_config()
        proxy_ok, proxy_motivo = True, None
    except ErrorConfig as e:
        proxy_ok, proxy_motivo = False, str(e)

    tor_ok = tor_instalado()
    cobertura_tor = paises_disponibles(claves) if tor_ok else {}
    return {
        "default": PROVEEDOR_DEFAULT,
        "proveedores": {
            "tor": {
                "listo": tor_ok,
                "motivo": None if tor_ok else "Tor no esta instalado en tools/tor.",
                "gratis": True,
                "cobertura": cobertura_tor,
            },
            "proxy": {
                "listo": proxy_ok,
                "motivo": proxy_motivo,
                "gratis": False,
                # El proxy de paga cubre cualquier pais de la lista.
                "cobertura": {cc: {"disponible": True, "fiable": True} for cc in claves},
            },
        },
    }


def _validar_url(url: str) -> str:
    """Solo http(s) con host publico - bloquea red privada/local (SSRF)."""
    partes = urlparse(url)
    if partes.scheme not in ("http", "https") or not partes.hostname:
        raise ValueError("La URL debe ser http(s) y tener un host.")
    try:
        infos = socket.getaddrinfo(partes.hostname, None)
    except socket.gaierror as e:
        raise ValueError(f"No se pudo resolver el host: {partes.hostname}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValueError("La URL apunta a una red privada/local - no se puede revisar.")
    return url


@asynccontextmanager
async def _salida(proveedor: str, pais: str):
    """Entrega la config de proxy que Playwright necesita para salir por `pais`."""
    if proveedor == "tor":
        async with InstanciaTor(pais) as tor:
            yield {"server": tor.socks_url}
    else:
        server, plantilla, password = _proxy_config()
        yield {
            "server": server if "://" in server else f"http://{server}",
            "username": plantilla.format(country=pais),
            "password": password,
        }


# Botones conocidos de los CMP (plataformas de consentimiento) mas comunes:
# OneTrust y Cookiebot cubren una tajada enorme de sitios con IDs estables;
# #L2AGLb es el boton "I agree"/"Acepto" que Google usa hace años en su
# muro de consentimiento. Un solo selector combinado -> un solo intento
# rapido, en vez de probar uno por uno y sumar segundos quieto por sitio.
_BOTON_CMP = (
    "#onetrust-accept-btn-handler, "
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll, "
    "button#L2AGLb"
)
# Fallback generico si el sitio usa un CMP que no reconocemos por selector:
# buscar por el TEXTO del boton (mas fragil ante cambios de idioma/marcado,
# pero cubre casos que el selector fijo no anticipa).
_TEXTO_ACEPTAR = re.compile(
    r"^(accept all|i agree|allow all|aceptar todo|aceptar todas|acepto|"
    r"alle akzeptieren|ich stimme zu|tout accepter|accetta tutto)$",
    re.I,
)


# Marcadores de los "muros anti-bot" mas comunes (Cloudflare, DataDome,
# PerimeterX). A diferencia del aviso de cookies, esto NO se cierra con un
# clic: el sitio decidio desconfiar de quien entra. Solo se puede esperar a
# que el desafio automatico se resuelva solo, o reportarlo con honestidad.
_SELECTOR_ANTIBOT = (
    "#challenge-running, #cf-challenge-running, .cf-browser-verification, "
    "#challenge-form, #turnstile-wrapper, iframe[src*='challenges.cloudflare.com'], "
    "#px-captcha, [data-testid='datadome-captcha']"
)
_TEXTO_ANTIBOT = re.compile(
    r"(just a moment|checking your browser|performing security verification|"
    r"verifying you are human|verify you are human|enable javascript and cookies|"
    r"un momento|verificando que|comprobando tu navegador)",
    re.I,
)
# El desafio no-interactivo de Cloudflare suele resolverse solo en ~5s en una
# conexion normal, pero por Tor la misma pagina hace sus round-trips a traves
# de 3 saltos cifrados: es de los casos donde la paciencia SI cambia el
# resultado. Subible sin tocar codigo si un sitio necesita mas.
_ESPERA_ANTIBOT_MS = int(os.getenv("GEO_ESPERA_ANTIBOT_MS", "45000"))

# Rechazos donde esperar NO sirve de nada: el servidor corto la peticion sin
# mandar desafio (tipico con IPs de Tor, que muchos sitios bloquean por
# politica). Distinguirlos evita quemar el timeout completo en cada pais.
_STATUS_RECHAZO = {403, 406, 429, 451}

# Estados TERMINALES del desafio: ya no es "esperando a que resuelva", es
# "no va a resolver". Medido con onlyfans.com por Tor, y el estado final
# varia entre intentos, por eso hay dos familias y no una:
#   1. Escalo a interactivo y pide marcar una casilla -> espera un clic
#      humano que no vamos a fingir.
#   2. Cloudflare ni siquiera pudo completar su verificacion y culpa a la
#      "configuracion de red" (que via Tor es exactamente lo que pasa).
# En ambos, seguir esperando solo gasta el timeout de cada pais.
_TERMINAL_INTERACTIVO = re.compile(
    r"(verify you are human|confirm you are human|i am human|i'm not a robot|"
    r"verifica que eres humano|no soy un robot)",
    re.I,
)
_TERMINAL_FALLIDO = re.compile(
    r"(incompatible browser extension|network configuration|"
    r"network settings have blocked|blocked the security verification)",
    re.I,
)
# Gracia antes de creerle a un estado terminal: algunos aparecen un instante
# y el desafio sigue solo, asi que no se corta al primer parpadeo.
_GRACIA_TERMINAL_MS = 6_000


async def _detectar_antibot(pagina) -> bool:
    """True si la pagina que se ve AHORA es un muro de verificacion."""
    try:
        if await pagina.locator(_SELECTOR_ANTIBOT).count() > 0:
            return True
        titulo = (await pagina.title()) or ""
        if _TEXTO_ANTIBOT.search(titulo):
            return True
        # El texto visible es el ultimo recurso: mas caro y mas propenso a
        # falsos positivos, por eso va despues de selector y titulo, y
        # acotado a lo que se ve, no al HTML completo.
        cuerpo = await pagina.evaluate("() => document.body?.innerText?.slice(0, 2000) || ''")
        return bool(_TEXTO_ANTIBOT.search(cuerpo))
    except Exception:
        return False


async def _motivo_terminal(pagina) -> str | None:
    """Aviso a mostrar si el muro llego a un estado que NO se resuelve
    esperando; None si todavia puede resolverse solo."""
    textos: list[str] = []
    # Cada lectura va en su propio try: el iframe de Turnstile es cross-origin
    # y su evaluate falla o desaparece a media carrera con facilidad. Metidos
    # en un solo try, ese fallo tiraba TAMBIEN el texto del documento
    # principal que ya se habia leido bien, y la deteccion nunca disparaba.
    try:
        textos.append(await pagina.evaluate("() => document.body?.innerText?.slice(0,2000) || ''"))
    except Exception:
        pass
    for marco in pagina.frames:
        if "challenges.cloudflare.com" not in (marco.url or ""):
            continue
        try:
            textos.append(
                await marco.evaluate("() => document.body?.innerText?.slice(0,500) || ''")
            )
        except Exception:
            continue

    completo = "\n".join(t for t in textos if t)
    if not completo:
        return None
    if _TERMINAL_INTERACTIVO.search(completo):
        return (
            "Verificación anti-bot INTERACTIVA (pide marcar una casilla). Esperar "
            "más no la resuelve: por diseño espera un clic humano. Cloudflare "
            "escala a este modo cuando desconfía del visitante, y una IP de Tor "
            "basta para eso. Con IP residencial o VPN casi nunca aparece."
        )
    if _TERMINAL_FALLIDO.search(completo):
        return (
            "Cloudflare no pudo completar su verificación y culpó a la "
            "configuración de red — que vía Tor es justo lo que ve. No se "
            "resuelve esperando ni reintentando; hace falta una IP residencial "
            "o VPN."
        )
    return None


async def _resolver_antibot(pagina, status: int | None = None) -> str | None:
    """Espera a que el desafio se resuelva solo. Devuelve None si paso (o si
    nunca hubo desafio), o el aviso a mostrar si no se pudo ver la pagina.

    No intenta enganar la deteccion: solo tiene paciencia. Si el sitio
    insiste, la captura se marca como lo que es - un muro, no la pagina -
    para que el historial no guarde un '200 OK' que en realidad no vio nada.
    """
    hay_muro = await _detectar_antibot(pagina)

    # Rechazo seco: sin desafio que esperar, esperar solo gasta tiempo.
    if not hay_muro:
        if status in _STATUS_RECHAZO:
            return (
                f"El sitio rechazó la petición de entrada (HTTP {status}), sin "
                "mostrar desafío. Es un bloqueo por IP: muchos sitios vetan las "
                "salidas de Tor por política. Esperar más no lo resuelve; hace "
                "falta una IP residencial o VPN."
            )
        return None

    # Se le da tiempo, pero revisando en cada vuelta si ya llego a un estado
    # terminal - asi un sitio que nunca va a pasar no se come los 45s de
    # cada pais. La gracia inicial evita creerle a un estado que parpadea.
    esperado = 0
    while esperado < _ESPERA_ANTIBOT_MS:
        await pagina.wait_for_timeout(1500)
        esperado += 1500
        if not await _detectar_antibot(pagina):
            return None
        if esperado >= _GRACIA_TERMINAL_MS:
            terminal = await _motivo_terminal(pagina)
            if terminal:
                return terminal

    return (
        f"Muro de verificación anti-bot: seguía ahí tras esperar "
        f"{_ESPERA_ANTIBOT_MS // 1000}s, así que la captura no es la página real. "
        "Suele pasar con Tor (sus IPs están marcadas como riesgo); una IP "
        "residencial o VPN normalmente lo evita. Se puede dar más margen con "
        "GEO_ESPERA_ANTIBOT_MS."
    )


async def _cerrar_consentimiento(pagina) -> None:
    """Best-effort, nunca lanza: cierra el aviso de cookies/consentimiento
    ANTES de la captura. Google (y la mayoria de sitios seseros) se lo
    muestra a CUALQUIER visitante de la UE/Reino Unido sin cookie de
    consentimiento previa - es obligatorio por RGPD/ley britanica, no
    deteccion de bot, y sale SIEMPRE desde esos paises, no a veces."""
    for intento in (
        lambda: pagina.locator(_BOTON_CMP).first.click(timeout=2500),
        lambda: pagina.get_by_role("button", name=_TEXTO_ACEPTAR).first.click(timeout=1500),
    ):
        try:
            await intento()
            await pagina.wait_for_timeout(400)
            return
        except Exception:
            continue


async def _revisar_uno(
    browser: Browser, url: str, pais: str, etiqueta: str, proveedor: str
) -> ResultadoPais:
    try:
        async with _salida(proveedor, pais) as proxy:
            contexto = await browser.new_context(proxy=proxy, viewport={"width": 1280, "height": 800})
            try:
                pagina = await contexto.new_page()
                respuesta = await pagina.goto(
                    url, wait_until="load", timeout=TIMEOUT_MS.get(proveedor, 25_000)
                )
                # Antes que el aviso de cookies: un muro anti-bot no tiene
                # banner que cerrar, y si se resuelve solo, la pagina real
                # que aparece detras si puede traerlo.
                aviso = await _resolver_antibot(
                    pagina, respuesta.status if respuesta else None
                )
                await _cerrar_consentimiento(pagina)
                await pagina.wait_for_timeout(ESPERA_EXTRA_MS)
                captura = await pagina.screenshot(type="jpeg", quality=70)
                return ResultadoPais(
                    pais=pais,
                    etiqueta=etiqueta,
                    status=respuesta.status if respuesta else None,
                    url_final=pagina.url,
                    screenshot_b64=base64.b64encode(captura).decode("ascii"),
                    aviso=aviso,
                )
            finally:
                await contexto.close()
    except Exception as e:
        # Playwright y Tor lanzan clases distintas segun falle DNS, el proxy,
        # el arranque o el timeout - cualquiera es "no se pudo revisar este
        # pais" y no debe tumbar el resto del lote.
        detalle = str(e) if not isinstance(e, ErrorTor) else f"Tor: {e}"
        return ResultadoPais(pais=pais, etiqueta=etiqueta, error=detalle)


async def revisar(
    url: str, paises: list[str] | None = None, proveedor: str | None = None
) -> list[ResultadoPais]:
    url = _validar_url(url)
    proveedor = proveedor or PROVEEDOR_DEFAULT
    if proveedor not in PROVEEDORES:
        raise ValueError(f"Proveedor no reconocido: {proveedor}")

    claves = paises or list(PAISES.keys())
    desconocidos = [c for c in claves if c not in PAISES]
    if desconocidos:
        raise ValueError(f"País(es) no reconocido(s): {', '.join(desconocidos)}")

    if proveedor == "proxy":
        _proxy_config()  # falla rapido si no hay credenciales
        sin_salida: dict[str, str] = {}
    else:
        if not tor_instalado():
            raise ErrorConfig("Tor no esta instalado (falta tools/tor/tor/tor.exe).")
        # Los paises sin nodo de salida se reportan uno por uno en vez de
        # tumbar el lote: es informacion util, no un error de la peticion.
        cobertura = paises_disponibles(claves)
        sin_salida = {
            cc: "Tor no tiene ningún nodo de salida en este país."
            for cc, info in cobertura.items()
            if not info["disponible"]
        }
        claves = [c for c in claves if c not in sin_salida]
        if claves:
            await calentar_cache()

    resultados_fijos = [
        ResultadoPais(pais=cc, etiqueta=PAISES[cc], error=motivo)
        for cc, motivo in sin_salida.items()
    ]
    if not claves:
        return resultados_fijos

    semaforo = asyncio.Semaphore(MAX_PARALELO)

    async def tarea(browser: Browser, pais: str) -> ResultadoPais:
        async with semaforo:
            return await _revisar_uno(browser, url, pais, PAISES[pais], proveedor)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=["--no-sandbox"])
        try:
            vivos = list(await asyncio.gather(*(tarea(browser, c) for c in claves)))
        finally:
            await browser.close()

    # Devolver en el orden que pidio el usuario, no en el que fueron quedando.
    por_pais = {r.pais: r for r in vivos + resultados_fijos}
    return [por_pais[c] for c in (paises or list(PAISES.keys())) if c in por_pais]


def guardar_capturas(lote_id: str, resultados: list[ResultadoPais]) -> None:
    """A disco, no a la DB - el historial guarda el registro, no la imagen
    (ver revisiones en db.py). Un jpg pesa demasiado para vivir en cada
    row de sqlite que se lee solo para mostrar texto."""
    con_captura = [r for r in resultados if r.screenshot_b64]
    if not con_captura:
        return
    destino = CAPTURAS_DIR / lote_id
    destino.mkdir(parents=True, exist_ok=True)
    for r in con_captura:
        (destino / f"{r.pais}.jpg").write_bytes(base64.b64decode(r.screenshot_b64))


def ruta_captura(lote_id: str, pais: str) -> Path | None:
    """None si el par no es valido o no hay archivo - nunca confiar en un
    lote_id/pais que viene crudo de la URL sin validar (path traversal)."""
    if pais not in PAISES or not _LOTE_ID_RE.fullmatch(lote_id):
        return None
    ruta = CAPTURAS_DIR / lote_id / f"{pais}.jpg"
    return ruta if ruta.is_file() else None
