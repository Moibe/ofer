"""Salida por pais via Tor - la alternativa gratis al proxy de paga.

Tor deja forzar el pais del nodo de SALIDA con `ExitNodes {cc}` +
`StrictNodes 1`. Esa config es por proceso, no por conexion, asi que cada
pais necesita su propia instancia de tor con su propio SocksPort y su
propio DataDirectory. Aqui se levantan bajo demanda y se apagan al
terminar la revision.

LIMITE IMPORTANTE (medido el 2026-08-13 sobre los 3200 exits activos de
la red real): Tor casi no tiene salidas en Latinoamerica.
    us=1122  de=410  es=9  gb=8      <- utilizables
    cr=2  mx=1  ar=1                 <- fragiles (un solo nodo, puede estar caido)
    co=br=in=ec=gt=bz=py=uy=0        <- imposibles, no existe salida
Por eso `paises_disponibles()` consulta la red en vivo y solo promete lo
que de verdad hay. Para Latinoamerica se necesita el proveedor de paga
(ver geocheck.py) o una VPN.

Dos aprendizajes que estan codificados aqui y no son obvios:

1. `Bootstrapped 100%` NO sirve como señal de "ya quedo": en pruebas el
   log se quedo en 50% y aun asi el SOCKS ya resolvia peticiones reales.
   La señal buena es intentar un CONNECT de verdad por el SOCKS (ver
   `_socks_responde`).
2. El primer arranque es lento (baja ~10k microdescriptores). Como ese
   material NO depende del pais, se calienta UNA vez en `_DIR_CACHE` y
   cada pais copia de ahi - asi solo se paga la espera larga la primera
   vez en la vida del proyecto, no una vez por pais.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

_RAIZ = Path(__file__).resolve().parent.parent
TOR_EXE = _RAIZ / "tools" / "tor" / "tor" / "tor.exe"
_GEOIP = _RAIZ / "tools" / "tor" / "data" / "geoip"
_GEOIP6 = _RAIZ / "tools" / "tor" / "data" / "geoip6"

_DIR_TOR = _RAIZ / "output" / "tor"
_DIR_CACHE = _DIR_TOR / "_cache"

# Cuantos nodos de salida debe tener un pais para ofrecerlo. Con 1 solo
# nodo el pais "existe" pero depende de que ese unico relay este vivo,
# no este bloqueado por el sitio, y no vaya lentisimo - se ofrece, pero
# marcado como fragil para que la UI lo pueda advertir.
MIN_EXITS_FIABLE = 5

# Con el cache tibio, un pais que SI tiene salida queda en ~6-10s. Un pais
# cuyo unico nodo esta muerto (medido con Argentina: 1 solo exit) nunca
# levanta y se come el timeout entero, retrasando todo el lote - por eso
# esto es corto a proposito, no generoso.
_TIMEOUT_ARRANQUE_S = 90
_TIMEOUT_CACHE_S = 240

# Respaldo por si onionoo no responde: medicion real del 2026-08-13.
_SNAPSHOT_EXITS = {
    "us": 1122, "nl": 610, "de": 410, "se": 344, "at": 123, "lu": 93,
    "fr": 70, "ro": 70, "no": 52, "sg": 33, "ua": 26, "is": 24,
    "ch": 20, "gb": 8, "es": 9, "ca": 15, "fi": 18, "pl": 12,
    "cz": 10, "it": 10, "cr": 2, "mx": 1, "ar": 1,
}

_cache_exits: tuple[float, dict[str, int]] | None = None
_TTL_EXITS_S = 3600


class ErrorTor(RuntimeError):
    """Tor no esta instalado, o no logro arrancar."""


def tor_instalado() -> bool:
    return TOR_EXE.exists()


def exits_por_pais(forzar: bool = False) -> dict[str, int]:
    """{codigo_pais: cuantos nodos de salida vivos}, consultado a la red real."""
    global _cache_exits
    if not forzar and _cache_exits and (time.time() - _cache_exits[0]) < _TTL_EXITS_S:
        return _cache_exits[1]
    url = (
        "https://onionoo.torproject.org/details"
        "?type=relay&flag=Exit&running=true&fields=country"
    )
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            datos = json.loads(r.read().decode("utf-8"))
        conteo: dict[str, int] = {}
        for relay in datos.get("relays", []):
            cc = relay.get("country")
            if cc:
                conteo[cc] = conteo.get(cc, 0) + 1
        if conteo:
            _cache_exits = (time.time(), conteo)
            return conteo
    except Exception:
        pass
    # Sin red o onionoo caido: mejor una foto vieja que no ofrecer nada.
    return dict(_SNAPSHOT_EXITS)


def paises_disponibles(candidatos: list[str]) -> dict[str, dict]:
    """Para cada pais pedido, si Tor puede sacarlo y que tan confiable es."""
    conteo = exits_por_pais()
    resultado = {}
    for cc in candidatos:
        n = conteo.get(cc, 0)
        resultado[cc] = {
            "exits": n,
            "disponible": n > 0,
            "fiable": n >= MIN_EXITS_FIABLE,
        }
    return resultado


def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _socks_responde(puerto: int, destino: str = "check.torproject.org") -> bool:
    """Sondeo real: handshake SOCKS5 + CONNECT a un host de afuera.

    Se prefiere esto sobre leer 'Bootstrapped 100%' del log porque en
    pruebas el log se quedaba corto mientras el SOCKS ya funcionaba.
    """
    try:
        with socket.create_connection(("127.0.0.1", puerto), timeout=10) as s:
            s.settimeout(15)
            s.sendall(b"\x05\x01\x00")  # v5, 1 metodo, sin auth
            if s.recv(2) != b"\x05\x00":
                return False
            host = destino.encode()
            s.sendall(b"\x05\x01\x00\x03" + bytes([len(host)]) + host + (443).to_bytes(2, "big"))
            resp = s.recv(4)
            return len(resp) >= 2 and resp[0] == 0x05 and resp[1] == 0x00
    except Exception:
        return False


def _escribir_torrc(ruta: Path, puerto: int, datadir: Path, pais: str | None) -> None:
    lineas = [
        f"SocksPort {puerto}",
        f"DataDirectory {datadir.as_posix()}",
        f"GeoIPFile {_GEOIP.as_posix()}",
        f"GeoIPv6File {_GEOIP6.as_posix()}",
        # Sin esto Tor puede tardar mucho mas en dar el primer circuito util.
        "AvoidDiskWrites 1",
    ]
    if pais:
        lineas += [f"ExitNodes {{{pais}}}", "StrictNodes 1"]
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")


def _sembrar_desde_cache(datadir: Path) -> None:
    """Copia el consenso ya bajado (que no depende del pais) al datadir nuevo."""
    if not _DIR_CACHE.exists():
        return
    datadir.mkdir(parents=True, exist_ok=True)
    for archivo in _DIR_CACHE.glob("cached-*"):
        destino = datadir / archivo.name
        if not destino.exists():
            try:
                shutil.copy2(archivo, destino)
            except OSError:
                pass


def _hay_cache() -> bool:
    return _DIR_CACHE.exists() and any(_DIR_CACHE.glob("cached-microdesc-consensus"))


async def calentar_cache() -> None:
    """Baja UNA vez el consenso de Tor, para que cada pais no lo baje aparte."""
    if _hay_cache():
        return
    _DIR_CACHE.mkdir(parents=True, exist_ok=True)
    puerto = _puerto_libre()
    torrc = _DIR_CACHE / "torrc"
    _escribir_torrc(torrc, puerto, _DIR_CACHE, pais=None)
    log = open(_DIR_CACHE / "tor.log", "ab")
    proc = subprocess.Popen(
        [str(TOR_EXE), "-f", str(torrc)],
        stdout=log, stderr=log,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        limite = time.monotonic() + _TIMEOUT_CACHE_S
        while time.monotonic() < limite:
            if proc.poll() is not None:
                raise ErrorTor("tor se cerro solo mientras calentaba el cache.")
            if await asyncio.to_thread(_socks_responde, puerto):
                return
            await asyncio.sleep(2)
        raise ErrorTor("Tor no logro conectarse a la red al calentar el cache.")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


def _powershell() -> str:
    """Ruta absoluta a powershell.exe.

    Por nombre pelado no siempre se resuelve: si al backend lo arranca algo
    cuyo PATH no trae System32 (pasa al lanzarlo desde Git Bash), sale
    FileNotFoundError y la limpieza fallaba en silencio.
    """
    ruta = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )
    return str(ruta) if ruta.exists() else "powershell"


def limpiar_huerfanos() -> int:
    """Mata tor.exe de ESTE proyecto que hayan quedado sueltos.

    `InstanciaTor` apaga lo suyo al salir, pero si al backend lo matan a la
    fuerza (taskkill /F sin /T, que es justo como se reinicia en dev) los
    tor hijos sobreviven: cada uno se queda con ~90MB y su puerto. Sin esto
    se van acumulando entre reinicio y reinicio.

    Filtra por la ruta del ejecutable para no tocar un Tor Browser u otro
    tor que el usuario tenga corriendo por su cuenta.
    """
    if not tor_instalado():
        return 0
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='tor.exe'\" | "
        f"Where-Object {{ $_.ExecutablePath -eq '{TOR_EXE}' }} | "
        "ForEach-Object { $_.ProcessId }"
    )
    try:
        salida = subprocess.run(
            [_powershell(), "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return 0
    matados = 0
    for linea in salida.split():
        if linea.strip().isdigit():
            try:
                subprocess.run(
                    ["taskkill", "/F", "/PID", linea.strip()],
                    capture_output=True, timeout=15,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                matados += 1
            except (subprocess.SubprocessError, OSError):
                pass
    return matados


class InstanciaTor:
    """Un tor dedicado a un pais. Se usa como `async with`."""

    def __init__(self, pais: str):
        self.pais = pais
        self.puerto = _puerto_libre()
        self._datadir = _DIR_TOR / pais
        self._proc: subprocess.Popen | None = None
        self._log = None

    @property
    def socks_url(self) -> str:
        return f"socks5://127.0.0.1:{self.puerto}"

    async def __aenter__(self) -> "InstanciaTor":
        if not tor_instalado():
            raise ErrorTor(f"No encuentro tor.exe en {TOR_EXE}.")
        self._datadir.mkdir(parents=True, exist_ok=True)
        _sembrar_desde_cache(self._datadir)
        torrc = self._datadir / "torrc"
        _escribir_torrc(torrc, self.puerto, self._datadir, self.pais)
        self._log = open(self._datadir / "tor.log", "ab")
        self._proc = subprocess.Popen(
            [str(TOR_EXE), "-f", str(torrc)],
            stdout=self._log, stderr=self._log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        limite = time.monotonic() + _TIMEOUT_ARRANQUE_S
        while time.monotonic() < limite:
            if self._proc.poll() is not None:
                raise ErrorTor(
                    f"tor se cerro solo para '{self.pais}' "
                    f"(revisa {self._datadir / 'tor.log'})."
                )
            if await asyncio.to_thread(_socks_responde, self.puerto):
                return self
            await asyncio.sleep(2)
        raise ErrorTor(
            f"Tor no consiguio salida por '{self.pais}' en {_TIMEOUT_ARRANQUE_S}s "
            "(puede que no haya nodos de salida vivos en ese pais)."
        )

    async def __aexit__(self, *_exc) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                await asyncio.to_thread(self._proc.wait, 10)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if self._log:
            self._log.close()
