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
# along with this program. If not, see <https://www.gnu.org/licenses/>.

import os
import subprocess
from datetime import datetime
import configparser
import json
import logging
import shutil
import time
from pathlib import Path
from sqlalchemy import create_engine, desc, asc, func, URL
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from alembic.config import Config

from alembic import command
from .settings_manager import get_app_data_dir, get_application_root_dir, get_bundle_dir
from .db_models import Highscore, PlayerProfileORM, GameRecord

logger = logging.getLogger(__name__)


class DatabaseManager:
    """
    Verwaltet die Verbindung und alle CRUD-Operationen für die PostgreSQL-Datenbank.
    Nutzt SQLAlchemy für die Abstraktion von SQL-Abfragen.

    Die Klasse ist so konzipiert, dass sie bei Verbindungs- oder Konfigurationsfehlern
    nicht abstürzt, sondern die Datenbankfunktionen für die Sitzung deaktiviert
    und informative Meldungen auf der Konsole ausgibt.

    Attributes:
        engine (sqlalchemy.engine.Engine): Die SQLAlchemy-Engine für die DB-Verbindung.
        is_connected (bool): Ein Flag, das anzeigt, ob die Verbindung erfolgreich
                             hergestellt wurde.
    """

    def __init__(self):
        """
        Initialisiert den DatabaseManager und versucht, eine Verbindung herzustellen.

        Liest die Konfigurationsdatei, baut die Verbindung zur PostgreSQL-Datenbank
        auf und ruft die Methode zur Tabellenerstellung auf.
        """
        self.engine = None
        self.Session = None
        self.is_connected = False
        self.db_config = None  # Speichert die Konfiguration für Backups
        config = self._load_config()

        if config:
            self._connect_to_db(config)
            if self.is_connected:
                self._run_migrations()
                if self.is_connected:
                    self._seed_default_profiles()

    def _load_config(self):
        """Sucht und lädt die config.ini-Datei."""
        config = configparser.ConfigParser()

        # 0. Im aktuellen Arbeitsverzeichnis (Priorität für CI und Entwicklung)
        cwd_config_path = Path.cwd() / "config.ini"

        # 1. Im Benutzer-spezifischen Anwendungsordner
        user_config_path = get_app_data_dir() / "config.ini"

        # 2. Im Hauptverzeichnis der Anwendung
        app_root_path = get_application_root_dir()
        root_config_path = app_root_path / "config.ini"

        config_path_to_use = None
        if cwd_config_path.exists():
            config_path_to_use = cwd_config_path
            logger.info(f"Lade Datenbank-Konfiguration von CWD: {cwd_config_path}")
        elif user_config_path.exists():
            config_path_to_use = user_config_path
            logger.info(f"Lade Datenbank-Konfiguration von: {user_config_path}")
        elif root_config_path.exists():
            config_path_to_use = root_config_path
            logger.info(f"Lade Datenbank-Konfiguration von: {root_config_path}")
        else:
            # Fallback: Versuche, die Beispiel-Konfiguration zu kopieren
            example_config_path = app_root_path / "config.ini.example"
            if not example_config_path.exists():
                example_config_path = get_bundle_dir() / "config.ini.example"
            if example_config_path.exists():
                try:
                    shutil.copy(example_config_path, user_config_path)
                    log_msg = (
                        f"Keine 'config.ini' gefunden. Standard-Konfig erstellt: {user_config_path}"
                    )
                    logger.info(log_msg)
                    logger.info(
                        "Bitte passen Sie diese Datei bei Bedarf an, um die "
                        "Datenbankverbindung zu ermöglichen."
                    )
                    # Lese die gerade kopierte Konfigurationsdatei direkt
                    config.read(user_config_path)
                    return config
                except Exception as e:
                    logger.error(
                        f"Konnte die Standard-Konfigurationsdatei nicht erstellen: {e}",
                        exc_info=True,
                    )

        if not config_path_to_use or not config_path_to_use.exists():
            log_msg = (
                "'config.ini' wurde an keinem der erwarteten Orte (CWD, AppData, Root) "
                "gefunden. Datenbankfunktionen sind deaktiviert."
            )
            logger.info(log_msg)
            return None

        config.read(config_path_to_use)
        return config

    def _connect_to_db(self, config):
        """Baut die Datenbankverbindung basierend auf dem Konfigurationsobjekt auf."""
        if not config:
            return

        # Schritt 1: Konfiguration sicher auslesen
        try:
            db_config = config["postgresql"]
        except KeyError:
            # Dieser Fall tritt ein, wenn die config.ini existiert,
            # aber keinen [postgresql]-Abschnitt hat.
            # Wir loggen eine Info, da dies ein valider Zustand ist (DB-Funktionen sind optional).
            logger.info(
                "Kein [postgresql]-Abschnitt in der config.ini gefunden."
                + " Datenbankfunktionen sind deaktiviert."
            )
            return

        required_keys = ["host", "database", "user", "password"]
        # Schritt 2: Prüfen, ob alle Schlüssel vorhanden UND deren Werte nicht leer sind.
        if not all(db_config.get(key) for key in required_keys):  # Korrigierte Prüfung
            log_msg = (
                "'config.ini' ist unvollständig. Es fehlen Schlüssel oder Werte im "
                "[postgresql]-Abschnitt. Datenbankfunktionen sind deaktiviert."
            )
            logger.error(log_msg)
            return

        self.db_config = db_config
        # Schritt 3: Verbindung mit Retry-Logik (wichtig für CI/Docker)
        # Nutze URL.create für Robustheit gegenüber Sonderzeichen in Passwort/Benutzername.
        db_url = URL.create(
            drivername="postgresql+psycopg",
            username=db_config['user'],
            password=db_config['password'],
            host=db_config['host'],
            database=db_config['database']
        )
        
        for attempt in range(5):
            try:
                if not self.engine:
                    self.engine = create_engine(db_url)
                with self.engine.connect():
                    self.Session = sessionmaker(bind=self.engine)
                    self.is_connected = True
                    return
            except SQLAlchemyError as error:
                if attempt < 4:
                    logger.info(f"DB-Verbindung fehlgeschlagen (Versuch {attempt+1}/5). Warte...")
                    time.sleep(2)
                else:
                    logger.error(f"Fehler beim Verbindungsaufbau zur DB: {error}", exc_info=True)
                    self.engine = None
                    self.is_connected = False

    def _model_to_dict(self, model_instance):
        """Konvertiert eine SQLAlchemy-Modellinstanz in ein Dictionary."""
        return {c.name: getattr(model_instance, c.name) for c in model_instance.__table__.columns}

    def _run_migrations(self):
        """Führt Alembic-Migrationen aus, um die Datenbank auf den neuesten Stand zu bringen."""
        if not self.engine:
            return
        # Speichere das aktuelle Logging-Level, da Alembic es oft auf WARNING zurücksetzt.
        old_level = logging.getLogger().getEffectiveLevel()
        try:
            alembic_ini_path = get_bundle_dir() / "alembic.ini"
            if not alembic_ini_path.exists():
                logger.error(f"Alembic-Konfigurationsdatei nicht gefunden: {alembic_ini_path}")
                return

            # Vor der Migration eine Sicherung erstellen
            self._backup_database()

            logger.info("Prüfe und führe Datenbank-Migrationen aus...")
            alembic_cfg = Config(str(alembic_ini_path))

            # WICHTIG: render_as_string(hide_password=False) verwenden, damit Alembic das Passwort erhält.
            alembic_cfg.set_main_option("sqlalchemy.url", self.engine.url.render_as_string(hide_password=False))

            try:
                command.upgrade(alembic_cfg, "head")
                logger.info("Datenbank-Migrationen erfolgreich abgeschlossen.")
            except Exception as e:
                logger.error(f"Datenbank-Migration fehlgeschlagen: {e}", exc_info=True)
                self.is_connected = False
        except Exception as e:
            logger.error(f"Unerwarteter Fehler beim Setup der Migration: {e}", exc_info=True)
            self.is_connected = False
        finally:
            # Stelle das ursprüngliche Logging-Level wieder her.
            logging.getLogger().setLevel(old_level)

    def _get_session(self):
        """Interne Hilfsmethode für sicheren Session-Zugriff."""
        if not self.is_connected or not self.Session:
            return None
        return self.Session()

    def _backup_database(self):
        """
        Erstellt eine Sicherung der Datenbank mittels pg_dump.
        Implementiert eine einfache Rotation (behält die letzten 5 Sicherungen).
        """
        if not self.db_config:
            return

        pg_dump_path = shutil.which("pg_dump")
        if not pg_dump_path:
            logger.warning("Datenbank-Sicherung übersprungen: 'pg_dump' wurde nicht im Systempfad gefunden.")
            return

        backup_dir = get_app_data_dir() / "backups"
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)

            # Rotation: Alte Backups entfernen
            existing_backups = sorted(list(backup_dir.glob("backup_*.sql")))
            while len(existing_backups) >= 5:
                old_backup = existing_backups.pop(0)
                old_backup.unlink()
                logger.info(f"Alte Sicherung rotiert: {old_backup.name}")

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_file = backup_dir / f"backup_{timestamp}.sql"

            logger.info(f"Erstelle Datenbank-Sicherung vor Migration: {backup_file.name}...")

            # PGPASSWORD nutzen, um eine Passwortabfrage zu vermeiden
            env = os.environ.copy()
            env["PGPASSWORD"] = self.db_config.get("password", "")

            cmd = [
                pg_dump_path,
                "-h", self.db_config.get("host", "localhost"),
                "-U", self.db_config.get("user", ""),
                "-f", str(backup_file),
                self.db_config.get("database", "")
            ]

            result = subprocess.run(cmd, env=env, capture_output=True, text=True)

            if result.returncode == 0:
                logger.info("Datenbank-Sicherung erfolgreich erstellt.")
            else:
                logger.error(f"Fehler bei der Datenbank-Sicherung: {result.stderr}")
        except Exception as e:
            logger.error(f"Unerwarteter Fehler bei der Datenbank-Sicherung: {e}", exc_info=True)

    def _seed_default_profiles(self):
        """
        Füllt die 'player_profiles'-Tabelle mit Standard-KI-Profilen,
        falls die Tabelle leer ist. Wird nur beim allerersten Start ausgeführt.
        """
        if not self.is_connected:
            return

        if not self.Session:
            return

        try:
            with self.Session() as session:
                # Prüfen, ob bereits Profile existieren.
                # .first() ist effizienter als .count(), da es die Abfrage sofort beendet.
                # Wir führen dies innerhalb des try-Blocks aus, falls die Tabelle fehlt.
                if session.query(PlayerProfileORM).first() is not None:
                    return  # Tabelle ist nicht leer, also nichts tun.

                logger.info("Player-Tabelle ist leer. Fülle sie mit Standard-KI-Profilen...")
                # Pfad zur JSON-Datei (liegt im Bundle-Verzeichnis _MEIPASS)
                json_path = get_bundle_dir() / "assets" / "default_profiles.json"
                with open(json_path, "r", encoding="utf-8") as f:
                    default_profiles = json.load(f)

                for profile_data in default_profiles:
                    new_profile = PlayerProfileORM(
                        name=profile_data["name"],
                        avatar_path=profile_data["avatar_path"],
                        dart_color=profile_data["dart_color"],
                        is_ai=profile_data["is_ai"],
                        difficulty=profile_data["difficulty"],
                        preferred_double=profile_data.get("preferred_double"),
                    )
                    session.add(new_profile)

                session.commit()
                logger.info(f"{len(default_profiles)} Standard-Profile erfolgreich hinzugefügt.")
        except (FileNotFoundError, json.JSONDecodeError, SQLAlchemyError) as e:
            logger.error(
                f"Fehler beim Prüfen oder Hinzufügen der Standard-Profile: {e}",
                # Wir loggen den Fehler, verhindern aber den Absturz der App.
                exc_info=True,
            )

    def get_scores(self, game_mode):
        """Ruft die Top 10 Highscores für einen bestimmten Spielmodus ab."""
        session_obj = self._get_session()
        if not session_obj:
            return []
        try:
            with session_obj as session:
                sort_func = desc if game_mode in ("Cricket", "Cut Throat", "Tactics") else asc

                results = (
                    session.query(Highscore)
                    .filter_by(game_mode=game_mode)
                    .order_by(sort_func(Highscore.score_metric), desc(Highscore.date))
                    .limit(10)
                    .all()
                )

                # Konvertiere die ORM-Objekte in Dictionaries für die Kompatibilität mit der UI
                return [
                    {
                        "player_name": r.player_name,
                        "score_metric": r.score_metric,
                        "date": r.date,
                    }
                    for r in results
                ]
        except SQLAlchemyError as e:
            logger.error(
                f"Fehler beim Abrufen der Highscores für '{game_mode}': {e}",
                exc_info=True,
            )
            return []

    def get_personal_bests_for_mode(self, game_mode: str) -> dict[str, float]:
        """
        Ruft die persönliche Bestleistung für jeden Spieler in einem bestimmten Modus ab.
        """
        session_obj = self._get_session()
        if not session_obj:
            return {}

        # Bestimme die Aggregationsfunktion basierend auf dem Spielmodus
        if game_mode in ("Cricket", "Cut Throat", "Tactics"):
            agg_func = func.max(Highscore.score_metric)
        else:  # X01
            agg_func = func.min(Highscore.score_metric)

        with session_obj as session:
            try:
                results = (
                    session.query(Highscore.player_name, agg_func)
                    .filter(Highscore.game_mode == game_mode)
                    .group_by(Highscore.player_name)
                    .all()
                )
                # Konvertiere die Ergebnisliste von Tupeln in ein Dictionary
                return {player_name: best_score for player_name, best_score in results}
            except SQLAlchemyError as e:
                logger.error(
                    f"Fehler beim Abrufen der persönlichen Bestleistungen für '{game_mode}': {e}",
                    exc_info=True,
                )
                return {}

    def add_score(self, game_mode, player_name, score_metric):
        """Fügt einen neuen Highscore-Eintrag hinzu."""
        from datetime import date

        session_obj = self._get_session()
        if not session_obj:
            return
        with session_obj as session:
            new_score = Highscore(
                game_mode=game_mode,
                player_name=player_name,
                score_metric=score_metric,
                date=date.today(),
            )
            session.add(new_score)
            session.commit()

    def add_game_record(self, player_name, game_stats):
        """Fügt einen neuen Spiel-Datensatz in die Datenbank ein."""
        session_obj = self._get_session()
        if not session_obj:
            return
        with session_obj as session:
            record = GameRecord(
                player_name=player_name,
                game_mode=game_stats["game_mode"],
                game_date=game_stats["date"],
                is_win=game_stats["win"],
                average=game_stats.get("average"),
                mpr=game_stats.get("mpr"),
                checkout_percentage=game_stats.get("checkout_percentage"),
                highest_finish=game_stats.get("highest_finish"),
                all_throws_coords=game_stats.get("all_throws_coords"),
            )
            session.add(record)
            session.commit()

    def get_all_player_names_from_records(self):
        """Gibt eine Liste einzigartiger Spielernamen aus der game_records Tabelle zurück."""
        session_obj = self._get_session()
        if not session_obj:
            return []
        with session_obj as session:
            results = (
                session.query(GameRecord.player_name)
                .distinct()
                .order_by(GameRecord.player_name)
                .all()
            )
            return [row[0] for row in results]

    def get_records_for_player(self, player_name):
        """Ruft alle Spiel-Datensätze für einen bestimmten Spieler ab."""
        session_obj = self._get_session()
        if not session_obj:
            return []
        with session_obj as session:
            results = (
                session.query(GameRecord)
                .filter_by(player_name=player_name)
                .order_by(desc(GameRecord.game_date))
                .all()
            )
            # Konvertiere in Dictionaries für UI-Kompatibilität
            return [{c.name: getattr(r, c.name) for c in r.__table__.columns} for r in results]

    def reset_game_records(self, player_name=None):
        """
        Setzt Spiel-Datensätze zurück. Entweder für einen spezifischen Spieler oder alle.
        """
        session_obj = self._get_session()
        if not session_obj:
            return
        with session_obj as session:
            query = session.query(GameRecord)
            if player_name:
                query = query.filter_by(player_name=player_name)
            query.delete(synchronize_session=False)
            session.commit()

    # --- CRUD für Player Profiles ---

    def get_all_profiles(self) -> list[PlayerProfileORM]:
        """Ruft alle Spielerprofile aus der Datenbank ab."""
        session_obj = self._get_session()
        if not session_obj:
            return []
        with session_obj as session:
            results = session.query(PlayerProfileORM).order_by(PlayerProfileORM.name).all()
            return results

    def add_profile(
        self,
        name,
        avatar_path,
        dart_color,
        is_ai=False,
        difficulty=None,
        preferred_double=None,
        accuracy_model=None,
    ):
        """Fügt ein neues Spielerprofil hinzu. Gibt True bei Erfolg zurück,
        oder False bei Fehlern (z.B. doppelter Name)."""
        session_obj = self._get_session()
        if not session_obj:
            return False
        with session_obj as session:
            try:
                new_profile = PlayerProfileORM(
                    name=name,
                    avatar_path=avatar_path,
                    dart_color=dart_color,
                    is_ai=is_ai,
                    difficulty=difficulty,
                    preferred_double=preferred_double,
                    accuracy_model=accuracy_model,
                )
                session.add(new_profile)
                session.commit()
                return True
            except IntegrityError:  # Wird bei UNIQUE-Verletzung (doppelter Name) ausgelöst
                session.rollback()
                log_msg = "Versuch, ein Profil mit dem bereits existierenden Namen"
                logger.warning(f"{log_msg} '{name}' zu erstellen.")
                return False
            except SQLAlchemyError as e:
                session.rollback()
                logger.error(
                    f"Fehler beim Hinzufügen des Profils '{name}': {e}",
                    exc_info=True,
                )
                return False

    def update_profile(
        self,
        profile_id,
        new_name,
        new_avatar_path,
        new_dart_color,
        is_ai,
        difficulty,
        preferred_double,
        accuracy_model=None,
    ):
        """Aktualisiert ein bestehendes Spielerprofil. Gibt True bei Erfolg zurück."""
        session_obj = self._get_session()
        if not session_obj:
            return False
        with session_obj as session:
            try:
                profile = session.query(PlayerProfileORM).filter_by(id=profile_id).one_or_none()
                if profile:
                    profile.name = new_name
                    profile.avatar_path = new_avatar_path
                    profile.dart_color = new_dart_color
                    profile.is_ai = is_ai
                    profile.difficulty = difficulty
                    profile.preferred_double = preferred_double
                    profile.accuracy_model = accuracy_model
                    session.commit()
                    return True
                return False
            except IntegrityError:
                session.rollback()
                log_msg = "Versuch, ein Profil auf einen bereits existierenden Namen"
                logger.warning(f"{log_msg} '{new_name}' zu aktualisieren.")
                return False
            except SQLAlchemyError as e:
                session.rollback()
                logger.error(
                    f"Fehler beim Aktualisieren des Profils ID {profile_id}: {e}",
                    exc_info=True,
                )
                return False

    def update_profile_accuracy_model(self, player_name: str, model: dict) -> bool:
        """Aktualisiert nur das Genauigkeitsmodell eines Profils."""
        session_obj = self._get_session()
        if not session_obj:
            return False
        with session_obj as session:
            try:
                profile = session.query(PlayerProfileORM).filter_by(name=player_name).one_or_none()
                if profile:
                    profile.accuracy_model = model
                    session.commit()
                    return True  # noqa: E501
                log_msg = "Konnte Genauigkeitsmodell nicht speichern: "  # noqa: E501
                logger.warning(f"{log_msg}Profil '{player_name}' nicht gefunden.")  # noqa: E501
                return False
            except SQLAlchemyError as e:
                session.rollback()
                logger.error(
                    f"Fehler beim Speichern des Genauigkeitsmodells für '{player_name}': {e}",
                    exc_info=True,
                )
                return False

    def delete_profile_by_id(self, profile_id: int) -> bool:
        """Löscht ein Spielerprofil aus der Datenbank anhand seiner ID."""
        session_obj = self._get_session()
        if not session_obj:
            return False
        with session_obj as session:
            profile = session.query(PlayerProfileORM).filter_by(id=profile_id).one_or_none()
            if profile:
                session.delete(profile)
                session.commit()
                return True
            return False

    def delete_profile(self, profile_name):
        """Löscht ein Spielerprofil aus der Datenbank anhand seines Namens."""
        session_obj = self._get_session()
        if not session_obj:
            return False
        with session_obj as session:
            profile = session.query(PlayerProfileORM).filter_by(name=profile_name).one_or_none()
            if profile:
                session.delete(profile)
                session.commit()
                return True
            return False

    def reset_scores(self, game_mode=None):
        """Setzt Highscores zurück. Entweder für einen spezifischen Modus oder alle."""
        session_obj = self._get_session()
        if not session_obj:
            return
        with session_obj as session:
            query = session.query(Highscore)
            if game_mode:
                query = query.filter_by(game_mode=game_mode)
            query.delete(synchronize_session=False)
            session.commit()

    def close_connection(self):
        """Schließt die Datenbankverbindung, falls sie offen ist."""
        if self.engine:
            self.engine.dispose()
            self.is_connected = False
