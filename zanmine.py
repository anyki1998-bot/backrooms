#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Zanmine Server Manager V3.1
Creador: zanderEivans

Menú para instalar y manejar servidores Minecraft en GitHub Codespaces con Playit.
Permite elegir versión de Minecraft y tipo de servidor: Vanilla, Forge, NeoForge o Fabric.
Incluye backups para mover el mundo/mods/config a otra cuenta/Codespace y analizador de errores.

Uso:
  python3 zanmine_server_manager_v3.py

Playit debe apuntar a 127.0.0.1:25565.
Mantiene online-mode=true por defecto.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import time
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path

BRAND_NAME = "Zanmine"
CREATOR = "zanderEivans"

BASE_DIR = Path(__file__).resolve().parent
SERVERS_ROOT = BASE_DIR / "zanmine_servers"
BACKUPS_DIR = BASE_DIR / "zanmine_backups"
CURRENT_FILE = BASE_DIR / ".zanmine_current.json"

PORT = 25565
DEFAULT_MEMORY = "4G"

MOJANG_MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
FORGE_METADATA = "https://maven.minecraftforge.net/net/minecraftforge/forge/maven-metadata.xml"
NEOFORGE_METADATA = "https://maven.neoforged.net/releases/net/neoforged/neoforge/maven-metadata.xml"
FABRIC_INSTALLER_METADATA = "https://maven.fabricmc.net/net/fabricmc/fabric-installer/maven-metadata.xml"
PLAYIT_DAEMON_URL = "https://github.com/playit-cloud/playit-agent/releases/latest/download/playit-linux-amd64"
PLAYIT_CLI_URL = "https://github.com/playit-cloud/playit-agent/releases/latest/download/playit-cli-linux-amd64"

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 ZanmineServerManager/3.1 (+https://github.com/codespaces)",
    "Accept": "*/*",
}


# ------------------------- utilidades base -------------------------

def run(cmd, cwd=None, check=False):
    print(f"\n$ {' '.join(cmd) if isinstance(cmd, list) else cmd}\n")
    return subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), check=check)


def pause():
    input("\nPresiona ENTER para volver al menú...")


def safe_name(text: str) -> str:
    text = text.strip().lower().replace(" ", "_")
    return re.sub(r"[^a-z0-9._-]+", "_", text)


def http_request(url: str):
    return urllib.request.Request(url, headers=HTTP_HEADERS)


def http_read_bytes(url: str, timeout=60):
    with urllib.request.urlopen(http_request(url), timeout=timeout) as r:
        return r.read(), dict(r.headers)


def http_read_text(url: str, timeout=60):
    try:
        data, _ = http_read_bytes(url, timeout=timeout)
        return data.decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as e:
        # Algunos servidores bloquean urllib con 403. En Codespaces curl suele pasar bien.
        if e.code in (403, 429, 503) and shutil.which("curl"):
            res = subprocess.run([
                "curl", "-L", "--fail", "--silent", "--show-error",
                "-A", HTTP_HEADERS["User-Agent"], url
            ], capture_output=True, text=True)
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout
        raise


def download(url: str, dest: Path):
    print(f"Descargando:\n{url}\n→ {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(http_request(url), timeout=120) as r, open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = r.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total:
                    pct = done * 100 // total
                    print(f"\r{pct}%", end="", flush=True)
        print("\nDescarga terminada.")
        return
    except urllib.error.HTTPError as e:
        print(f"Descarga con Python falló: HTTP {e.code}. Probando método alternativo con curl/wget...")
    except Exception as e:
        print(f"Descarga con Python falló: {e}. Probando método alternativo con curl/wget...")

    if shutil.which("curl"):
        res = run(["curl", "-L", "--fail", "-A", HTTP_HEADERS["User-Agent"], "-o", str(dest), url], check=False)
        if res.returncode == 0 and dest.exists() and dest.stat().st_size > 0:
            print("Descarga terminada con curl.")
            return
    if shutil.which("wget"):
        res = run(["wget", "--user-agent", HTTP_HEADERS["User-Agent"], "-O", str(dest), url], check=False)
        if res.returncode == 0 and dest.exists() and dest.stat().st_size > 0:
            print("Descarga terminada con wget.")
            return
    raise RuntimeError("No se pudo descargar el archivo. Revisa internet/URL o intenta otra build.")


def make_executable(path: Path):
    if path.exists():
        path.chmod(path.stat().st_mode | stat.S_IEXEC)


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def current_server_info():
    return read_json(CURRENT_FILE, {}) or {}


def current_server_dir():
    info = current_server_info()
    folder = info.get("folder")
    if folder:
        name = Path(folder).name
        if name and name not in (".", ".."):
            return SERVERS_ROOT / name
    return None


def set_current_server(server_dir: Path, mc_version: str, server_type: str):
    write_json(CURRENT_FILE, {
        "brand": BRAND_NAME,
        "creator": CREATOR,
        "folder": server_dir.name,
        "mc_version": mc_version,
        "server_type": server_type,
        "updated_at": datetime.now().isoformat(timespec="seconds")
    })


def fetch_xml_versions(url: str):
    xml_text = http_read_text(url)
    root = ET.fromstring(xml_text.encode("utf-8"))
    return [v.text for v in root.findall("./versioning/versions/version") if v.text]


def version_sort_key(v: str):
    nums = [int(x) for x in re.findall(r"\d+", v)]
    beta = 0 if "beta" in v.lower() else 1
    return nums + [beta]


# ------------------------- Java -------------------------

def check_java():
    print("Revisando Java...")
    res = subprocess.run(["java", "-version"], capture_output=True, text=True)
    out = (res.stdout + res.stderr).strip()
    if res.returncode != 0:
        print("Java no está instalado o no está en PATH.")
        return False
    print(out)
    return True


def install_java_21():
    print("Intentando instalar OpenJDK 21 con apt. En Codespaces normalmente funciona con sudo.")
    run("sudo apt-get update && sudo apt-get install -y openjdk-21-jre-headless", check=False)
    check_java()


# ------------------------- versiones Minecraft Vanilla -------------------------

def fetch_mojang_manifest():
    return json.loads(http_read_text(MOJANG_MANIFEST))


def list_minecraft_releases(limit=100):
    manifest = fetch_mojang_manifest()
    releases = [v for v in manifest["versions"] if v.get("type") == "release"]
    print(f"\n=== Últimas {min(limit, len(releases))} versiones release de Minecraft Java ===")
    for v in releases[:limit]:
        print(f"- {v['id']}")
    print("\nPuedes escribir una de esas versiones. Ejemplo: 1.20.1")


def get_vanilla_server_url(mc_version: str):
    manifest = fetch_mojang_manifest()
    version_item = next((v for v in manifest["versions"] if v["id"] == mc_version), None)
    if not version_item:
        raise RuntimeError(f"No encontré Minecraft {mc_version} en el manifest oficial.")

    version_json = json.loads(http_read_text(version_item["url"]))

    server = version_json.get("downloads", {}).get("server", {})
    url = server.get("url")
    if not url:
        raise RuntimeError(f"La versión {mc_version} no tiene server.jar oficial en Mojang.")
    return url


# ------------------------- Forge -------------------------

def fetch_forge_versions():
    return fetch_xml_versions(FORGE_METADATA)


def fetch_forge_builds_from_file_site(mc_version: str):
    # Fallback oficial cuando el Maven bloquea 403.
    # Ejemplo: https://files.minecraftforge.net/net/minecraftforge/forge/index_1.20.1.html
    url = f"https://files.minecraftforge.net/net/minecraftforge/forge/index_{mc_version}.html"
    try:
        html = http_read_text(url)
    except Exception:
        return []
    # La página lista versiones tipo 47.4.20; la build completa es 1.20.1-47.4.20
    found = re.findall(r">\s*(\d+\.\d+\.\d+)\s*<", html)
    builds = [f"{mc_version}-{v}" for v in found]
    return sorted(list(dict.fromkeys(builds)), key=version_sort_key)


def find_forge_builds(mc_version: str):
    builds = []
    try:
        versions = fetch_forge_versions()
        builds = [v for v in versions if v.startswith(mc_version + "-")]
    except Exception as e:
        print(f"No pude leer Forge Maven metadata automáticamente: {e}")
        print("Probando la página oficial de descargas de Forge...")
    if not builds:
        builds = fetch_forge_builds_from_file_site(mc_version)
    return sorted(builds, key=version_sort_key)


def choose_forge_build(mc_version: str):
    builds = find_forge_builds(mc_version)
    if not builds:
        print(f"No encontré builds automáticas de Forge para Minecraft {mc_version}.")
        if mc_version == "1.20.1":
            print("Para 1.20.1 puedes probar esta build conocida: 1.20.1-47.4.20")
        manual = input("Build Forge exacta, ejemplo 1.20.1-47.4.20, o ENTER para cancelar: ").strip()
        if not manual:
            raise RuntimeError("Cancelado. Para esa versión prueba Vanilla, Fabric o NeoForge.")
        return manual

    latest = builds[-1]
    print(f"Forge compatible encontrado para Minecraft {mc_version}: {latest}")
    use_latest = input("¿Usar esta última build? [S/n]: ").strip().lower()
    if use_latest in ("", "s", "si", "sí", "y", "yes"):
        return latest

    print("\nÚltimas builds Forge encontradas:")
    for b in builds[-40:]:
        print(f"- {b}")
    manual = input("Escribe la build Forge exacta: ").strip()
    if manual in builds:
        return manual
    raise RuntimeError("Build Forge inválida para esa versión.")


# ------------------------- NeoForge -------------------------

def fetch_neoforge_versions():
    return fetch_xml_versions(NEOFORGE_METADATA)


def neoforge_prefixes_for_mc(mc_version: str):
    parts = mc_version.split(".")
    if len(parts) < 2 or parts[0] != "1":
        return []
    minor = parts[1]
    patch = parts[2] if len(parts) >= 3 else "0"
    return [f"{minor}.{patch}."]


def find_neoforge_builds(mc_version: str):
    versions = fetch_neoforge_versions()
    prefixes = neoforge_prefixes_for_mc(mc_version)
    matches = [v for v in versions if any(v.startswith(p) for p in prefixes)]
    return sorted(matches, key=version_sort_key)


def choose_neoforge_build(mc_version: str):
    builds = find_neoforge_builds(mc_version)
    if builds:
        latest = builds[-1]
        print(f"NeoForge compatible encontrado para Minecraft {mc_version}: {latest}")
        use_latest = input("¿Usar esta última build? [S/n]: ").strip().lower()
        if use_latest in ("", "s", "si", "sí", "y", "yes"):
            return latest

        print("\nÚltimas builds NeoForge encontradas:")
        for b in builds[-40:]:
            print(f"- {b}")
        manual = input("Escribe la build NeoForge exacta: ").strip()
        if manual in builds:
            return manual
        raise RuntimeError("Build NeoForge inválida para esa versión.")

    print(f"No encontré build automática de NeoForge para Minecraft {mc_version}.")
    print("Para 1.20.1 casi siempre conviene Forge, no NeoForge.")
    manual = input("Build NeoForge exacta, ejemplo 21.8.47, o ENTER para cancelar: ").strip()
    if not manual:
        raise RuntimeError("Cancelado. Para esa versión prueba Vanilla, Fabric o Forge.")
    return manual


# ------------------------- Fabric -------------------------

def fetch_fabric_installer_versions():
    return fetch_xml_versions(FABRIC_INSTALLER_METADATA)


def latest_fabric_installer_version():
    versions = fetch_fabric_installer_versions()
    versions = sorted(versions, key=version_sort_key)
    if not versions:
        raise RuntimeError("No encontré versiones del Fabric Installer.")
    return versions[-1]


# ------------------------- instalación servidor -------------------------

def build_server_dir(mc_version: str, server_type: str):
    name = f"{BRAND_NAME}_{server_type}_{mc_version}"
    return SERVERS_ROOT / safe_name(name)


def accept_eula(server_dir: Path = None):
    server_dir = server_dir or current_server_dir()
    if not server_dir:
        print("Primero instala o selecciona un servidor.")
        return
    server_dir.mkdir(parents=True, exist_ok=True)
    if input("¿Aceptas https://aka.ms/MinecraftEULA para este servidor? [s/N] ").strip().lower() not in ("sí","si","s"):
        print("No se modificó la EULA.")
        return
    (server_dir / "eula.txt").write_text("eula=true\n", encoding="utf-8")
    print(f"EULA aceptado en {server_dir / 'eula.txt'}")


def configure_server_properties(server_dir: Path = None, mc_version: str = None, server_type: str = None):
    server_dir = server_dir or current_server_dir()
    info = current_server_info()
    mc_version = mc_version or info.get("mc_version", "")
    server_type = server_type or info.get("server_type", "")
    if not server_dir:
        print("Primero instala o selecciona un servidor.")
        return

    props = server_dir / "server.properties"
    data = {}
    if props.exists():
        for line in props.read_text(encoding="utf-8", errors="ignore").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                data[k.strip()] = v.strip()

    data["server-ip"] = ""
    data["server-port"] = str(PORT)
    data.setdefault("motd", f"{BRAND_NAME} | Creador: {CREATOR} | {server_type} {mc_version}")
    data["online-mode"] = data.get("online-mode", "true")

    props.write_text("\n".join([f"{k}={v}" for k, v in data.items()]) + "\n", encoding="utf-8")
    print("server.properties configurado:")
    print(f"  motd={data['motd']}")
    print("  server-ip=")
    print(f"  server-port={PORT}")
    print(f"  online-mode={data['online-mode']}")


def create_start_scripts(server_dir: Path, server_type: str):
    sh = server_dir / "start.sh"
    if server_type == "vanilla":
        cmd = f"java -Xmx{DEFAULT_MEMORY} -Xms{DEFAULT_MEMORY} -jar server.jar nogui"
    elif server_type == "fabric":
        cmd = f"java -Xmx{DEFAULT_MEMORY} -Xms{DEFAULT_MEMORY} -jar fabric-server-launch.jar nogui"
    else:
        cmd = "./run.sh nogui"

    sh.write_text(
        "#!/usr/bin/env bash\n"
        "cd \"$(dirname \"$0\")\"\n"
        f"{cmd}\n",
        encoding="utf-8"
    )
    make_executable(sh)

    readme = server_dir / "ZANMINE_INFO.txt"
    readme.write_text(
        f"{BRAND_NAME}\n"
        f"Creador: {CREATOR}\n"
        f"Tipo: {server_type}\n"
        f"Puerto local: {PORT}\n"
        f"Playit local: 127.0.0.1:{PORT}\n"
        f"Si falla, usa el menú: Analizar último error/crash.\n",
        encoding="utf-8"
    )


def install_vanilla(mc_version: str):
    server_dir = build_server_dir(mc_version, "vanilla")
    server_dir.mkdir(parents=True, exist_ok=True)
    check_java()

    url = get_vanilla_server_url(mc_version)
    jar_path = server_dir / "server.jar"
    if not jar_path.exists():
        download(url, jar_path)
    else:
        print(f"Ya existe: {jar_path}")

    create_start_scripts(server_dir, "vanilla")
    accept_eula(server_dir)
    configure_server_properties(server_dir, mc_version, "vanilla")
    set_current_server(server_dir, mc_version, "vanilla")
    print(f"\nVanilla {mc_version} instalado en: {server_dir}")


def install_forge(mc_version: str):
    server_dir = build_server_dir(mc_version, "forge")
    server_dir.mkdir(parents=True, exist_ok=True)
    check_java()

    build = choose_forge_build(mc_version)
    installer_name = f"forge-{build}-installer.jar"
    installer_url = f"https://maven.minecraftforge.net/net/minecraftforge/forge/{build}/{installer_name}"
    installer_path = server_dir / installer_name

    if not installer_path.exists():
        download(installer_url, installer_path)
    else:
        print(f"Ya existe: {installer_path}")

    print("Instalando servidor Forge...")
    res = run(["java", "-jar", installer_path.name, "--installServer"], cwd=server_dir)
    if res.returncode != 0:
        print("El instalador terminó con error. Analizando...")
        analyze_server_errors(server_dir)
        return

    create_start_scripts(server_dir, "forge")
    accept_eula(server_dir)
    configure_server_properties(server_dir, mc_version, "forge")
    set_current_server(server_dir, mc_version, "forge")
    print(f"\nForge {build} para Minecraft {mc_version} instalado en: {server_dir}")


def install_neoforge(mc_version: str):
    server_dir = build_server_dir(mc_version, "neoforge")
    server_dir.mkdir(parents=True, exist_ok=True)
    check_java()

    build = choose_neoforge_build(mc_version)
    installer_name = f"neoforge-{build}-installer.jar"
    installer_url = f"https://maven.neoforged.net/releases/net/neoforged/neoforge/{build}/{installer_name}"
    installer_path = server_dir / installer_name

    if not installer_path.exists():
        download(installer_url, installer_path)
    else:
        print(f"Ya existe: {installer_path}")

    print("Instalando servidor NeoForge...")
    res = run(["java", "-jar", installer_path.name, "--installServer"], cwd=server_dir)
    if res.returncode != 0:
        print("El instalador terminó con error. Analizando...")
        analyze_server_errors(server_dir)
        return

    create_start_scripts(server_dir, "neoforge")
    accept_eula(server_dir)
    configure_server_properties(server_dir, mc_version, "neoforge")
    set_current_server(server_dir, mc_version, "neoforge")
    print(f"\nNeoForge {build} para Minecraft {mc_version} instalado en: {server_dir}")


def install_fabric(mc_version: str):
    server_dir = build_server_dir(mc_version, "fabric")
    server_dir.mkdir(parents=True, exist_ok=True)
    check_java()

    installer_version = latest_fabric_installer_version()
    installer_name = f"fabric-installer-{installer_version}.jar"
    installer_url = f"https://maven.fabricmc.net/net/fabricmc/fabric-installer/{installer_version}/{installer_name}"
    installer_path = server_dir / installer_name

    if not installer_path.exists():
        download(installer_url, installer_path)
    else:
        print(f"Ya existe: {installer_path}")

    print(f"Instalando servidor Fabric para Minecraft {mc_version}...")
    res = run(["java", "-jar", installer_path.name, "server", "-mcversion", mc_version, "-downloadMinecraft"], cwd=server_dir)
    if res.returncode != 0:
        print("El instalador terminó con error. Analizando...")
        analyze_server_errors(server_dir)
        return

    if not (server_dir / "fabric-server-launch.jar").exists():
        possible = list(server_dir.glob("fabric-server*.jar"))
        if possible:
            shutil.copy2(possible[0], server_dir / "fabric-server-launch.jar")

    create_start_scripts(server_dir, "fabric")
    accept_eula(server_dir)
    configure_server_properties(server_dir, mc_version, "fabric")
    set_current_server(server_dir, mc_version, "fabric")
    print(f"\nFabric {mc_version} instalado en: {server_dir}")
    print("Recuerda: muchos mods Fabric necesitan Fabric API dentro de la carpeta mods.")


def install_server_menu():
    print("\n=== Instalar servidor Zanmine ===")
    print("1) Vanilla")
    print("2) Forge")
    print("3) NeoForge")
    print("4) Fabric")
    t = input("Elige tipo: ").strip()
    mapping = {"1": "vanilla", "2": "forge", "3": "neoforge", "4": "fabric"}
    server_type = mapping.get(t)
    if not server_type:
        print("Tipo inválido.")
        return

    show = input("¿Mostrar últimas versiones release disponibles? [s/N]: ").strip().lower()
    if show in ("s", "si", "sí", "y", "yes"):
        list_minecraft_releases(limit=100)

    mc_version = input("Escribe versión de Minecraft, ejemplo 1.20.1: ").strip()
    if not mc_version:
        print("No escribiste versión.")
        return

    if server_type == "vanilla":
        install_vanilla(mc_version)
    elif server_type == "forge":
        install_forge(mc_version)
    elif server_type == "neoforge":
        install_neoforge(mc_version)
    elif server_type == "fabric":
        install_fabric(mc_version)


def select_existing_server():
    if not SERVERS_ROOT.exists():
        print("No hay carpeta zanmine_servers todavía.")
        return
    servers = [p for p in SERVERS_ROOT.iterdir() if p.is_dir()]
    if not servers:
        print("No hay servidores instalados.")
        return

    print("\n=== Servidores instalados ===")
    for i, p in enumerate(servers, start=1):
        print(f"{i}) {p.name}")
    n = input("Elige servidor: ").strip()
    if not n.isdigit() or not (1 <= int(n) <= len(servers)):
        print("Opción inválida.")
        return

    selected = servers[int(n) - 1]
    name = selected.name.lower()
    if "neoforge" in name:
        server_type = "neoforge"
    elif "forge" in name:
        server_type = "forge"
    elif "fabric" in name:
        server_type = "fabric"
    elif "vanilla" in name:
        server_type = "vanilla"
    else:
        server_type = "desconocido"
    m = re.search(r"(\d+\.\d+(?:\.\d+)?)", name)
    mc_version = m.group(1) if m else "desconocida"
    set_current_server(selected, mc_version, server_type)
    print(f"Servidor actual seleccionado: {selected}")


def world_busy(folder):
    import fcntl
    props = folder / "server.properties"
    level = "world"
    if props.exists():
        match = re.search(r"(?m)^level-name\s*=\s*(.+)$", props.read_text(errors="replace"))
        if match:
            level = match[1].strip()
    lock = folder / level / "session.lock"
    if not lock.exists():
        return False
    try:
        with lock.open("r+b") as f:
            fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Mundo ocupado. Escribe stop en la consola original y espera el cierre. No borres session.lock.")
        return True
    return False


def check_mods(folder):
    ids = set()
    for name in list_mod_jars(folder):
        try:
            with zipfile.ZipFile(folder / "mods" / name) as jar:
                for meta in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
                    if meta in jar.namelist():
                        data = jar.read(meta).decode(errors="replace")
                        for block in re.findall(r"(?ms)^\s*\[\[mods\]\](.*?)(?=^\s*\[|\Z)", data):
                            ids.update(re.findall(r"""(?m)^\s*modId\s*=\s*["']([^"']+)""", block))
        except zipfile.BadZipFile:
            print("JAR dañado:", name)
            return False
    if "forgematica" in ids and "mafglib" not in ids:
        print("No detecté MaFgLib. Tu registro de Forgematica pide MaFgLib 0.4 o superior. Si solo lo usas en el cliente, mueve Forgematica fuera de mods del servidor.")
        return input("¿Continuar de todos modos? [s/N] ").strip().lower() == "s"
    return True


def start_server():
    import fcntl
    with (BASE_DIR / ".zanmine.lock").open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Zanmine ya inició un servidor en este repositorio. Usa stop en la consola original.")
            return
        launch_server()


def launch_server():
    server_dir = current_server_dir()
    if not server_dir or not server_dir.exists():
        print("No hay servidor actual. Instala o selecciona uno primero.")
        return

    run_sh = server_dir / "run.sh"
    start_sh = server_dir / "start.sh"

    if world_busy(server_dir) or not check_mods(server_dir):
        return
    if run_sh.exists():
        make_executable(run_sh)
    log = server_dir / "logs/latest.log"
    previous = log.stat().st_mtime_ns if log.exists() else None
    print("Iniciando servidor. Para parar correctamente, escribe: stop")
    if start_sh.exists():
        make_executable(start_sh)
        res = run(["./start.sh"], cwd=server_dir)
    elif run_sh.exists():
        make_executable(run_sh)
        res = run(["./run.sh", "nogui"], cwd=server_dir)
    else:
        print("No encontré start.sh ni run.sh.")
        print("JARs encontrados:")
        for j in server_dir.glob("*.jar"):
            print(f"- {j.name}")
        return

    failed = log.exists() and log.stat().st_mtime_ns != previous and "failed to start the minecraft server" in read_tail(log).lower()
    if failed or res.returncode != 0:
        print("\nEl servidor se cerró con error. Analizando logs...")
        analyze_server_errors(server_dir)
    else:
        print("\nEl servidor se cerró. Si escribiste stop, eso es normal.")


# ------------------------- Analizador de errores -------------------------

def latest_file(paths):
    files = []
    for p in paths:
        files.extend([x for x in p.glob("*") if x.is_file()])
    if not files:
        return None
    return max(files, key=lambda x: x.stat().st_mtime)


def read_tail(path: Path, max_chars=90000):
    if not path or not path.exists():
        return ""
    data = path.read_text(encoding="utf-8", errors="ignore")
    return data[-max_chars:]


def list_mod_jars(server_dir: Path):
    mods_dir = server_dir / "mods"
    if not mods_dir.exists():
        return []
    return sorted([p.name for p in mods_dir.glob("*.jar")])


def guess_mod_from_text(text: str, mod_jars):
    guesses = []

    # Rutas directas a mods/*.jar
    for m in re.findall(r"mods[/\\]([^/\\\s]+?\.jar)", text, flags=re.I):
        if m not in guesses:
            guesses.append(m)

    # Nombres dentro de archivos instalados
    lower = text.lower()
    for jar in mod_jars:
        base = jar.lower().replace(".jar", "")
        tokens = re.split(r"[-_+.]", base)
        strong = [t for t in tokens if len(t) >= 5 and not t.isdigit() and t not in ("fabric", "forge", "neoforge", "minecraft", "server")]
        if jar.lower() in lower or any(t in lower for t in strong[:3]):
            if jar not in guesses:
                guesses.append(jar)

    # Mod id en errores comunes
    ids = []
    patterns = [
        r"Mod ID:\s*([a-z0-9_\-.]+)",
        r"modid[=: ]+([a-z0-9_\-.]+)",
        r"'([a-z0-9_\-.]+)'\s+requires",
        r"Mod\s+([a-z0-9_\-.]+)\s+requires",
        r"Could not find required mod:\s*([a-z0-9_\-.]+)",
        r"requires\s+([a-z0-9_\-.]+)\s+@",
    ]
    for pat in patterns:
        for x in re.findall(pat, text, flags=re.I):
            if x and x.lower() not in ("java", "minecraft", "forge", "fabric", "neoforge"):
                ids.append(x)
    return guesses[:8], list(dict.fromkeys(ids))[:8]


def print_fix(title, problem, fix):
    print("\n" + "=" * 58)
    print(f"PROBLEMA: {title}")
    print("-" * 58)
    print(problem)
    print("\nQUÉ HACER:")
    print(fix)


def analyze_server_errors(server_dir: Path = None):
    server_dir = server_dir or current_server_dir()
    if not server_dir or not server_dir.exists():
        print("No hay servidor actual para analizar.")
        return

    log_path = server_dir / "logs" / "latest.log"
    crash_path = latest_file([server_dir / "crash-reports"]) if (server_dir / "crash-reports").exists() else None
    playit_log = BASE_DIR / "playit.log"

    log_text = read_tail(log_path)
    crash_text = read_tail(crash_path) if crash_path else ""
    playit_text = read_tail(playit_log, max_chars=25000)
    text = crash_text + "\n" + log_text
    mod_jars = list_mod_jars(server_dir)
    mod_guesses, mod_ids = guess_mod_from_text(text, mod_jars)

    print("\n=== Analizador Zanmine de errores ===")
    print(f"Servidor: {server_dir}")
    print(f"latest.log: {log_path if log_path.exists() else 'no existe'}")
    print(f"crash report: {crash_path if crash_path else 'no existe'}")
    print(f"Mods encontrados en /mods: {len(mod_jars)}")

    if not text.strip():
        print("No encontré logs/crash para analizar. Intenta iniciar el servidor una vez y vuelve a esta opción.")
        return

    if "already locked" in log_text.lower() and "session.lock" in log_text.lower():
        print_fix("Mundo ocupado", "Otra instancia tenía abierto el mundo.", "Escribe stop en su consola y espera a que termine. No borres session.lock.")
        return
    if "forgematica requires mafglib" in text.lower():
        print_fix("Forgematica", "Falta MaFgLib o su versión es incompatible.", "Revisa MaFgLib 0.4+ para tu versión o retira Forgematica del servidor si solo se usa en el cliente.")
        return
    low = text.lower()
    found = False

    if "failed to bind to port" in low or "address already in use" in low:
        found = True
        print_fix(
            "Puerto ocupado",
            "El puerto 25565 ya está usado por otro proceso o quedó un servidor abierto.",
            "Escribe stop en la consola del servidor que ocupa el puerto.\nLuego vuelve a iniciar el servidor."
        )

    if "unsupportedclassversionerror" in low or "has been compiled by a more recent version" in low:
        found = True
        print_fix(
            "Java incorrecto para esa versión/mod",
            "Un mod o el servidor pide una versión de Java distinta.",
            "Para Minecraft 1.20.5+ normalmente usa Java 21. Para 1.18 a 1.20.4 normalmente Java 17 va mejor.\nEn Codespaces puedes probar instalar Java 21 desde el menú. Si tienes Java 25 y un mod falla, prueba Java 21."
        )

    if "outofmemoryerror" in low or "java heap space" in low:
        found = True
        print_fix(
            "Falta memoria RAM",
            "El servidor se quedó sin memoria.",
            f"Abre el archivo start.sh o user_jvm_args.txt y sube la memoria. Ejemplo: -Xmx6G -Xms4G. Ahora está pensado en {DEFAULT_MEMORY}."
        )

    if "duplicate mods" in low or "duplicate mod" in low or "found duplicate mods" in low:
        found = True
        print_fix(
            "Mods duplicados",
            "Hay dos jars del mismo mod o dos versiones del mismo mod en /mods.",
            "Entra a la carpeta mods y deja solo una versión por mod. Si ves, por ejemplo, sodium-0.5 y sodium-0.6, elimina la antigua."
        )

    dependency_words = [
        "requires", "missing", "dependency", "dependencies", "modloadingexception",
        "could not find required mod", "requires version", "incompatible mod set"
    ]
    if any(w in low for w in dependency_words):
        found = True
        extra = ""
        if mod_ids:
            extra += "\nMod IDs detectados: " + ", ".join(mod_ids)
        if mod_guesses:
            extra += "\nJARs sospechosos: " + ", ".join(mod_guesses)
        print_fix(
            "Falta dependencia o hay versión incompatible",
            "Un mod necesita otro mod, o el mod no es para esta versión/loaders." + extra,
            "Revisa el mensaje de arriba. Solución común:\n1) Si dice que falta Fabric API, descarga Fabric API para la misma versión y ponlo en /mods.\n2) Si el mod es Forge y tu server es Fabric, elimínalo o cambia a Forge.\n3) Si el mod es para otra versión de Minecraft, descarga la versión exacta para tu server."
        )

    if "fabricloader" in low and ("mod resolution failed" in low or "incompatible mod set" in low):
        found = True
        print_fix(
            "Error de mods Fabric",
            "Fabric detectó mods incompatibles o dependencias faltantes.",
            "Mira las líneas donde dice 'requires' o 'depends'. El mod que aparece ahí debe actualizarse, eliminarse o instalar su dependencia. Si dice Fabric API, pon Fabric API en /mods."
        )

    if "fml" in low and ("loading errors" in low or "mod loading error" in low):
        found = True
        print_fix(
            "Error de mods Forge/NeoForge",
            "Forge/NeoForge no pudo cargar uno o más mods.",
            "Casi siempre es por mod de otra versión, dependencia faltante o loader incorrecto. Mira 'Mod File' / 'Failure message' en el crash report."
        )

    if "mixin apply failed" in low or "mixin transformation" in low or "critical injection failure" in low:
        found = True
        extra = ""
        if mod_guesses:
            extra = "\nJARs sospechosos: " + ", ".join(mod_guesses)
        print_fix(
            "Error Mixin",
            "Un mod está tocando código interno de Minecraft y falló. Suele pasar con mods de rendimiento, animaciones, shaders, entidades o versiones equivocadas." + extra,
            "Primero elimina el JAR sospechoso y prueba. Si inicia, descarga una versión compatible del mod. También revisa que el mod sea del mismo loader: Fabric/Forge/NeoForge."
        )

    if "no such methoderror" in low or "nosuchfielderror" in low or "classnotfoundexception" in low or "noclassdeffounderror" in low:
        found = True
        extra = ""
        if mod_guesses:
            extra = "\nJARs sospechosos: " + ", ".join(mod_guesses)
        print_fix(
            "Clase/método faltante",
            "Un mod fue hecho para otra versión o le falta una librería/dependencia." + extra,
            "Solución: elimina el mod sospechoso o descarga la versión exacta para tu Minecraft y tu loader. Si pide una librería, agrégala a /mods."
        )

    if "failed to verify username" in low or "session servers are down" in low:
        found = True
        print_fix(
            "Problema de autenticación online-mode",
            "El servidor no pudo verificar una cuenta de Minecraft o los servidores de sesión fallaron.",
            "Usa cuentas oficiales. No recomiendo cambiar online-mode=false si el servidor será público. Si fue un fallo temporal, espera y vuelve a entrar."
        )

    if "eula" in low and "false" in low:
        found = True
        print_fix(
            "EULA no aceptada",
            "El servidor no arranca porque eula.txt no está aceptado.",
            "Usa la opción de Aceptar EULA o escribe eula=true dentro de eula.txt."
        )

    if mod_guesses:
        print("\n=== Mods/JARs que parecen relacionados con el error ===")
        for j in mod_guesses:
            print(f"- {j}")
        print("Prueba rápida: mueve esos JARs fuera de /mods y vuelve a iniciar. Si prende, ese era el problema.")
    elif mod_ids:
        print("\n=== Mod IDs detectados en el error ===")
        for mid in mod_ids:
            print(f"- {mid}")

    if not found:
        print("\nNo pude clasificar el error automáticamente, pero aquí van las últimas líneas importantes:")
        lines = [ln for ln in text.splitlines() if any(x in ln.lower() for x in ["error", "exception", "caused by", "failed", "missing", "requires", "mod file", "crash"])]
        for ln in lines[-80:]:
            print(ln[-300:])
        print("\nMándame esas líneas o el archivo latest.log/crash report y te digo exacto qué eliminar.")

    if playit_text and ("error" in playit_text.lower() or "failed" in playit_text.lower()):
        print("\n=== Posible detalle de Playit ===")
        for ln in playit_text.splitlines()[-30:]:
            if any(x in ln.lower() for x in ["error", "failed", "claim", "secret", "tunnel"]):
                print(ln[-300:])


# ------------------------- Playit -------------------------

def install_playit_files():
    daemon = BASE_DIR / "playit"
    cli = BASE_DIR / "playit-cli"
    if not daemon.exists():
        download(PLAYIT_DAEMON_URL, daemon)
    if not cli.exists():
        download(PLAYIT_CLI_URL, cli)
    make_executable(daemon)
    make_executable(cli)
    print("Playit descargado/listo: ./playit y ./playit-cli")


def start_playit_daemon_background():
    install_playit_files()
    for proc in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = proc.read_bytes().split(b"\0")
        except OSError:
            continue
        if os.fsencode(BASE_DIR / "playit.sock") in args and b"--socket-path" in args and Path(os.fsdecode(args[0])).name == "playit":
            print("Playit ya está activo. Usa la opción 8.")
            return
    sock = BASE_DIR / "playit.sock"
    secret = BASE_DIR / "playit.toml"
    if sock.exists():
        sock.unlink()
    cmd = [str(BASE_DIR / "playit"), "--socket-path", str(sock), "--secret-path", str(secret)]
    log = BASE_DIR / "playit.log"
    print("Iniciando Playit daemon en segundo plano...")
    with open(log, "ab") as f:
        subprocess.Popen(cmd, cwd=BASE_DIR, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
    time.sleep(2)
    print(f"Daemon iniciado. Log: {log}")
    print("Ahora usa la opción de reclamar/ver estado de Playit.")


def playit_claim_or_status():
    install_playit_files()
    sock = BASE_DIR / "playit.sock"
    if not sock.exists():
        print("No existe playit.sock. Primero inicia el daemon de Playit.")
        return
    run([str(BASE_DIR / "playit-cli"), "--socket-path", str(sock)], cwd=BASE_DIR)
    print("Si aparece un link https://playit.gg/claim/..., ábrelo y reclama el agente.")


# ------------------------- backups / mover cuenta -------------------------

def create_backup():
    server_dir = current_server_dir()
    if not server_dir or not server_dir.exists():
        print("No hay servidor actual. Instala o selecciona uno primero.")
        return

    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_name = f"{BRAND_NAME}_backup_{server_dir.name}_{stamp}.zip"
    backup_path = BACKUPS_DIR / backup_name

    if world_busy(server_dir):
        return
    print("Creando backup del servidor actual...")
    with zipfile.ZipFile(backup_path, "w", zipfile.ZIP_DEFLATED) as z:
        for path in server_dir.rglob("*"):
            if path.is_file():
                z.write(path, path.relative_to(BASE_DIR))
        for extra in [BASE_DIR / "playit.toml", CURRENT_FILE]:
            if extra.exists():
                z.write(extra, extra.relative_to(BASE_DIR))

    print(f"Backup creado: {backup_path}")
    print("Descarga ese .zip y súbelo al otro Codespace/cuenta para restaurarlo.")


def _safe_extract_zip(zip_path: Path, dest: Path):
    dest = dest.resolve()
    with zipfile.ZipFile(zip_path, "r") as z:
        for member in z.infolist():
            target = (dest / member.filename).resolve()
            if dest not in target.parents or not (member.filename.startswith("zanmine_servers/") or member.filename in ("playit.toml", ".zanmine_current.json")) or ".." in Path(member.filename).parts:
                raise RuntimeError(f"ZIP inseguro, ruta inválida: {member.filename}")
        z.extractall(dest)


def restore_backup():
    print("\nSube tu backup .zip al Codespace y escribe su ruta.")
    print("Ejemplo si lo subiste a la raíz: Zanmine_backup_xxx.zip")
    raw = input("Ruta del backup .zip: ").strip()
    if not raw:
        print("Cancelado.")
        return

    zip_path = Path(raw)
    if not zip_path.is_absolute():
        zip_path = BASE_DIR / zip_path
    if not zip_path.exists():
        print(f"No existe: {zip_path}")
        return

    with zipfile.ZipFile(zip_path) as archive:
        for entry in archive.infolist():
            if not entry.is_dir() and (BASE_DIR / entry.filename).exists() and entry.filename != CURRENT_FILE.name:
                print("Restauración cancelada para evitar sobrescribir", entry.filename)
                return
    print("Restaurando backup...")
    _safe_extract_zip(zip_path, BASE_DIR)
    print("Backup restaurado.")
    print("Después inicia Playit. Si copiaste playit.toml, puede conservar el mismo túnel usando la misma cuenta de Playit.")
    print("Si usarás otra cuenta de Playit, borra playit.toml y reclama de nuevo el agente.")


# ------------------------- info -------------------------

def show_info():
    info = current_server_info()
    print("\n=== Estado / instrucciones Zanmine ===")
    print(f"Nombre: {BRAND_NAME}")
    print(f"Creador: {CREATOR}")
    print(f"Carpeta base: {BASE_DIR}")
    print(f"Servidores: {SERVERS_ROOT}")
    print(f"Backups: {BACKUPS_DIR}")
    print(f"Servidor actual: {info.get('folder', 'ninguno')}")
    print(f"Tipo actual: {info.get('server_type', 'ninguno')}")
    print(f"Versión actual: {info.get('mc_version', 'ninguna')}")
    print("\nPlayit web debe quedar así:")
    print("  Local IP: 127.0.0.1")
    print(f"  Local Port: {PORT}")
    print("  Proxy Protocol: None")
    print("Para entrar al servidor, usa el dominio .joinmc.link que te da Playit.")
    print("Para mover a otra cuenta/Codespace: crea backup, descarga el .zip, súbelo al nuevo Codespace y restaura.")


# ------------------------- menú -------------------------

def menu():
    while True:
        os.system("clear" if os.name != "nt" else "cls")
        print("========================================")
        print(f"  {BRAND_NAME} Server Manager V3.1")
        print(f"  Creador: {CREATOR}")
        print("========================================")
        print("1) Revisar Java")
        print("2) Instalar Java 21")
        print("3) Ver versiones Minecraft release")
        print("4) Instalar servidor Vanilla/Forge/NeoForge/Fabric")
        print("5) Seleccionar servidor instalado")
        print("6) Configurar server.properties del servidor actual")
        print("7) Instalar/Iniciar Playit daemon")
        print("8) Reclamar/Ver estado de Playit")
        print("9) Iniciar servidor actual")
        print("10) Crear backup para mover a otra cuenta")
        print("11) Restaurar backup")
        print("12) Analizar último error/crash")
        print("13) Mostrar instrucciones/estado")
        print("0) Salir")
        choice = input("\nElige una opción: ").strip()
        try:
            if choice == "1": check_java(); pause()
            elif choice == "2": install_java_21(); pause()
            elif choice == "3": list_minecraft_releases(); pause()
            elif choice == "4": install_server_menu(); pause()
            elif choice == "5": select_existing_server(); pause()
            elif choice == "6": configure_server_properties(); pause()
            elif choice == "7": start_playit_daemon_background(); pause()
            elif choice == "8": playit_claim_or_status(); pause()
            elif choice == "9": start_server(); pause()
            elif choice == "10": create_backup(); pause()
            elif choice == "11": restore_backup(); pause()
            elif choice == "12": analyze_server_errors(); pause()
            elif choice == "13": show_info(); pause()
            elif choice == "0": break
            else: print("Opción inválida."); pause()
        except KeyboardInterrupt:
            print("\nCancelado.")
            pause()
        except Exception as e:
            print(f"\nERROR: {e}")
            if "403" in str(e) or "Forbidden" in str(e):
                print("Ese 403 casi siempre es bloqueo de la web al método de descarga. Usa esta V3.1; ya prueba con cabeceras y curl/wget automático.")
            sd = current_server_dir()
            if sd and sd.exists():
                print("Intentando analizar logs por si el error viene del servidor...")
                try:
                    analyze_server_errors(sd)
                except Exception as ee:
                    print(f"No se pudo analizar automáticamente: {ee}")
            pause()


if __name__ == "__main__":
    menu()
