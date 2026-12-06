# Dartcounter Deluxe
# Copyright (C) 2025 Martin Hehl (airnooweeda)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import os
import platform
import shutil
import subprocess
import sys
import pathlib
import re
import importlib.metadata
import importlib.util
from core._version import __version__

# --- Konfiguration ---
# Die Version wird jetzt aus einer zentralen Datei gelesen (Single Source of Truth).
VERSION = __version__
APP_NAME = "DartCounter"
SCRIPT_NAME = pathlib.Path("main.py")
DIST_DIR = pathlib.Path("dist")
ASSETS_DIR = pathlib.Path("assets")
BUILD_DIR = pathlib.Path("build")
SPEC_FILE = pathlib.Path(f"{APP_NAME}.spec")

FILES_TO_COPY_TO_RELEASE = ["README.md", "config.ini.example"]


def check_installed_requirements():
    """Prüft, ob alle in requirements.txt gelisteten Pakete installiert sind."""
    print(">>> Schritt 0.2: Prüfe Abhängigkeiten aus requirements.txt...")
    req_path = pathlib.Path("requirements.txt")
    if not req_path.exists():
        print("  -> Hinweis: keine requirements.txt gefunden. Überspringe Check.")
        return True

    try:
        content = req_path.read_text(encoding="utf-8")
        # Extrahiere Paketnamen (ignoriert Kommentare und Versionseinschränkungen)
        required = []
        for line in content.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and not line.startswith("-"):
                # Trennt Paketnamen von Extras ([...]), Versionsoperatoren und Kommentaren
                name = re.split(r'[<>=!~\[\s;#]', line)[0].strip()
                if name:
                    required.append(name)

        missing = []
        for pkg in required:
            try:
                importlib.metadata.version(pkg)
            except importlib.metadata.PackageNotFoundError:
                missing.append(pkg)

        if missing:
            print(f"\nFEHLER: Folgende Pakete fehlen in der Umgebung: {', '.join(missing)}")
            print(f"Bitte installieren Sie diese mit: {sys.executable} -m pip install -r requirements.txt")
            return False

        print(">>> ✅ Alle Basis-Abhängigkeiten sind vorhanden.")
        return True
    except Exception as e:
        print(f"  -> Warnung beim Requirements-Check: {e}")
        return True


def run_tests():
    """Führt die Test-Suite aus und bricht bei Fehlern ab."""
    print("\n>>> Schritt 0.5: Führe Test-Suite aus...")
    try:
        # Vorab-Check ob pytest installiert ist
        import pytest
    except ImportError:
        print("  -> Warnung: 'pytest' nicht gefunden. Überspringe Tests.")
        return True

    try:
        # Die Konfiguration für Coverage etc. wird jetzt aus der pytest.ini gelesen.
        # Wir behalten nur die Flags, die wir speziell für den Build-Prozess wollen.
        test_command = [
            sys.executable,
            "-m",
            "pytest",
            "-sv",  # -s: print() ausgeben, -v: verbose. Gut für Build-Logs.
            "-m",  # Marker-Argument für pytest
            "not db",  # Der eigentliche Marker-Ausdruck
        ]

        # Auf Linux-Systemen (z.B. in der CI oder ohne X11-Display) müssen GUI-Tests
        # in einer virtuellen Anzeige laufen.
        if platform.system() == "Linux" and (os.getenv("CI") or not os.getenv("DISPLAY")):
            if shutil.which("xvfb-run"):
                test_command.insert(0, "xvfb-run")
            else:
                print(
                    "  -> Hinweis: Kein aktives Display/CI erkannt, aber 'xvfb-run' nicht "
                    "gefunden. Führe Tests ohne Xvfb aus..."
                )

        # Führe den Befehl aus. Wir verwenden nicht check=True, um die Ausnahme selbst zu behandeln
        # und eine bessere Fehlermeldung auszugeben.
        result = subprocess.run(test_command)

        if result.returncode != 0:
            # Wenn der Prozess mit einem Fehlercode beendet wird, lösen wir manuell eine Ausnahme aus.
            raise subprocess.CalledProcessError(result.returncode, test_command)

        print(">>> ✅ Alle Tests erfolgreich bestanden.")
        return True
    except FileNotFoundError as e:
        print("\n" + "=" * 50)
        print(f"FEHLER: Ein benötigter Befehl wurde nicht gefunden: '{e.filename}'")
        print("Stellen Sie sicher, dass alle System-Abhängigkeiten (z.B. xvfb auf Linux) installiert sind.")
        print("=" * 50 + "\n")
        return False
    except subprocess.CalledProcessError as e:
        print("\n" + "=" * 50)
        print(f"FEHLER: Die Test-Suite ist mit Exit-Code {e.returncode} fehlgeschlagen.")
        print("Die pytest-Ausgabe sollte direkt über dieser Nachricht sichtbar sein.")
        print("Bitte beheben Sie die fehlschlagenden Tests.")
        print("Stellen Sie sicher, dass Sie alle Abhängigkeiten installiert haben:")
        print("  pip install -r requirements.txt")
        print("  pip install -r requirements-dev.txt")
        print("=" * 50 + "\n")
        return False


def clean_previous_builds(release_dir: pathlib.Path):
    """Entfernt alte Build-Artefakte, um einen sauberen Build zu gewährleisten."""
    print(">>> Schritt 1: Alte Build-Artefakte bereinigen...")

    # Eine Liste von Pfaden, die gelöscht werden sollen.
    zip_path = pathlib.Path(str(release_dir) + ".zip")
    paths_to_clean = [release_dir, zip_path, BUILD_DIR, DIST_DIR, SPEC_FILE]

    for path in paths_to_clean:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.is_file():
            path.unlink(
                missing_ok=True
            )  # missing_ok=True verhindert Fehler, wenn die Datei nicht existiert.


def main():
    """Führt den plattformspezifischen Build-Prozess aus."""
    # --- Vorab-Prüfungen ---
    print(">>> Schritt 0: Überprüfe Voraussetzungen...")
    if not SCRIPT_NAME.is_file():
        print(f"\nFEHLER: Hauptskript '{SCRIPT_NAME}' nicht gefunden.")
        print("Stellen Sie sicher, dass Sie das Skript im Hauptverzeichnis des Projekts ausführen.")
        sys.exit(1)

    if not ASSETS_DIR.is_dir():
        print(f"\nFEHLER: Asset-Verzeichnis '{ASSETS_DIR}' nicht gefunden.")
        sys.exit(1)

    if importlib.util.find_spec("PyInstaller") is None:
        print("\nFEHLER: Das Modul 'PyInstaller' wurde nicht gefunden.")
        print(f"Bitte installieren Sie es in der aktiven Python-Umgebung ({sys.executable}) mit:")
        print("pip install pyinstaller")
        sys.exit(1)

    # Prüfe installierte Pakete
    if not check_installed_requirements():
        sys.exit(1)

    # Führe die Tests aus, bevor der Build-Prozess startet
    if not run_tests():
        sys.exit(1)

    # --- Plattform- und Artefakt-Setup ---
    system = platform.system()
    release_dir = pathlib.Path(f"{APP_NAME}_{system}_v{VERSION}")

    print(f"\n>>> Erstelle Release für {system} v{VERSION}...")

    clean_previous_builds(release_dir)

    # --- Schritt 2: Anwendung mit PyInstaller bauen ---
    print("\n>>> Schritt 2: Anwendung mit PyInstaller bauen...")
    # Dies ist die robusteste Methode, PyInstaller aufzurufen. Sie verwendet denselben
    # Python-Interpreter, der dieses Skript ausführt, und umgeht so PATH-Probleme.
    pyinstaller_command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",
        f"--name={APP_NAME}",
        # Notwendig, damit PyInstaller die Brücke zwischen Pillow und Tkinter korrekt einbindet.
        "--hidden-import=PIL._tkinter_finder",
        # PostgreSQL-Treiber (wird über Connection-String geladen und sonst oft übersehen)
        "--hidden-import=psycopg",
        # Wird von alembic/env.py (als Datendatei gebündelt) dynamisch importiert
        "--hidden-import=logging.config",
    ]

    # Plattformspezifisches Icon hinzufügen (sauberere Logik)
    icon_path = ASSETS_DIR / ("dartcounter.ico" if system == "Windows" else "icon.icns")
    if system in ("Windows", "Darwin") and icon_path.is_file():
        pyinstaller_command.append(f"--icon={icon_path}")
    else:
        print(f"  -> Hinweis: Kein plattformspezifisches Icon für {system} gefunden oder benötigt.")

    # Daten, die direkt in die ausführbare Datei gebündelt werden sollen (Data-driven).
    data_to_add = [
        (ASSETS_DIR, ASSETS_DIR),
        (pathlib.Path("game_config.json"), pathlib.Path(".")),
        (pathlib.Path("core/checkout_paths.json"), pathlib.Path("core")),
        (pathlib.Path("alembic.ini"), pathlib.Path(".")),
        (pathlib.Path("alembic"), pathlib.Path("alembic")),
        (pathlib.Path("config.ini.example"), pathlib.Path(".")),
    ]

    # Füge die --add-data Argumente hinzu, formatiert für PyInstaller.
    for src, dest in data_to_add:
        pyinstaller_command.append(f"--add-data={src}{os.pathsep}{dest}")

    pyinstaller_command.append(str(SCRIPT_NAME))

    print("Führe Befehl aus:")
    print(f"  {' '.join(pyinstaller_command)}")

    # Führe den Befehl aus und zeige die Ausgabe in Echtzeit an. KEIN capture_output.
    try:
        subprocess.run(pyinstaller_command, check=True)
    except subprocess.CalledProcessError as e:
        print("\n" + "=" * 50)
        print("FEHLER: PyInstaller ist mit einem Fehler fehlgeschlagen.")
        print(f"Exit-Code: {e.returncode}")
        print(
            "Bitte überprüfen Sie die obige Ausgabe von PyInstaller auf die genaue Fehlermeldung."
        )
        print("Stellen Sie sicher, dass alle Abhängigkeiten aus requirements.txt installiert sind.")
        print("=" * 50 + "\n")
        sys.exit(1)
    print(">>> PyInstaller erfolgreich abgeschlossen.")

    # --- Schritt 3: Release-Verzeichnis erstellen und Dateien kopieren ---
    print(f"\n>>> Schritt 3: Release-Verzeichnis '{release_dir}' erstellen...")
    release_dir.mkdir(exist_ok=True)

    # Haupt-Artefakt verschieben (plattformunabhängige Logik)
    # Auf macOS ist das Artefakt ein Ordner (.app), auf anderen Systemen eine Datei.
    if system == "Darwin":  # macOS
        source_artifact = DIST_DIR / f"{APP_NAME}.app"
        dest_artifact = release_dir / f"{APP_NAME}.app"
    else:
        exe_suffix = ".exe" if system == "Windows" else ""
        source_artifact = DIST_DIR / f"{APP_NAME}{exe_suffix}"
        dest_artifact = release_dir / f"{APP_NAME}{exe_suffix}"

    if source_artifact.exists():
        print(f"  -> Verschiebe Artefakt: '{source_artifact.name}' -> '{dest_artifact.name}'")
        shutil.move(str(source_artifact), str(dest_artifact))
    else:
        print(f"FEHLER: Build-Artefakt '{source_artifact}' wurde nicht gefunden!")
        sys.exit(1)

    # 3.2: Zusätzliche, für den Benutzer nützliche Dateien kopieren
    for filename in FILES_TO_COPY_TO_RELEASE:
        src = pathlib.Path(filename)
        if src.exists():
            print(f"  -> Kopiere '{src}' nach '{release_dir}'")
            shutil.copy(src, release_dir)

    # --- Schritt 4 & 5: Finalisieren (ZIP oder für Installer vorbereiten) ---
    # --- Schritt 4: ZIP-Archiv erstellen ---
    print(f"\n>>> Schritt 4: ZIP-Archiv '{release_dir}.zip' erstellen...")
    shutil.make_archive(str(release_dir), "zip", root_dir=".", base_dir=str(release_dir))

    # --- Schritt 5: Temporäre Build-Artefakte bereinigen ---
    print("\n>>> Schritt 5: Temporäre Build-Artefakte bereinigen...")
    shutil.rmtree(BUILD_DIR)
    shutil.rmtree(DIST_DIR)
    SPEC_FILE.unlink(missing_ok=True)
    shutil.rmtree(release_dir)

    print(f"\n{'='*50}")
    print("✅ Build-Prozess erfolgreich abgeschlossen.")
    print(f"Das finale ZIP-Archiv finden Sie hier: {release_dir}.zip")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()
