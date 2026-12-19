# SPDX-FileCopyrightText: 2020-2025 Nicotine+ Contributors
# SPDX-FileCopyrightText: 2011 quinox <quinox@users.sf.net>
# SPDX-License-Identifier: GPL-3.0-or-later

# Filename: __init__.py
# Author: paradigm_city
# Description: DELEECH plugin for nicotine+
# Version: 0.8
# Schema version: 5

from pynicotine.pluginsystem import BasePlugin
from pynicotine.config import config
from datetime import datetime, timedelta, timezone
import sqlite3
import os
import shutil
import re
import threading
import time

import deleech_patterns as name_patterns
import deleech_rudometer as rudometer

class ShareRequest:
    """A request for the share list of a user that hasn't been answered yet."""

    FAILED = "failed"       # The user had no chance to answer
    IGNORED = "ignored"     # The user received the request, but didn't answer in time

    def __init__(self, server_counts=None):
        self.server_counts = server_counts
        self.has_upload_started = False
        self.progress_at = None
        self.outcome = None


class Plugin(BasePlugin):

    SHARE_REPLY_MINUTES = 5         # time for users to send their share list
    SHARE_PROGRESS_SECONDS = 60     # keep waiting if a part of the list has arrived this recently

    # Rud-o-meter limits
    RUDE_COLLECT_SECONDS = 10       # wait for further lines, and rate them together
    RUDE_REPLY_DAYS = 14            # only rate replies this long after the last warning
    RUDE_MAX_LINES = 20             # per rating
    RUDE_MAX_DAILY_PER_USER = 10    # ratings cost money, don't let users run up the bill
    RUDE_MAX_DAILY = 100

    PLACEHOLDERS = {
        "%files%": "num_files",
        "%folders%": "num_folders"
    }

    # Curated set of known scraper / bot / fake-share patterns (files, folders)
    # Matching on server stats triggers deep peer share investigation without immediate conviction.
    SUSPICIOUS_PATTERNS = {
        (1000, 50),   # Classic 20:1 Soulseek bot/scraper hardcoded profile
        (2000, 100),  # 20:1 scaled bot profile
        (1500, 75),   # 20:1 scaled bot profile
        (500, 25),    # 20:1 minimal scraper profile
        (3000, 150),  # 20:1 extended scraper profile
        (100, 50),    # Community-reported 2:1 throwaway Spotify bot pattern
        (500, 50),    # 10:1 round profile
        (250, 25),    # 10:1 round profile
        (100, 10),    # 10:1 minimal fake share profile
        (50, 10),     # Bots with random names of 12 capitals and digits
    }

    # Monitor: (label, ID)
    MONITOR_VIEWS = [("All", "all"), ("Active", "active"), ("Warned", "warned"), ("Banned", "banned")]
    MONITOR_LAYOUT = 3
    REVERT_TIMEOUT = 5  # seconds
    LOG_NAME_WIDTH = 18  # characters
    HIDDEN_COLUMNS = {"strikes_total", "rudeness"}

    STATE_DESCRIPTIONS = {
        "requesting_stats": "Checking",
        "requesting_shares": "Checking share list",
        "pending_leecher": "Leecher, warning at next upload",
        "check_before_ban": "Final check before ban",
        "pending_ban": "Ban at next upload",
        "leecher_exceeded_quota": "Quota exceeded",
        "okay": "Okay"
    }

    def __init__(self, *args, **kwargs):

        super().__init__(*args, **kwargs)

        self.settings = {
            "message": "Hi, DELEECH plugin here. Peers are requested to share %files% files or more. Please consider sharing more files if you would like to download from me again. Thanks.",
            "ban_message": "Hi, DELEECH plugin here. You have been automatically banned.",
            "open_private_chat": True,
            "msg_repeat_after": 5,
            "auto_ban_leechers": True,
            "auto_ban_after": 3,
            "auto_unban_leechers": True,
            "leecher_quota_mb": 200,
            "num_files": 60,
            "num_folders": 1,
            "min_shared_mb": 50,
            "min_avg_file_kb": 500,
            "ban_progression": "fibonacci",
            "sort_column": "last_activity",
            "sort_order": "descending",
            "filter_text": "",
            "verified_cache_days": 14,
            "ui_refresh_interval": 30,
            "show_ui_tab": True,
            "debug_log": False,
            "schema_version": 5,
            "logged_name_patterns": [],
            "monitor_layout": 1,
            "banned_name_patterns": "^LeecherNameHere",
            "rude_provider": rudometer.PROVIDER_OFF,
            "rude_trial_mode": True,
            "rude_show_from": 4,
            "rude_strike_from": 4,
            "rude_temp_ban_from": 6,
            "rude_ban_from": 7,
            "rude_claude_api_key": "",
            "rude_claude_model": rudometer.DEFAULT_CLAUDE_MODEL,
            "rude_chatgpt_model": "",
            "rude_openrouter_model": "anthropic/claude-haiku-5.5",
            "rude_other_url": "",
            "rude_other_api_key": "",
            "rude_other_model": ""
        }

        self.metasettings = {
            "message": {
                "description": ("Private chat message to send to leechers. Each line is sent as a separate message, "
                                "too many message lines may get you temporarily banned for spam."),
                "type": "textview"
            },
            "ban_message": {
                "description": ("Private chat message to send to leechers after they are banned."),
                "type": "textview"
            },
            "open_private_chat": {
                "description": "Open chat tabs when sending private messages to leechers",
                "type": "bool"
            },
            "msg_repeat_after": {
                "description": "Number of uploads before message is repeated:",
                "type": "int", "minimum": 3
            },
            "auto_ban_after": {
                "description": "Number of warnings before leecher is banned:",
                "type": "int", "minimum": 1
            },
            "leecher_quota_mb": {
                "description": "MB upload allowed before leecher is banned:",
                "type": "int", "minimum": 1, "stepsize": 25
            },
            "auto_ban_leechers": {
                "description": "Automatically ban leechers",
                "type": "bool"
            },
            "auto_unban_leechers": {
                "description": "Auto unban leechers",
                "type": "bool"
            },
            "num_files": {
                "description": "Minimum number of shared files required:",
                "type": "int", "minimum": 3
            },
            "num_folders": {
                "description": "Minimum number of shared folders required:",
                "type": "int", "minimum": 1
            },
            "min_shared_mb": {
                "description": "Minimum total shared data in MB (0 to disable):",
                "type": "int", "minimum": 0, "stepsize": 25
            },
            "min_avg_file_kb": {
                "description": "Minimum average file size in KB to detect dummy files (0 to disable):",
                "type": "int", "minimum": 0, "stepsize": 100
            },
            "ban_progression": {
                "description": "Ban duration escalation formula:",
                "type": "dropdown",
                "options": ["fibonacci", "exponential"]
            },
            "verified_cache_days": {
                "description": "Days to cache verified peers who meet share requirements (0 to disable):",
                "type": "int", "minimum": 0, "maximum": 365, "stepsize": 1
            },
            "ui_refresh_interval": {
                "description": "Monitor tab auto-refresh interval (seconds):",
                "type": "int", "minimum": 5, "maximum": 3600, "stepsize": 5
            },
            "show_ui_tab": {
                "description": "Show DELEECH monitor tab in main window",
                "type": "bool"
            },
            "debug_log": {
                "description": "Debug logging",
                "type": "bool"
            },
            "banned_name_patterns": {
                "description": (
                    "Banned username patterns (one regex per line). "
                    "Matching users are immediately banned on first queue attempt, no warnings. "
                    "Example: ^aurral_ matches any name starting with aurral_. "
                    "Upper and lower case matter, start a pattern with (?i) to ignore them."
                ),
                "type": "textview"
            },
            "rude_provider": {
                "description": (
                    "Rud-o-meter: AI service that rates how rude replies to warnings are. "
                    "The text of these replies is sent to the selected service, without usernames:"
                ),
                "type": "dropdown",
                "options": rudometer.PROVIDERS
            },
            "rude_trial_mode": {
                "description": "Rud-o-meter: trial mode, only show what would happen instead of adding strikes and banning",
                "type": "bool"
            },
            "rude_show_from": {
                "description": "Rud-o-meter: show in monitor tab from score (0 = friendly, 10 = threats or hate):",
                "type": "int", "minimum": 1, "maximum": 10
            },
            "rude_strike_from": {
                "description": "Rud-o-meter: add an extra strike from score (11 = never):",
                "type": "int", "minimum": 1, "maximum": 11
            },
            "rude_temp_ban_from": {
                "description": "Rud-o-meter: ban temporarily from score, unless already banned (11 = never):",
                "type": "int", "minimum": 1, "maximum": 11
            },
            "rude_ban_from": {
                "description": "Rud-o-meter: ban permanently from score (11 = never):",
                "type": "int", "minimum": 1, "maximum": 11
            },
            "rude_claude_api_key": {
                "description": "Claude: API key (empty = use the ANTHROPIC_API_KEY environment variable):",
                "type": "string"
            },
            "rude_claude_model": {
                "description": "Claude: model:",
                "type": "dropdown",
                "options": rudometer.CLAUDE_MODELS
            },
            "rude_chatgpt_model": {
                "description": "ChatGPT: model (empty = first one available for your plan):",
                "type": "string"
            },
            "rude_openrouter_model": {
                "description": "OpenRouter: model, see https://openrouter.ai/models:",
                "type": "string"
            },
            "rude_other_url": {
                "description": "Other web service: address of its OpenAI compatible API:",
                "type": "string"
            },
            "rude_other_api_key": {
                "description": "Other web service: API key:",
                "type": "string"
            },
            "rude_other_model": {
                "description": "Other web service: model:",
                "type": "string"
            }
        }

        self.commands = {
            "rudometer": {
                "callback": self.rudometer_command,
                "description": "Test the DELEECH rud-o-meter with a text, without consequences for anyone",
                "parameters": ["<text>"]
            },
            "namepatterns": {
                "callback": self.name_patterns_command,
                "description": "Suggest DELEECH username patterns for bots, based on the leechers found so far"
            }
        }

        self.probed_users = {}
        self._banned_patterns = []

        # UI Transparency state
        self.ui_page = None
        self.treeview = None
        self.popup_menu = None
        self.popup_menu_users = None
        self.popup_menu_tools = None
        self.view_combobox = None
        self._counters = {}
        self.unban_button = None
        self._view = "all"
        self.filter_entry = None
        self._filter_text = ""
        self.window = None
        self._refresh_timeout_id = None

        # Unanswered share requests by user
        self._share_requests = {}
        self._seen_users = {}  # last time a user queued or started an upload in this session
        self._share_events = (
            ("peer-connection-error", self._on_peer_connection_lost),
            ("peer-connection-closed", self._on_peer_connection_lost),
            ("shared-file-list-progress", self._on_share_list_progress)
        )

        # Rud-o-meter state
        self._is_unloaded = False
        self._warned_users = set()
        self._rude_lines = {}
        self._rude_calls = []
        self._rude_paused_until = 0

        config_folder_path, data_folder_path = config.get_user_folders()

        # database and backups
        self.config_folder_path = config_folder_path
        self.data_folder_path = data_folder_path

        # Kept out of the plugin folder, which might get shared or published
        self.rude_accounts = {
            rudometer.PROVIDER_CHATGPT:
                rudometer.ChatGPTAccount(os.path.join(data_folder_path, "deleech_chatgpt.json")),
            rudometer.PROVIDER_OPENROUTER:
                rudometer.OpenRouterAccount(os.path.join(data_folder_path, "deleech_openrouter.json"))
        }

        self.database_path = os.path.join(data_folder_path, "deleech.db")
        self.backup_dir = os.path.join(data_folder_path, "deleech_backups")
        self.plugin_dir = os.path.dirname(os.path.abspath(__file__))
        self.database_path = os.path.join(self.plugin_dir, "deleech.db")
        self.backup_dir = os.path.join(self.plugin_dir, "backups")
        # Graceful fallback to legacy data_folder_path if not found in plugin_dir
        if not os.path.exists(self.database_path):
            legacy_db = os.path.join(data_folder_path, "deleech.db")
            if os.path.exists(legacy_db):
                self.database_path = legacy_db

        # Migrate database from legacy location if present on startup
        self._migrate_legacy_database_location()

        self._startup_backup_done = False
        self._open_database()

    def __del__(self):
        # Leave the UI alone: this may run long after unloading, when it belongs to a new instance of the plugin
        self._close_database()

    def _open_database(self):
        # Autocommit: otherwise each write keeps the database locked until the next commit, even if it changed nothing
        self.conn = sqlite3.connect(self.database_path, isolation_level=None)
        self.csr = self.conn.cursor()

    def _close_database(self):
        for name in ("csr", "conn"):
            try:
                getattr(self, name).close()
            except Exception:
                pass

    def init(self):
        self._hook_plugin_settings_dialog()
        if self.settings.get("show_ui_tab", True):
            self._init_ui()

    def disable(self):
        self._is_unloaded = True
        try:
            self._disconnect_share_events()
            for account in self.rude_accounts.values():
                account.cancel_sign_in()
            self._stop_periodic_refresh()
            self._unhook_plugin_settings_dialog()
            self._teardown_ui()
        finally:
            # Don't wait for __del__, something may still refer to the plugin after it is unloaded
            self._close_database()

    def unloaded_notification(self):
        self._stop_periodic_refresh()
        self._unhook_plugin_settings_dialog()
        self._teardown_ui()

    def _migrate_legacy_database_location(self):
        """Checks if a database file exists in the legacy data folder and moves it to plugin_dir."""
        try:
            legacy_db = os.path.join(self.data_folder_path, "deleech.db")
            if (
                os.path.abspath(legacy_db) != os.path.abspath(self.database_path)
                and os.path.exists(legacy_db)
            ):
                target_exists = os.path.exists(self.database_path)
                target_size = os.path.getsize(self.database_path) if target_exists else 0

                if not target_exists or target_size == 0:
                    # Move legacy database to the new plugin directory location
                    try:
                        shutil.move(legacy_db, self.database_path)
                        self.log("Migrated database file from %s to %s", (legacy_db, self.database_path))
                        for ext in ("-wal", "-shm"):
                            legacy_wal = legacy_db + ext
                            if os.path.exists(legacy_wal):
                                try:
                                    shutil.move(legacy_wal, self.database_path + ext)
                                except Exception as e:
                                    self.log_debug("Failed to move legacy WAL file %s: %s", (legacy_wal, e))
                    except Exception as e:
                        self.log_debug("Failed to move legacy database file to %s: %s", (self.database_path, e))
                else:
                    # Target database already exists and is non-empty. Archive legacy database into backups/
                    os.makedirs(self.backup_dir, exist_ok=True)
                    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                    archived_legacy = os.path.join(self.backup_dir, f"deleech_legacy_{timestamp}.db")
                    try:
                        shutil.move(legacy_db, archived_legacy)
                        self.log(
                            "Legacy database found at %s. Archived to %s (active database already present at %s).",
                            (legacy_db, archived_legacy, self.database_path)
                        )
                        for ext in ("-wal", "-shm"):
                            legacy_wal = legacy_db + ext
                            if os.path.exists(legacy_wal):
                                try:
                                    os.remove(legacy_wal)
                                except Exception:
                                    pass
                    except Exception as e:
                        self.log_debug("Failed to archive legacy database file %s: %s", (legacy_db, e))

            # Check for legacy backup directory: data_folder_path/deleech_backups
            legacy_backup_dir = os.path.join(self.data_folder_path, "deleech_backups")
            if (
                os.path.abspath(legacy_backup_dir) != os.path.abspath(self.backup_dir)
                and os.path.exists(legacy_backup_dir)
                and os.path.isdir(legacy_backup_dir)
            ):
                os.makedirs(self.backup_dir, exist_ok=True)
                for fname in os.listdir(legacy_backup_dir):
                    src_file = os.path.join(legacy_backup_dir, fname)
                    dst_file = os.path.join(self.backup_dir, fname)
                    if not os.path.exists(dst_file):
                        try:
                            shutil.move(src_file, dst_file)
                        except Exception as e:
                            self.log_debug("Failed to move legacy backup %s: %s", (src_file, e))
                    else:
                        try:
                            os.remove(src_file)
                        except Exception:
                            pass
                try:
                    if not os.listdir(legacy_backup_dir):
                        os.rmdir(legacy_backup_dir)
                        self.log("Removed empty legacy backup directory: %s", legacy_backup_dir)
                except Exception as e:
                    self.log_debug("Failed to remove legacy backup directory %s: %s", (legacy_backup_dir, e))
        except Exception as e:
            self.log_debug("Error during legacy database migration check: %s", e)

    def _create_startup_backup(self):
        """Creates a timestamped backup of deleech.db at startup, keeping at most 10."""
        try:
            if not os.path.exists(self.database_path) or os.path.getsize(self.database_path) == 0:
                return

            os.makedirs(self.backup_dir, exist_ok=True)
            timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            backup_filename = f"deleech_backup_{timestamp}.db"
            backup_filepath = os.path.join(self.backup_dir, backup_filename)

            bck_conn = sqlite3.connect(backup_filepath)
            try:
                self.conn.backup(bck_conn)
            finally:
                bck_conn.close()

            self.log("Created startup backup of database: %s", backup_filename)
            self._prune_backups(prefix="deleech_backup_", max_count=10)
        except Exception as e:
            self.log_debug("Failed to create database startup backup: %s", e)

    def _prune_backups(self, prefix, max_count=10):
        """Prunes backup files starting with prefix to ensure at most max_count files remain."""
        try:
            if not os.path.exists(self.backup_dir):
                return
            matched = []
            for fname in os.listdir(self.backup_dir):
                if fname.startswith(prefix) and fname.endswith(".db"):
                    fpath = os.path.join(self.backup_dir, fname)
                    matched.append((fname, os.path.getmtime(fpath), fpath))
            matched.sort(key=lambda x: (x[0], x[1]))  # Oldest first
            while len(matched) > max_count:
                oldest_fname, _, oldest_path = matched.pop(0)
                try:
                    os.remove(oldest_path)
                    self.log_debug("Pruned old backup file: %s", oldest_fname)
                except Exception as e:
                    self.log_debug("Failed to remove old backup %s: %s", (oldest_path, e))
        except Exception as e:
            self.log_debug("Error pruning backups with prefix %s: %s", (prefix, e))

    def _get_latest_backup(self):
        """Returns the absolute path to the latest startup backup file, or None."""
        if not os.path.exists(self.backup_dir):
            return None
        backups = []
        for fname in os.listdir(self.backup_dir):
            if fname.startswith("deleech_backup_") and fname.endswith(".db"):
                fpath = os.path.join(self.backup_dir, fname)
                backups.append((fname, os.path.getmtime(fpath), fpath))
        if not backups:
            return None
        backups.sort(key=lambda x: (x[0], x[1]), reverse=True)  # Newest first
        return backups[0][2]

    def revert_to_latest_backup(self):
        """Reverts deleech.db to the latest startup backup file, archiving the current database as deleech_replaced_<timestamp>.db (max 10)."""
        latest_backup = self._get_latest_backup()
        if not latest_backup or not os.path.exists(latest_backup):
            self.log("Cannot revert: no backup file found in %s.", self.backup_dir)
            return False, "No backup files found."

        try:
            # 1. Archive current database with replacement timestamp
            if os.path.exists(self.database_path) and os.path.getsize(self.database_path) > 0:
                rep_timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                rep_filename = f"deleech_replaced_{rep_timestamp}.db"
                rep_filepath = os.path.join(self.backup_dir, rep_filename)

                rep_conn = sqlite3.connect(rep_filepath)
                try:
                    self.conn.backup(rep_conn)
                finally:
                    rep_conn.close()

                self.log("Archived replaced database to: %s", rep_filename)
                self._prune_backups(prefix="deleech_replaced_", max_count=10)

            # 2. Copy the backup into the open database. Replacing the file instead has no effect
            #    while another program has the database open.
            self._copy_backup_into_database(latest_backup)

            # 3. Re-run dbinit, clear and rehydrate in-memory state
            self.dbinit()
            self._share_requests.clear()
            self.probed_users.clear()
            self._rehydrate_state()
            self.trigger_ui_refresh()

            backup_name = os.path.basename(latest_backup)
            self.log("Successfully reverted database to latest backup: %s", backup_name)
            return True, f"Reverted to {backup_name}"
        except Exception as e:
            self.log("Failed to revert database to backup: %s", e)
            self.trigger_ui_refresh()
            return False, str(e)

    def _copy_backup_into_database(self, backup_path):
        """Replaces the content of the database in a single transaction, so it stays as it is if something fails."""

        deadline = time.monotonic() + self.REVERT_TIMEOUT

        def check_time(status, _remaining, _total):
            # Without this, SQLite would wait forever for another program to finish writing
            if status != sqlite3.SQLITE_DONE and time.monotonic() > deadline:
                raise TimeoutError("The database is in use by another program.")

        backup_conn = sqlite3.connect(backup_path)
        self.csr.close()

        try:
            if backup_conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("The backup is damaged.")

            backup_conn.backup(self.conn, progress=check_time)
        finally:
            backup_conn.close()
            self.csr = self.conn.cursor()

    def dbinit(self):
        self.log_debug("init db...")
        try:
            self.csr.execute("PRAGMA journal_mode=WAL;")
            self.csr.execute("PRAGMA synchronous=NORMAL;")
        except Exception as e:
            self.log_debug("Failed to set PRAGMA journal_mode/synchronous: %s", e)

        # Create startup backup once per session before executing schema migrations
        if not getattr(self, "_startup_backup_done", False):
            self._create_startup_backup()
            self._startup_backup_done = True

        sql = "CREATE TABLE IF NOT EXISTS strikes(" \
              "leecher TEXT NOT NULL UNIQUE, " \
              "strikes INTEGER, " \
              "strikedate DATETIME, " \
              "is_banned int(1) default 0, " \
              "strikes_total integer, " \
              "laststrikedate datetime, " \
              "unban_count int default 0, " \
              "unban_date datetime, " \
              "ban_end_date datetime" \
              ")"
        self.csr.execute(sql)
        self.conn.commit()

        # Check in-database user_version
        try:
            self.csr.execute("PRAGMA user_version;")
            db_version = self.csr.fetchone()[0]
        except Exception:
            db_version = 0

        # Never trust the stored version alone: databases created by earlier releases may have been
        # stamped with a version whose migrations never ran. All migrations below are idempotent.
        self.csr.execute("PRAGMA table_info(strikes);")
        strikes_columns = {row[1] for row in self.csr.fetchall()}
        if not {"mb_uploaded", "last_state"} <= strikes_columns:
            db_version = min(db_version, 1)
        self.csr.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='verified_peers'")
        if self.csr.fetchone() is None:
            db_version = min(db_version, 3)
        self.csr.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rudeness'")
        if self.csr.fetchone() is None:
            db_version = min(db_version, 4)

        # maintain database schema
        if db_version < 2:
            self.log_debug("update schema to version 2")
            for sql in (
                "alter table strikes add column mb_uploaded real default 0",
                "alter table strikes add column last_state TEXT"
            ):
                try:
                    self.csr.execute(sql)
                    self.conn.commit()
                except sqlite3.OperationalError:
                    pass  # column already exists, ignore
            db_version = 2

        if db_version < 3:
            self.log_debug("update schema to version 3")
            # no changes to schema
            db_version = 3

        if db_version < 4:
            self.log_debug("update schema to version 4")
            self.csr.execute(
                "CREATE TABLE IF NOT EXISTS verified_peers("
                "user TEXT NOT NULL UNIQUE, "
                "num_files INTEGER, "
                "num_folders INTEGER, "
                "shared_size_mb REAL, "
                "verified_at DATETIME"
                ")"
            )
            self.csr.execute("CREATE INDEX IF NOT EXISTS idx_strikes_leecher ON strikes(leecher);")
            self.csr.execute("CREATE INDEX IF NOT EXISTS idx_verified_user ON verified_peers(user);")
            self.conn.commit()
            db_version = 4

        # All reasons can be lost without harm, so there is no migration
        self.csr.execute(
            "CREATE TABLE IF NOT EXISTS reasons("
            "user TEXT NOT NULL, kind TEXT NOT NULL, reason TEXT, created_at DATETIME, PRIMARY KEY (user, kind))"
        )

        if db_version < 5:
            self.log_debug("update schema to version 5")
            self.csr.execute(
                "CREATE TABLE IF NOT EXISTS rudeness("
                "id INTEGER PRIMARY KEY, "
                "user TEXT NOT NULL, "
                "rated_at DATETIME, "
                "score INTEGER, "
                "reason TEXT, "
                "reaction TEXT"
                ")"
            )
            self.csr.execute("CREATE INDEX IF NOT EXISTS idx_rudeness_user ON rudeness(user);")
            self.conn.commit()
            db_version = 5

        try:
            self.csr.execute(f"PRAGMA user_version = {db_version};")
            self.conn.commit()
        except Exception as e:
            self.log_debug("Failed to set PRAGMA user_version: %s", e)

        self.settings["schema_version"] = db_version

        # Clean up stale entries older than 90 days from verified_peers and rudeness
        try:
            self.csr.execute("DELETE FROM verified_peers WHERE date(verified_at) < date('now', '-90 days')")
            self.csr.execute("DELETE FROM rudeness WHERE date(rated_at) < date('now', '-90 days')")
            self.conn.commit()
        except Exception:
            pass

    def _rehydrate_state(self):
        """Rehydrates the in-memory surveillance state machine (self.probed_users) from SQLite on startup."""
        try:
            self.csr.execute(
                "SELECT leecher, last_state, strikes, is_banned FROM strikes "
                "WHERE (is_banned = 1 OR strikes > 0 OR last_state IS NOT NULL) "
                "AND date(COALESCE(laststrikedate, strikedate, 'now')) >= date('now', '-90 days')"
            )
            rows = self.csr.fetchall()
            rehydrated_count = 0
            for leecher, last_state, strikes, is_banned in rows:
                if is_banned:
                    continue
                if last_state:
                    self.probed_users[leecher] = last_state
                    rehydrated_count += 1
                elif strikes and strikes > 0:
                    self.probed_users[leecher] = "processed_leecher01"
                    rehydrated_count += 1

            self.log_debug("Restored the status of %d leechers from the last 90 days.", rehydrated_count)
        except Exception as e:
            self.log_debug("Failed to rehydrate state machine from database: %s", e)

    def log_debug(self, msg, msg_args=None):
        if self.settings["debug_log"]:
            super().log(msg, msg_args)

    def loaded_notification(self):

        min_num_files = self.metasettings["num_files"]["minimum"]
        min_num_folders = self.metasettings["num_folders"]["minimum"]

        if self.settings["num_files"] < min_num_files:
            self.settings["num_files"] = min_num_files

        if self.settings["num_folders"] < min_num_folders:
            self.settings["num_folders"] = min_num_folders

        self.log("Require users to share a minimum of %d files in %d shared public folder(s).",
                 (self.settings["num_files"], self.settings["num_folders"]))
        if self.settings["auto_ban_leechers"]:
            self.log("Leechers will be banned after %s warnings",
                     self.settings["auto_ban_after"])

        self.dbinit()
        self._rehydrate_state()
        self._compile_banned_patterns()
        self._hook_plugin_settings_dialog()

        if self.settings.get("show_ui_tab", True):
            self._init_ui()

        self._start_periodic_refresh()
        self._connect_share_events()
        self._log_name_patterns()

        from pynicotine.events import events
        events.schedule(delay=24 * 3600, callback=self._log_name_patterns, repeat=True)

    def _suggest_name_patterns(self):
        """Looks for types of names that are common among leechers, but not among users who share enough."""

        recent = (datetime.now() - timedelta(days=name_patterns.RECENT_DAYS)).strftime("%Y-%m-%d")

        # One strike and no further downloads: most likely took a single file
        self.csr.execute("SELECT leecher, COALESCE(laststrikedate, '') >= ?, "
                         "COALESCE(strikes_total, 0) = 1 AND COALESCE(mb_uploaded, 0) = 0 "
                         "FROM strikes WHERE strikes_total > 0", [recent])
        leechers = [name_patterns.Leecher(*row) for row in self.csr.fetchall()]

        # Users accepted with numbers that are known to be fake don't count as sharers
        self.csr.execute("SELECT user, num_files, num_folders FROM verified_peers")
        sharers = {user for user, *counts in self.csr.fetchall() if tuple(counts) not in self.SUSPICIOUS_PATTERNS}
        sharers.update(self.core.buddies.users)

        return name_patterns.suggest_patterns(leechers, sharers, self._banned_patterns)

    @staticmethod
    def _describe_name_pattern(suggestion):
        return (f"{suggestion.pattern} matches {suggestion.num_leechers} leechers "
                f"({suggestion.num_one_file} of them took only one file) and {suggestion.num_sharers} sharing users, "
                f"for example {', '.join(suggestion.examples)}")

    def _log_name_patterns(self):
        """Logs new suggestions, each of them only once."""

        if self._is_unloaded:
            return

        try:
            for suggestion in self._suggest_name_patterns():
                if suggestion.pattern not in self.settings["logged_name_patterns"]:
                    self.settings["logged_name_patterns"].append(suggestion.pattern)
                    self.log("Possible bot names found: %s. To ban them, add the pattern in the plugin settings.",
                             self._describe_name_pattern(suggestion))
        except Exception as e:
            self.log("Failed to look for username patterns: %s", e)

    def name_patterns_command(self, _args, **_unused):

        suggestions = self._suggest_name_patterns()

        if not suggestions:
            self.output("No username patterns to suggest, apart from those in the DELEECH plugin settings.")
            return

        self.output("Possible bot names. To ban them, add the pattern in the DELEECH plugin settings:")

        for suggestion in suggestions:
            self.output(self._describe_name_pattern(suggestion))

    def _compile_banned_patterns(self):
        self._banned_patterns = []
        raw = self.settings.get("banned_name_patterns", "")
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                self._banned_patterns.append(re.compile(line))
                # self.log_debug("Loaded ban pattern: %s", line)
            except re.error as e:
                self.log("Invalid regex pattern '%s': %s", (line, e))
        self.log("Loaded %d banned name pattern(s).", len(self._banned_patterns))

    def _is_name_banned(self, user):
        for pattern in self._banned_patterns:
            if pattern.search(user):
                return pattern.pattern
        return None

    def on_auto_ban_leechers_toggled(self, switch, gparam):
        self.option_widgets["auto_ban_after"].set_sensitive(switch.get_active())

    def settings_changed_notification(self, before, after):
        if before.get("banned_name_patterns") != after.get("banned_name_patterns"):
            self._compile_banned_patterns()

        if any(before.get(key) != value for key, value in after.items() if key.startswith("rude_")):
            self._rude_paused_until = 0

        if before.get("show_ui_tab") != after.get("show_ui_tab"):
            if after.get("show_ui_tab"):
                self._init_ui()
            else:
                self._teardown_ui()

    def is_suspect_user(self, user, num_files, num_folders, shared_size=0, source="server"):
        """Evaluates whether share numbers warrant suspicion and deeper inspection."""
        try:
            num_files = int(num_files or 0)
        except (TypeError, ValueError):
            num_files = 0

        try:
            num_folders = int(num_folders or 0)
        except (TypeError, ValueError):
            num_folders = 0

        try:
            shared_size = int(shared_size or 0)
        except (TypeError, ValueError):
            shared_size = 0

        folders = max(num_folders, 1)
        files = max(num_files, 0)
        ratio = files / folders

        # Heuristic A: Dummy file / volume validation (applicable to both server and peer stats)
        if shared_size > 0:
            min_mb = self.settings.get("min_shared_mb", 0)
            if min_mb > 0 and (shared_size / (1024 * 1024)) < min_mb:
                self.log_debug("%s:\tsuspicious, total shared volume too small (%1.1f MB < %d MB)",
                               (user, shared_size / (1024 * 1024), min_mb))
                return True

            min_avg_kb = self.settings.get("min_avg_file_kb", 0)
            if min_avg_kb > 0 and files > 0:
                avg_kb = (shared_size / files) / 1024
                if avg_kb < min_avg_kb:
                    self.log_debug("%s:\tsuspicious, average file size too small (%1.1f KB < %d KB)",
                                   (user, avg_kb, min_avg_kb))
                    return True

        # Heuristics D & B: Server-side statistical suspicion triggers
        # Only used when source == "server" to force a peer share request; never directly convicts.
        if source == "server":
            # Match against curated suspicious patterns (e.g., 1000/50, 2000/100, 500/25, 100/50)
            if (num_files, num_folders) in self.SUSPICIOUS_PATTERNS:
                self.log_debug("%s:\tsuspicious, numbers typical for bots (%d files in %d folders)",
                               (user, num_files, num_folders))
                return True

            # More folders than files when folders > 5 indicates empty/dummy directories
            if folders > 5 and files < folders:
                self.log_debug("%s:\tsuspicious, more folders than files (%d files in %d folders)",
                               (user, files, folders))
                return True

            # Flat single-folder dump anomaly
            if ratio > 2000:
                self.log_debug("%s:\tsuspicious, more than 2000 files per folder", user)
                return True

        return False

    @staticmethod
    def _fibonacci(n):
        """Returns the n-th Fibonacci penalty duration in days (n=1 -> 1, n=2 -> 2, n=3 -> 3, n=4 -> 5...)."""
        if n <= 1:
            return 1
        a, b = 1, 2
        for _ in range(2, n):
            a, b = b, a + b
        return b

    def bans_2_days(self, bans):
        mode = self.settings.get("ban_progression", "fibonacci")
        if mode == "exponential":
            days = 10 ** (float(bans) / 5)
            return int(days)
        # Default: Fibonacci progression
        return self._fibonacci(int(bans))

    def check_user(self, user, num_files, num_folders, shared_size=0, source="server"):
        if source == "peer":
            self._share_requests.pop(user, None)

        if user not in self.probed_users:
            # We are not watching this user
            return

        if self.probed_users[user] == "okay":
            # User was already accepted previously, nothing to do
            return

        try:
            num_files = int(num_files or 0)
        except (TypeError, ValueError):
            num_files = 0

        try:
            num_folders = int(num_folders or 0)
        except (TypeError, ValueError):
            num_folders = 0

        try:
            shared_size = int(shared_size or 0)
        except (TypeError, ValueError):
            shared_size = 0

        source = str(source or "server")

        if (self.probed_users[user] == "requesting_shares" or self.probed_users[user] == "check_before_ban") and source != "peer":
            # Waiting for stats from peer, but received stats from server. Ignore.
            return

        size_desc = f"{shared_size / (1024 * 1024):1.1f} MB" if shared_size > 0 else "size unknown"
        self.log_debug("%s:\tchecking (%s, %d files, %d folders, %s)",
                       (user, source, num_files, num_folders, size_desc))

        meets_counts = (num_files >= self.settings["num_files"] and num_folders >= self.settings["num_folders"])

        # Validate minimum size and average size if size data is present
        min_mb = self.settings.get("min_shared_mb", 0)
        min_avg_kb = self.settings.get("min_avg_file_kb", 0)
        meets_size = True
        if shared_size > 0:
            if min_mb > 0 and (shared_size / (1024 * 1024)) < min_mb:
                meets_size = False
            if min_avg_kb > 0 and num_files > 0 and ((shared_size / num_files) / 1024) < min_avg_kb:
                meets_size = False

        is_suspect = self.is_suspect_user(user, num_files, num_folders, shared_size, source)

        if source == "server":
            # On server stats: suspicion forces a deep peer share check without immediate conviction
            if is_suspect:
                is_user_accepted = False
                force_user_check = True
            else:
                is_user_accepted = (meets_counts and meets_size)
                force_user_check = False
        else:
            # On peer stats (source == "peer"): ground truth is verified directly.
            is_user_accepted = (meets_counts and meets_size and not is_suspect)
            force_user_check = False

        if is_user_accepted or user in self.core.buddies.users:
            if is_user_accepted:
                self._accept_user(user, num_files, num_folders, shared_size, source)
            else:
                self.probed_users[user] = "okay"
                self.unstrike_leecher(user)
                self.log_debug("%s:\tbuddy is sharing %s files in %s folders. Not complaining.",
                               (user, num_files, num_folders))
            self.trigger_ui_refresh()
            return
        else:
            # user was not accepted or buddy - check if a ban is pending
            if self.probed_users[user] == "check_before_ban":
                self.log_debug("%s:\tstill not sharing enough (%s files in %s folders), ban at next upload",
                               (user, num_files, num_folders))
                self.probed_users[user] = "pending_ban"
                try:
                    self.csr.execute("UPDATE strikes SET last_state=? WHERE leecher=?", ["pending_ban", user])
                    self.conn.commit()
                except Exception:
                    pass
                self.trigger_ui_refresh()
                return

        if not (self.probed_users[user].startswith("requesting") or self.probed_users[user] == "check_before_ban"):
            # We already dealt with the user this session
            self.log_debug("%s:\talready known as leecher, no change (%s)",
                           (user, self._describe_state(self.probed_users[user])))
            return

        self.csr.execute("SELECT strikes, last_state FROM strikes WHERE leecher=?", [user])
        row = self.csr.fetchone()
        if row is not None:
            # Returning leecher from a previous session or existing strike history
            strikes, last_state = row
            resumed_state = last_state if (last_state and last_state.startswith("processed_leecher")) else "processed_leecher01"
            self.probed_users[user] = resumed_state
            self.log_debug("%s:\tknown leecher from earlier, continuing with warnings%s",
                           (user, self._describe_strikes(strikes)))
            self.trigger_ui_refresh()
            return

        if (num_files <= 0 or num_folders <= 0 or force_user_check) and self.probed_users[user] != "requesting_shares":
            self.log_debug("%s:\tneeds verification, requesting share list", user)
            self.probed_users[user] = "requesting_shares"
            # Silence alone doesn't count against users, only together with too few files or numbers typical for bots
            is_plausible = (meets_counts and meets_size and (num_files, num_folders) not in self.SUSPICIOUS_PATTERNS)
            self._request_shares(user, (num_files, num_folders, shared_size) if is_plausible else None)
            self.trigger_ui_refresh()
            return

        self.probed_users[user] = "pending_leecher"
        try:
            self.csr.execute("UPDATE strikes SET last_state=? WHERE leecher=?", ["pending_leecher", user])
            self.conn.commit()
        except Exception:
            pass
        self._set_reason(user, "leecher", "No files shared" if num_files <= 0 else "Shares too little")
        self.log_debug("%s:\tnot sharing enough (%s files in %s folders), treated as leecher, warning at next upload",
                       (user, num_files, num_folders))
        self.trigger_ui_refresh()

    def _accept_user(self, user, num_files, num_folders, shared_size, source):
        self.probed_users[user] = "okay"
        self.unstrike_leecher(user)
        self._clear_reason(user, "leecher")
        self.log_debug("%s:\tokay, sharing %s files in %s folders (%s).", (user, num_files, num_folders, source))
        try:
            self.csr.execute(
                "INSERT OR REPLACE INTO verified_peers(user, num_files, num_folders, shared_size_mb, verified_at) "
                "VALUES (?, ?, ?, ?, STRFTIME('%Y-%m-%d %H:%M:%f', 'now'))",
                [user, num_files, num_folders, shared_size / (1024 * 1024)]
            )
            self.conn.commit()
        except Exception as e:
            self.log_debug("%s:\tfailed to record as verified peer: %s", (user, e))

    def _request_shares(self, user, server_counts=None):
        """Asks for the share list. Pass server counts that are good enough to accept if the user stays silent."""

        request = self._share_requests[user] = ShareRequest(server_counts)
        self.core.userbrowse.request_user_shares(user)
        self._schedule_share_request_check(user, request, self.SHARE_REPLY_MINUTES * 60)

    def _schedule_share_request_check(self, user, request, delay):
        from pynicotine.events import events
        events.schedule(delay=delay, callback=self._check_share_request, callback_args=(user, request))

    def _check_share_request(self, user, request):
        """Called when the time to answer is over."""

        if self._is_unloaded or self._share_requests.get(user) is not request or request.outcome:
            # Answered, failed or replaced in the meantime
            return

        if not self.core.users.login_status or self.core.users.statuses.get(user) == 0:
            self._on_share_request_failed(user, "offline")
            return

        if request.progress_at is not None:
            if time.monotonic() - request.progress_at < self.SHARE_PROGRESS_SECONDS:
                self.log_debug("%s:\tshare list is still arriving, waiting", user)
                self._schedule_share_request_check(user, request, self.SHARE_PROGRESS_SECONDS)
            else:
                self._on_share_request_failed(user, "share list arrived only partly")
            return

        self._on_share_request_ignored(user, request)

    def _on_share_request_failed(self, user, reason):
        """The user had no chance to answer, so this doesn't count against them."""

        state = self.probed_users.get(user)

        if state == "check_before_ban":
            self._share_requests[user].outcome = ShareRequest.FAILED
        else:
            del self._share_requests[user]

            if state == "requesting_shares":
                # Check again on the next queue attempt
                del self.probed_users[user]

        self.log_debug("%s:\tshare request failed (%s), trying again later", (user, reason))
        self.trigger_ui_refresh()

    def _on_share_request_ignored(self, user, request):

        state = self.probed_users.get(user)
        self.log_debug("%s:\tno reply to share request within %d minutes", (user, self.SHARE_REPLY_MINUTES))

        if state == "check_before_ban":
            # Banned when the next upload starts
            request.outcome = ShareRequest.IGNORED
            return

        del self._share_requests[user]

        if state != "requesting_shares":
            return

        if not request.server_counts:
            self._set_reason(user, "leecher", "No share list sent")

        if request.server_counts:
            self._accept_user(user, *request.server_counts, source="server, unverified")
        elif request.has_upload_started:
            self._warn_leecher(user)
        else:
            self.probed_users[user] = "pending_leecher"
            self.log_debug("%s:\ttreated as leecher, warning at next upload", user)

        self.trigger_ui_refresh()

    def _on_peer_connection_lost(self, username, msgs=None, **_unused):
        """The connection couldn't be made, or was closed. The messages are those that weren't delivered."""

        request = self._share_requests.get(username)

        if request is None or request.outcome:
            return

        from pynicotine.slskmessages import SharedFileListRequest

        if any(isinstance(msg, SharedFileListRequest) for msg in msgs or ()):
            self._on_share_request_failed(username, "no connection")
        elif request.progress_at is not None:
            self._on_share_request_failed(username, "connection lost")

        # Otherwise, the request was delivered. Idle connections are closed after a minute, so this means nothing.

    def _on_share_list_progress(self, username, *_args, **_unused):

        if username in self._share_requests:
            self._share_requests[username].progress_at = time.monotonic()

    def _connect_share_events(self):

        from pynicotine.events import events

        for event_name, callback in self._share_events:
            events.connect(event_name, callback)

    def _disconnect_share_events(self):

        from pynicotine.events import events

        for event_name, callback in self._share_events:
            try:
                events.disconnect(event_name, callback)
            except (KeyError, ValueError):
                # Not connected, since the plugin failed to load
                pass

    def upload_queued_notification(self, user, virtual_path, real_path):

        self._seen_users[user] = datetime.now()

        # Pattern ban: immediate ban, no warnings, no strike process
        matched_pattern = self._is_name_banned(user)
        if matched_pattern:
            if not self.core.network_filter.is_user_banned(user):
                self.log_debug("%s:\tname matches banned pattern '%s', banning immediately.", (user, matched_pattern))
                self._set_reason(user, "ban", "Name pattern")
                self.core.network_filter.ban_user(user)
            return

        if user in self.probed_users:
            return

        # Check if user was verified within the configured cache window
        cache_days = self.settings.get("verified_cache_days", 14)
        if cache_days > 0:
            try:
                self.csr.execute(
                    "SELECT num_files, num_folders, shared_size_mb, verified_at FROM verified_peers "
                    "WHERE user=? AND date(verified_at) >= date('now', ?)",
                    [user, f"-{cache_days} days"]
                )
                cached = self.csr.fetchone()
                if cached:
                    num_f, num_d, sz_mb, v_date = cached
                    self.log_debug("%s:\trecognized as verified peer (%d files, %d dirs, %1.1f MB, cached on %s)",
                                   (user, num_f, num_d, sz_mb or 0.0, v_date))
                    self.probed_users[user] = "okay"
                    return
            except Exception as e:
                self.log_debug("%s:\tfailed to look up verified peer: %s", (user, e))

        # reset strikes if no recent events
        self.csr.execute("UPDATE strikes set strikes=0, strikedate=null, last_state=null where date(strikedate) < date('now', '-90 days') and leecher=?", [user])
        if self.csr.rowcount > 0:
            self.log_debug("%s:\tolder strikes cleared", user)
        self.conn.commit()

        self.probed_users[user] = "requesting_stats"

        if user not in self.core.users.watched:
            # Transfer manager will request the stats from the server shortly
            return

        self.core.users.request_user_stats(user)

    def user_status_notification(self, user, status, privileged):
        if self.core.network_filter.is_user_banned(user): # did we ban this user?
            self.log_debug("%s:\tuser was banned by us", user)
            self.csr.execute("update strikes set is_banned=1 where leecher=?", [user])
            self.conn.commit()
            # Only bans set by the strike process have an end date. Manual bans don't, and never expire.
            self.csr.execute("SELECT leecher, strikes, ban_end_date FROM strikes where ban_end_date is not null and leecher=?", [user])
            rows = self.csr.fetchall()
            for leecher, strikes, ban_end_date in rows:
                self.log_debug("%s:\tban end date recorded: %s", (user, ban_end_date))
                try:
                    end_of_ban = datetime.strptime(ban_end_date, '%Y-%m-%d %H:%M:%S.%f')
                except ValueError:
                    end_of_ban = datetime.strptime(ban_end_date, '%Y-%m-%d %H:%M:%S')
                self.log_debug("%s:\tuser was banned after %d strikes, ban expires %s", (user, strikes, end_of_ban))
                if end_of_ban < datetime.now() and self.settings["auto_unban_leechers"]: # has the ban expired?
                    self.log_debug("%s:\tban has expired, unban", user)
                    self.unstrike_leecher(leecher)
            self.trigger_ui_refresh()
        else:
            # Unbanned outside the plugin: drop the old end date, so it isn't applied to a later manual ban
            self.csr.execute("update strikes set is_banned=0, ban_end_date=NULL where is_banned=1 and leecher=?", [user])
            is_unbanned = self.csr.rowcount > 0
            self._clear_reason(user, "ban")

            if is_unbanned:
                self.trigger_ui_refresh()

    def user_stats_notification(self, user, stats):
        try:
            num_files = int(stats.get("files") or 0)
        except (TypeError, ValueError):
            num_files = 0

        try:
            num_folders = int(stats.get("dirs") or 0)
        except (TypeError, ValueError):
            num_folders = 0

        try:
            shared_size = int(stats.get("shared_size") or 0)
        except (TypeError, ValueError):
            shared_size = 0

        source = stats.get("source") or "server"

        self.check_user(
            user,
            num_files=num_files,
            num_folders=num_folders,
            shared_size=shared_size,
            source=source
        )

    def strike_leecher(self, user):
        if self.probed_users[user].startswith("processed_leecher"):
            self.log("%s:\tstriking", user)

            self.csr.execute("insert or ignore into strikes(leecher, strikes, strikedate, laststrikedate, strikes_total) "
                             "values (?, ?, ?, ?, ?)",
                             [user, 0, datetime.now(), datetime.now(), 0])
            self.csr.execute("update strikes set "
                             "strikes=strikes+1, strikes_total=strikes_total+1, "
                             "strikedate=STRFTIME('%Y-%m-%d %H:%M:%f', 'now'), "
                             "laststrikedate=STRFTIME('%Y-%m-%d %H:%M:%f', 'now'), "
                             "last_state=? where leecher=?",
                             [self.probed_users[user], user])
            self.conn.commit()

        # Remove from verified_peers if struck or marked as leecher
        try:
            self.csr.execute("DELETE FROM verified_peers WHERE user=?", [user])
            self.conn.commit()
        except Exception:
            pass

        # we need to get these numbers regardless of whether warning level was raised
        self._ensure_strike_row(user)
        self.csr.execute("SELECT leecher, strikes, unban_count FROM strikes where leecher=?", [user])
        rows = self.csr.fetchall()
        num_strikes = int(rows[0][1])
        unban_count = int(rows[0][2])

        # only output this message if warning level was actually raised before
        if self.probed_users[user].startswith("processed_leecher"):
            self.log_debug("%s:\twarning level set to %s", (user, num_strikes))

        if num_strikes >= self.settings["auto_ban_after"] or self.probed_users[user] == "leecher_exceeded_quota":
            if self.probed_users[user] == "pending_ban" or self.probed_users[user] == "leecher_exceeded_quota":
                self.log("%s:\tbanning leecher after %s warnings", (user, num_strikes))
                ban_days = self.bans_2_days(unban_count + 1)
                self.log_debug("%s:\tunban_count: %d, ban_days: %d", (user, unban_count, ban_days))
                ban_end_date = datetime.now() + timedelta(days=ban_days)
                self.csr.execute("update strikes set is_banned=1, ban_end_date=?, last_state=? where leecher=?",
                                 [ban_end_date, self.probed_users[user], user])
                self.conn.commit()
                self._set_reason(user, "ban", "Quota exceeded" if self.probed_users[user] == "leecher_exceeded_quota"
                                 else f"{num_strikes} warnings")
                self.core.network_filter.ban_user(user)
                if self.settings["ban_message"]:
                    self._warned_users.add(user)
                    for line in self.settings["ban_message"].splitlines():
                        for placeholder, option_key in self.PLACEHOLDERS.items():
                            line = line.replace(placeholder, str(self.settings[option_key]))
                        line = line.replace("%leecher%", user)
                        self.send_private(user, line, show_ui=self.settings["open_private_chat"], switch_page=False)
            else:
                self._start_final_check(user)

        self.trigger_ui_refresh()

    def _start_final_check(self, user):
        self.probed_users[user] = "check_before_ban"
        try:
            self.csr.execute("UPDATE strikes SET last_state=? WHERE leecher=?", ["check_before_ban", user])
            self.conn.commit()
        except Exception:
            pass
        self.log_debug("%s:\tfinal request shares before ban", user)
        self._request_shares(user)

    def _ensure_strike_row(self, user):
        self.csr.execute("insert or ignore into strikes(leecher, strikes, strikes_total, mb_uploaded) "
                         "values (?, 0, 0, 0)", [user])

    def unstrike_leecher(self, user, lift_manual_ban=False):
        self.csr.execute("update strikes set strikes=0, strikedate=null, mb_uploaded=0, last_state=null where leecher=? and strikes > 0", [user])
        if self.csr.rowcount > 0:
            self.log_debug("%s:\tstrikes reset", user)
        self.conn.commit()

        if self.core.network_filter.is_user_banned(user):
            if not lift_manual_ban:
                self.csr.execute("SELECT 1 FROM strikes WHERE leecher=? AND ban_end_date IS NOT NULL", [user])
                if self.csr.fetchone() is None:
                    self.log_debug("%s:\tban was not set by the strike process, keeping it", user)
                    self.trigger_ui_refresh()
                    return

            self.log("%s:\tunban", user)
            self.core.network_filter.unban_user(user)
            self._clear_reason(user, "ban")
            self.csr.execute("update strikes set is_banned=0, unban_count=unban_count+1, unban_date=STRFTIME('%Y-%m-%d %H:%M:%f', 'now'), ban_end_date=NULL, "
                             "mb_uploaded=0, last_state=NULL where leecher=?", [user])
            self.conn.commit()

            # Forget the state that led to the ban, so the user is checked again on their next queue attempt
            if self.probed_users.get(user) != "okay":
                self.probed_users.pop(user, None)

        self.trigger_ui_refresh()

    def _warn_leecher(self, user):
        self.probed_users[user] = "processed_leecher01"

        if self.settings["auto_ban_leechers"]:
            self.strike_leecher(user)

        if not self.settings["message"]:
            self.log_debug("%s:\tnot msgd to leecher due to plugin settings.", user)
            self.trigger_ui_refresh()
            return

        self._warned_users.add(user)

        for line in self.settings["message"].splitlines():
            for placeholder, option_key in self.PLACEHOLDERS.items():
                line = line.replace(placeholder, str(self.settings[option_key]))
            line = line.replace("%leecher%", user)
            self.send_private(user, line, show_ui=self.settings["open_private_chat"], switch_page=False)

        self.log_debug("%s:\tmsgd leecher", user)

    def upload_finished_notification(self, user, virtual_path, real_path):
        if self.probed_users.get(user, "okay") != "okay":
            # May not be active anymore
            self.trigger_ui_refresh()

    def upload_started_notification(self, user, virtual_path, real_path):

        self._seen_users[user] = datetime.now()

        if user not in self.probed_users:
            return

        self.log_debug("%s:\tupload started - status: %s", (user, self._describe_state(self.probed_users[user])))

        share_request = self._share_requests.get(user)

        if share_request is not None:
            share_request.has_upload_started = True

        if self.probed_users[user] in ("check_before_ban", "pending_ban"):
            # The warning limit may have been raised since the ban was prepared
            self._ensure_strike_row(user)
            self.csr.execute("SELECT strikes FROM strikes WHERE leecher=?", [user])
            num_strikes = int(self.csr.fetchone()[0] or 0)
            if num_strikes < self.settings["auto_ban_after"]:
                self.log_debug("%s:\tonly %d of %d warnings, resuming warnings instead of banning",
                               (user, num_strikes, self.settings["auto_ban_after"]))
                self.probed_users[user] = "processed_leecher01"

        is_final_request_ignored = share_request is not None and share_request.outcome == ShareRequest.IGNORED

        if (self.probed_users[user].startswith("processed_leecher")
                or (self.probed_users[user] == "check_before_ban" and not is_final_request_ignored)):
            file_size = os.path.getsize(real_path) / (1024 * 1024)
            self.log_debug("%s:\tdownloading %1.1f MB.", (user, file_size))

            # Without auto-ban, leechers are never struck, so their row may not exist yet
            self._ensure_strike_row(user)
            self.csr.execute("update strikes set mb_uploaded = mb_uploaded+?, last_state=? where leecher=?", [file_size, self.probed_users[user], user])
            self.conn.commit()

            self.csr.execute("SELECT mb_uploaded FROM strikes where leecher=?", [user])
            rows = self.csr.fetchall()
            mb_uploaded = int(rows[0][0])
            self.log_debug("%s:\tdownloading %1.1f MB total so far.", (user, mb_uploaded))
            if mb_uploaded > self.settings["leecher_quota_mb"]:
                self.log_debug("%s:\tquota was exceeded", user)
                self.probed_users[user] = "leecher_exceeded_quota"
                self.strike_leecher(user)

        if self.probed_users[user] == "pending_leecher":

            self._warn_leecher(user)

        elif self.probed_users[user].startswith("processed_leecher"):
            llevel = int(self.probed_users[user][-2:])
            if llevel < self.settings["msg_repeat_after"] - 1:
                llevel += 1
                self.probed_users[user] = "processed_leecher{:02d}".format(llevel)
            else:
                self.probed_users[user] = "pending_leecher"
            try:
                self.csr.execute("UPDATE strikes SET last_state=? WHERE leecher=?", [self.probed_users[user], user])
                self.conn.commit()
            except Exception:
                pass

        elif self.probed_users[user] == "check_before_ban":
            if not self.settings["auto_ban_leechers"]:
                pass

            elif is_final_request_ignored:
                # Don't let the user keep downloading by ignoring the request
                self.log_debug("%s:\tno reply to final share request, banning", user)
                self.probed_users[user] = "pending_ban"
                self.strike_leecher(user)

            elif share_request is None or share_request.outcome == ShareRequest.FAILED:
                # Never reached the user, or Nicotine+ was restarted since
                self.log_debug("%s:\trepeating final share request", user)
                self._request_shares(user)

            else:
                self.log_debug("%s:\twaiting for reply to final share request", user)

        elif self.probed_users[user].startswith("pending_ban"):
            self.strike_leecher(user)

        self.trigger_ui_refresh()

    # -------------------------------------------------------------------------
    # Rud-o-meter (AI rating of replies to warnings)
    # -------------------------------------------------------------------------

    def incoming_private_chat_notification(self, user, line):

        if self.settings["rude_provider"] == rudometer.PROVIDER_OFF or not line.strip():
            return

        if user in self._rude_lines:
            # More lines of a reply we are already collecting
            if len(self._rude_lines[user]) < self.RUDE_MAX_LINES:
                self._rude_lines[user].append(line)
            return

        if user in self.core.buddies.users or not self._was_warned_recently(user):
            return

        self._rude_lines[user] = [line]

        from pynicotine.events import events
        events.schedule(delay=self.RUDE_COLLECT_SECONDS, callback=self._rate_reply, callback_args=(user,))

    def _was_warned_recently(self, user):
        if user in self._warned_users:
            return True

        self.csr.execute("SELECT 1 FROM strikes WHERE leecher=? AND strikes_total > 0 AND laststrikedate >= datetime('now', ?)",
                         [user, f"-{self.RUDE_REPLY_DAYS} days"])
        return self.csr.fetchone() is not None

    def _rate_reply(self, user):

        lines = self._rude_lines.pop(user, None)

        if self._is_unloaded or not lines:
            return

        now = time.monotonic()
        self._rude_calls = [(when, name) for when, name in self._rude_calls if when > now - 24 * 3600]

        if now < self._rude_paused_until:
            self.log_debug("%s:\treply not rated, rud-o-meter is paused after an error", user)
            return

        if (len(self._rude_calls) >= self.RUDE_MAX_DAILY
                or sum(name == user for _when, name in self._rude_calls) >= self.RUDE_MAX_DAILY_PER_USER):
            self.log_debug("%s:\treply not rated, daily rud-o-meter limit reached", user)
            return

        self._rude_calls.append((now, user))
        self._start_rating(user, "\n".join(lines))

    def _start_rating(self, user, text):
        """Rates a text in the background. If user is None, this is only a test."""

        provider = self.settings["rude_provider"]
        api_key = model = base_url = ""

        if provider == rudometer.PROVIDER_CLAUDE:
            api_key, model = self.settings["rude_claude_api_key"], self.settings["rude_claude_model"]
        elif provider == rudometer.PROVIDER_CHATGPT:
            model = self.settings["rude_chatgpt_model"]
        elif provider == rudometer.PROVIDER_OPENROUTER:
            model = self.settings["rude_openrouter_model"]
        elif provider == rudometer.PROVIDER_OTHER:
            api_key, model = self.settings["rude_other_api_key"], self.settings["rude_other_model"]
            base_url = self.settings["rude_other_url"]

        rater = rudometer.RudenessRater(provider, api_key, model, base_url, self.rude_accounts.get(provider))
        text = rudometer.remove_names(text, [user, self.core.users.login_username])
        threading.Thread(
            target=self._rate_in_background, args=(rater, user, text, self.settings["message"]),
            name="DeleechRudometer", daemon=True
        ).start()

    def _rate_in_background(self, rater, user, text, request_text):

        from pynicotine.events import events

        try:
            score, reason = rater.rate(text, request_text)

        except rudometer.RatingError as error:
            events.invoke_main_thread(self._on_rating_failed, user, str(error), error.pause)

        except Exception as error:
            events.invoke_main_thread(self._on_rating_failed, user, f"unexpected error: {error!r}", 300)

        else:
            events.invoke_main_thread(self._on_rated, user, score, reason)

    def _on_rating_failed(self, user, message, pause):

        if self._is_unloaded:
            return

        if user is not None:
            self._rude_paused_until = max(self._rude_paused_until, time.monotonic() + pause)

        if user is None:
            self.log("Rud-o-meter: could not rate the test: %s", message)
        else:
            self.log("%s:\trud-o-meter could not rate the reply: %s", (user, message))

    def _on_rated(self, user, score, reason):

        if self._is_unloaded:
            return

        if user is None:
            self._rude_paused_until = 0
            self.log("Rud-o-meter test: %s/10 (%s)", (score, reason))
            return

        if score < min(self.settings[key] for key in
                       ("rude_show_from", "rude_strike_from", "rude_temp_ban_from", "rude_ban_from")):
            self.log_debug("%s:\trud-o-meter %s/10 (%s)", (user, score, reason))
            return

        is_trial = self.settings["rude_trial_mode"]
        reaction = "shown"

        if score >= self.settings["rude_ban_from"] and self._ban_for_rudeness(user, is_trial):
            reaction = "would ban" if is_trial else "banned"

        elif score >= self.settings["rude_temp_ban_from"] and not self.core.network_filter.is_user_banned(user):
            days = self._ban_temporarily_for_rudeness(user, is_trial)
            reaction = f"{'would ban' if is_trial else 'banned'} for {days} {'day' if days == 1 else 'days'}"

        elif score >= self.settings["rude_strike_from"] and self._strike_for_rudeness(user, is_trial):
            reaction = "would strike" if is_trial else "extra strike"

        self.csr.execute("INSERT INTO rudeness(user, rated_at, score, reason, reaction) "
                         "VALUES (?, STRFTIME('%Y-%m-%d %H:%M:%f', 'now'), ?, ?, ?)", [user, score, reason, reaction])
        self.conn.commit()
        self.log("%s:\trud-o-meter %s/10 (%s) - %s", (user, score, reason, reaction))
        self.trigger_ui_refresh()

    def _ban_for_rudeness(self, user, is_trial):
        """Returns False if the user is banned permanently already."""

        self._ensure_strike_row(user)

        if self.core.network_filter.is_user_banned(user):
            self.csr.execute("SELECT 1 FROM strikes WHERE leecher=? AND ban_end_date IS NOT NULL", [user])
            if self.csr.fetchone() is None:
                return False

        if not is_trial:
            # Bans without an end date are never lifted automatically
            self._set_reason(user, "ban", "Rudeness")
            self.csr.execute("UPDATE strikes SET is_banned=1, ban_end_date=NULL, last_state=NULL WHERE leecher=?", [user])
            self.csr.execute("DELETE FROM verified_peers WHERE user=?", [user])
            self.conn.commit()
            self.probed_users.pop(user, None)
            self.core.network_filter.ban_user(user)

        return True

    def _ban_temporarily_for_rudeness(self, user, is_trial):
        """Bans as long as the next ban for leeching would last. Returns the number of days."""

        self._ensure_strike_row(user)
        self.csr.execute("SELECT unban_count FROM strikes WHERE leecher=?", [user])
        days = self.bans_2_days((self.csr.fetchone()[0] or 0) + 1)

        if not is_trial:
            self._set_reason(user, "ban", "Rudeness")
            self.csr.execute("UPDATE strikes SET is_banned=1, ban_end_date=?, last_state=NULL WHERE leecher=?",
                             [str(datetime.now() + timedelta(days=days)), user])
            self.csr.execute("DELETE FROM verified_peers WHERE user=?", [user])
            self.conn.commit()
            self.probed_users.pop(user, None)
            self.core.network_filter.ban_user(user)

        return days

    def _strike_for_rudeness(self, user, is_trial):
        """Returns False if strikes don't apply, because the user shares enough by now or is about to be banned anyway."""

        state = self.probed_users.get(user, "")
        is_active_leecher = not state or state == "pending_leecher" or state.startswith("processed_leecher")

        if (not self.settings["auto_ban_leechers"] or not is_active_leecher
                or self.core.network_filter.is_user_banned(user)):
            return False

        if not is_trial:
            self._ensure_strike_row(user)
            self.csr.execute("UPDATE strikes SET strikes=strikes+1, strikes_total=strikes_total+1, "
                             "strikedate=STRFTIME('%Y-%m-%d %H:%M:%f', 'now'), "
                             "laststrikedate=STRFTIME('%Y-%m-%d %H:%M:%f', 'now') WHERE leecher=?", [user])
            self.conn.commit()
            self.csr.execute("SELECT strikes FROM strikes WHERE leecher=?", [user])

            if state and self.csr.fetchone()[0] >= self.settings["auto_ban_after"]:
                self._start_final_check(user)

        return True

    def rudometer_command(self, args, **_unused):

        if not args.strip():
            return False

        if self.settings["rude_provider"] == rudometer.PROVIDER_OFF:
            self.output("Select an AI service in the DELEECH plugin settings first.")
            return True

        self.output("Rating the text, the result will appear in the log.")
        self._start_rating(None, args)
        return True

    def _sign_in_to_ai_service(self, account, callback):
        """Calls back in the main thread, with an error message or None."""

        from pynicotine.events import events
        from pynicotine.utils import open_uri

        def sign_in():
            error_message = None

            try:
                account.sign_in(lambda url: events.invoke_main_thread(open_uri, url))
            except rudometer.RatingError as error:
                error_message = str(error)
            except Exception as error:
                error_message = f"unexpected error: {error!r}"

            events.invoke_main_thread(on_finished, error_message)

        def on_finished(error_message):
            if self._is_unloaded:
                return

            if error_message is None:
                self._rude_paused_until = 0

            self.log("Rud-o-meter: %s", error_message or f"signed in to {account.name}")
            callback(error_message)

        threading.Thread(target=sign_in, name="DeleechSignIn", daemon=True).start()

    def _sign_out_of_ai_service(self, account):

        from pynicotine.events import events

        def sign_out():
            hint = account.sign_out()
            events.invoke_main_thread(self.log, "Rud-o-meter: signed out of %s. %s", (account.name, hint))

        threading.Thread(target=sign_out, name="DeleechSignOut", daemon=True).start()

    def _inject_rudometer_ui(self, dialog):

        for option_name in ("rude_claude_api_key", "rude_other_api_key"):
            dialog.option_widgets[option_name].set_visibility(False)

        for account in self.rude_accounts.values():
            self._add_account_row(dialog.primary_container, account)

        self._add_rudeness_scale(dialog.option_widgets["rude_show_from"].get_parent())

    def _add_rudeness_scale(self, next_row):
        """Explains the scores, above the settings that refer to them."""

        from gi.repository import Gtk

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, visible=True)
        grid = Gtk.Grid(column_spacing=12, row_spacing=6, visible=True)

        def add_label(container, text, *position, **properties):
            label = Gtk.Label(label=text, xalign=0, yalign=0, visible=True, **properties)

            if position:
                container.attach(label, *position, 1, 1)
            else:
                self._pack_widget(container, label)

        add_label(box, "Rud-o-meter scale, with examples:", wrap=True)
        self._pack_widget(box, grid)

        for row, (score, meaning, example) in enumerate(rudometer.SCALE):
            add_label(grid, score, 0, row)
            add_label(grid, f"{meaning}\n\u201c{example}\u201d", 1, row, wrap=True, hexpand=True)

        add_label(box, "To see the score of any other text, enter /rudometer <text> in a chat.", wrap=True)

        container = next_row.get_parent()

        if hasattr(container, "insert_child_after"):
            container.insert_child_after(box, next_row.get_prev_sibling())
        else:
            position = container.get_children().index(next_row)
            container.add(box)
            container.reorder_child(box, position)

    def _add_account_row(self, container, account):

        from gi.repository import Gtk

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, visible=True)
        label = Gtk.Label(xalign=0, hexpand=True, wrap=True, visible=True)
        button = Gtk.Button(valign=Gtk.Align.CENTER, visible=True)

        def update(message=None):
            label.set_text(message or account.status)
            button.set_label(f"Sign out of {account.name}" if account.is_signed_in else f"Continue with {account.name}")
            button.set_sensitive(not account.is_signing_in)

        def on_finished(error_message):
            # The dialog may have been closed or loaded again in the meantime
            if row.get_parent() is not None:
                update(error_message)

        def on_clicked(_button):
            button.set_sensitive(False)

            if account.is_signed_in:
                self._sign_out_of_ai_service(account)
                label.set_text(f"Signed out of {account.name}.")
                return

            label.set_text("Please continue in your web browser...")
            self._sign_in_to_ai_service(account, on_finished)

        button.connect("clicked", on_clicked)
        update()
        self._pack_widget(row, label)
        self._pack_widget(row, button)
        self._pack_widget(container, row)

    # -------------------------------------------------------------------------
    # Configuration Dialog Backup Hook
    # -------------------------------------------------------------------------

    def _hook_plugin_settings_dialog(self):
        try:
            from pynicotine.gtkgui.dialogs.pluginsettings import PluginSettings
            if getattr(PluginSettings, "_deleech_backup_hooked", False):
                return
            orig_load_options = PluginSettings.load_options

            def deleech_load_options(dlg, plugin_name, metasettings):
                orig_load_options(dlg, plugin_name, metasettings)
                try:
                    p_name = getattr(self, "internal_name", "DELEECH")
                    if plugin_name in ("DELEECH", p_name, "deleech"):
                        self._inject_rudometer_ui(dlg)
                        self._inject_configuration_backup_ui(dlg)
                except Exception as e:
                    self.log_debug("Failed to inject backup UI in PluginSettings: %s", e)

            PluginSettings.load_options = deleech_load_options
            PluginSettings._deleech_backup_hooked = True
            PluginSettings._deleech_orig_load_options = orig_load_options
            self.log_debug("Hooked PluginSettings dialog for DELEECH backup controls.")
        except Exception as e:
            self.log_debug("Could not hook PluginSettings: %s", e)

    def _unhook_plugin_settings_dialog(self):
        try:
            from pynicotine.gtkgui.dialogs.pluginsettings import PluginSettings
            if getattr(PluginSettings, "_deleech_backup_hooked", False):
                PluginSettings.load_options = getattr(PluginSettings, "_deleech_orig_load_options", PluginSettings.load_options)
                PluginSettings._deleech_backup_hooked = False
                self.log_debug("Unhooked PluginSettings dialog.")
        except Exception:
            pass

    def _inject_configuration_backup_ui(self, dialog):
        try:
            from gi.repository import Gtk
            from pynicotine.gtkgui.widgets.theme import add_css_class

            latest = self._get_latest_backup()
            latest_text = f"Latest startup backup: {os.path.basename(latest)}" if latest else "No database backups available."

            heading = Gtk.Label(label="Database Backups", xalign=0, margin_top=12, visible=True)
            add_css_class(heading, "heading")

            backup_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, visible=True)
            info_label = Gtk.Label(label=latest_text, xalign=0, hexpand=True, wrap=True, visible=True)
            btn_revert = Gtk.Button(
                label="Restore\u2026", valign=Gtk.Align.CENTER, sensitive=bool(latest), visible=True)

            def on_finished(success, message):
                # The dialog may have been closed or loaded again in the meantime
                if backup_row.get_parent() is not None:
                    info_label.set_text(f"{message}." if success else f"Restoring failed: {message}")

            btn_revert.connect("clicked", lambda _button: self._ask_to_revert(dialog, on_finished))

            self._pack_widget(backup_row, info_label, expand=True, fill=True)
            self._pack_widget(backup_row, btn_revert)
            self._pack_widget(dialog.primary_container, heading)
            self._pack_widget(dialog.primary_container, backup_row)
        except Exception as e:
            self.log_debug("Failed to inject backup UI into PluginSettings: %s", e)

    # -------------------------------------------------------------------------
    # UI Transparency (GTK Monitor Tab & TreeView)
    # -------------------------------------------------------------------------

    def _init_ui(self):
        if self.ui_page is not None:
            return
        try:
            from gi.repository import GLib
            GLib.idle_add(self._setup_ui)
        except Exception as e:
            self.log_debug("UI initialization skipped: %s", e)

    def _setup_ui(self):
        if self._is_unloaded:
            return False

        try:
            from gi.repository import GLib, Gio
            import pynicotine.gtkgui.application as app_module

            window = self.window
            if not window or not getattr(window, "notebook", None):
                window = None
                app = getattr(app_module, "_instance", None)
                if not app and hasattr(app_module, "Application"):
                    app = getattr(app_module.Application, "_instance", None)
                if not app:
                    try:
                        app = Gio.Application.get_default()
                    except Exception:
                        pass

                if app:
                    w = getattr(app, "window", None)
                    if w and getattr(w, "notebook", None):
                        window = w
                    elif hasattr(app, "get_windows"):
                        for win in app.get_windows():
                            if getattr(win, "notebook", None):
                                window = win
                                break

                if not window:
                    import gc
                    for mw in gc.get_objects():
                        if type(mw).__name__ == "MainWindow" and getattr(mw, "notebook", None):
                            window = mw
                            break

            if not window or not getattr(window, "notebook", None):
                GLib.timeout_add(500, self._setup_ui)
                return False

            if self.ui_page is not None:
                return False

            self.window = window
            self._create_ui_widgets(window)
            self.refresh_ui()
        except Exception as e:
            self.ui_page = None
            self.treeview = None
            self.window = None
            self.log("Failed to initialize DELEECH UI tab: %s", e)
        return False

    @staticmethod
    def _pack_widget(container, widget, expand=False, fill=False, padding=0):
        if hasattr(container, "append"):
            if expand:
                widget.set_hexpand(True)
                widget.set_vexpand(True)
            container.append(widget)
        else:
            container.pack_start(widget, expand, fill, padding)

    def _create_ui_widgets(self, window):
        from gi.repository import Gtk
        from pynicotine.gtkgui.widgets.treeview import TreeView

        self.ui_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.ui_page.id = "deleech"
        self.ui_page.content = self.ui_page
        self.ui_page.set_visible(True)

        page_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        page_container.set_hexpand(True)
        page_container.set_vexpand(True)
        page_container.set_margin_top(6)
        page_container.set_margin_bottom(6)
        page_container.set_margin_start(6)
        page_container.set_margin_end(6)
        page_container.set_visible(True)
        self._pack_widget(self.ui_page, page_container, expand=True, fill=True)

        # Toolbar hierarchy required by MainWindow.show_header_bar / show_toolbar
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        toolbar.set_visible(False)

        toolbar_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        toolbar_content.set_hexpand(True)
        toolbar_content.set_margin_top(6)
        toolbar_content.set_margin_bottom(6)
        toolbar_content.set_margin_start(6)
        toolbar_content.set_margin_end(6)
        toolbar_content.set_visible(True)
        self._pack_widget(toolbar, toolbar_content, expand=True, fill=True)

        toolbar_start_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        toolbar_start_content.set_halign(Gtk.Align.START)
        toolbar_start_content.set_hexpand(True)
        toolbar_start_content.set_valign(Gtk.Align.CENTER)
        toolbar_start_content.set_visible(True)
        self._pack_widget(toolbar_content, toolbar_start_content, expand=True, fill=True)

        # Same look as the counters of the Downloads and Uploads tabs
        self._counters = {
            "active": self._add_counter(toolbar_start_content, "Active", "active"),
            "warned": self._add_counter(toolbar_start_content, "Warned", "warned"),
            "banned": self._add_counter(toolbar_start_content, "Banned", "banned", margin_end=18)
        }

        toolbar_end_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        toolbar_end_content.set_valign(Gtk.Align.CENTER)
        toolbar_end_content.set_visible(True)
        self._pack_widget(toolbar_content, toolbar_end_content)

        self._add_icon_button(toolbar_end_content, "folder-symbolic", "Browse Shares", self._on_browse_clicked)
        self.unban_button = self._add_icon_button(
            toolbar_end_content, "changes-allow-symbolic", "Unban Selected Users", self._on_unban_clicked)
        self.unban_button.set_sensitive(False)
        self._add_icon_button(
            toolbar_end_content, "edit-clear-symbolic", "Reset Strikes of Selected Users", self._on_reset_clicked)

        from pynicotine.gtkgui.widgets.popupmenu import PopupMenu, UserPopupMenu

        tools_button = Gtk.MenuButton(tooltip_text="Tools", visible=True)
        tools_icon = Gtk.Image(icon_name="view-more-symbolic", visible=True)

        if hasattr(tools_button, "set_child"):
            tools_button.set_child(tools_icon)
        else:
            tools_button.add(tools_icon)

        self.popup_menu_tools = PopupMenu(window.application)
        self.popup_menu_tools.add_items(
            ("#" + "Refresh", self._on_refresh_clicked),
            ("#" + "Suggest Name Patterns\u2026", self._on_name_patterns_clicked),
            ("", None),
            ("#" + "Restore Latest Backup\u2026", self._on_revert_backup_clicked)
        )
        self.popup_menu_tools.set_menu_button(tools_button)
        self.popup_menu_tools.update_model()
        self._pack_widget(toolbar_end_content, tools_button)

        self._add_icon_button(
            toolbar_end_content, "emblem-system-symbolic", "Configure DELEECH", self._on_configure_clicked)

        # Toolbar is the first child of page_container
        self._pack_widget(page_container, toolbar)

        # View and filter
        filter_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, visible=True)
        self._pack_widget(page_container, filter_box)

        from pynicotine.gtkgui.widgets.combobox import ComboBox

        # Users who share enough aren't listed, even if they are downloading
        self._pack_widget(filter_box, Gtk.Label(label="Leechers:", margin_start=6, visible=True))

        self.view_combobox = ComboBox(
            container=filter_box, items=self.MONITOR_VIEWS, item_selected_callback=self._on_view_selected)
        self.view_combobox.set_selected_id(self._view)

        self.filter_entry = Gtk.Entry(visible=True)
        self.filter_entry.set_placeholder_text("Filter users, status and reason\u2026")
        self.filter_entry.set_width_chars(35)
        saved_filter = self.settings.get("filter_text", "")
        if saved_filter:
            self._filter_text = saved_filter
            self.filter_entry.set_text(saved_filter)
        self.filter_entry.connect("changed", self._on_filter_changed)
        self._pack_widget(filter_box, self.filter_entry)

        # ScrolledWindow & TreeView
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)

        try:
            from gi.repository import GObject
            has_gobject = True
        except ImportError:
            has_gobject = False

        columns = {
            "user": {
                "column_type": "text",
                "title": "User",
                "width": 150,
                "iterator_key": True,
            },
            "status": {
                "column_type": "text",
                "title": "Status",
                "width": 210,
            },
            "reason": {
                "column_type": "text",
                "title": "Reason",
                "width": 160,
            },
            "strikes": {
                "column_type": "number",
                "title": "Strikes",
                "width": 75,
                "sort_column": "strikes_data" if has_gobject else "strikes",
            },
            "strikes_total": {
                "column_type": "number",
                "title": "Total Strikes",
                "width": 95,
                "sort_column": "strikes_total_data" if has_gobject else "strikes_total",
            },
            "uploaded": {
                "column_type": "text",
                "title": "Downloaded / Quota",
                "width": 140,
                "sort_column": "uploaded_data" if has_gobject else "uploaded",
            },
            "unbans": {
                "column_type": "number",
                "title": "Unbans",
                "width": 75,
                "sort_column": "unbans_data" if has_gobject else "unbans",
            },
            "last_activity": {
                "column_type": "text",
                "title": "Last Activity",
                "width": 160,
                "sort_column": "last_activity_data" if has_gobject else "last_activity",
                "default_sort_type": "descending",
            },
            "rudeness": {
                "column_type": "text",
                "title": "Rud-o-meter",
                "width": 150,
                "sort_column": "rudeness_data" if has_gobject else "rudeness",
            },
        }

        if has_gobject:
            columns["strikes_data"] = {"data_type": GObject.TYPE_UINT}
            columns["strikes_total_data"] = {"data_type": GObject.TYPE_UINT}
            columns["uploaded_data"] = {"data_type": GObject.TYPE_UINT64}
            columns["unbans_data"] = {"data_type": GObject.TYPE_UINT}
            columns["rudeness_data"] = {"data_type": GObject.TYPE_UINT}
            columns["last_activity_data"] = {"data_type": GObject.TYPE_UINT64}

        # Seed and ensure config.sections["columns"]["deleech"] exists for persistence
        try:
            from pynicotine.config import config
            if hasattr(config, "sections") and "columns" in config.sections:
                if self.settings["monitor_layout"] < self.MONITOR_LAYOUT:
                    # Start with the new default columns once, the user can show the others again
                    config.sections["columns"]["deleech"] = {
                        column_id: {"visible": column_id not in self.HIDDEN_COLUMNS, "width": column["width"]}
                        for column_id, column in columns.items() if "title" in column
                    }
                    self.settings["monitor_layout"] = self.MONITOR_LAYOUT
                    self.settings["sort_column"] = "last_activity"
                    self.settings["sort_order"] = "descending"

                col_conf = config.sections["columns"].setdefault("deleech", {})
                has_sort = any("sort" in props for props in col_conf.values() if isinstance(props, dict))
                if not has_sort:
                    saved_col = self.settings.get("sort_column", "strikes")
                    saved_order = self.settings.get("sort_order", "descending")
                    if saved_col:
                        col_conf.setdefault(saved_col, {})["sort"] = saved_order
        except Exception:
            pass

        self.treeview = TreeView(
            window=window,
            parent=scrolled,
            columns=columns,
            name="deleech",
            multi_select=True,
            persistent_sort=True,
            activate_row_callback=self._on_row_activated,
            select_row_callback=self._update_unban_button,
        )

        if hasattr(self.treeview, "model") and self.treeview.model:
            try:
                self.treeview.model.connect("sort-column-changed", self._on_sort_column_changed)
            except Exception:
                pass

        # Right-click context menu with Nicotine+ "User Actions" submenu
        self.popup_menu_users = UserPopupMenu(window.application, tab_name="deleech")
        self.popup_menu = PopupMenu(
            window.application, parent=self.treeview.widget, callback=self._on_popup_menu
        )
        self.popup_menu.add_items(
            ("#" + "Browse Shares", self._on_browse_clicked),
            ("#" + "Unban", self._on_unban_clicked),
            ("#" + "Reset Strikes", self._on_reset_clicked),
            ("", None),
            (">" + "User Actions", self.popup_menu_users)
        )

        self._pack_widget(page_container, scrolled, expand=True, fill=True)

        class DeleechTabHandler:
            def __init__(self, page, toolbar, start_content, end_content, default_widget, treeview):
                self.page = page
                self.content = page
                self.toolbar = toolbar
                self.toolbar_start_content = start_content
                self.toolbar_end_content = end_content
                self.toolbar_default_widget = default_widget
                self.treeview = treeview

            def on_focus(self, *args):
                if self.treeview and hasattr(self.treeview, "widget"):
                    try:
                        self.treeview.widget.grab_focus()
                        return True
                    except Exception:
                        pass
                return False

            def destroy(self):
                pass

        self._tab_handler = DeleechTabHandler(
            page=self.ui_page,
            toolbar=toolbar,
            start_content=toolbar_start_content,
            end_content=toolbar_end_content,
            default_widget=self.filter_entry,
            treeview=self.treeview
        )

        if hasattr(window, "tabs") and isinstance(window.tabs, dict):
            window.tabs["deleech"] = self._tab_handler

        # Attach tab to main notebook
        window.notebook.append_page(self.ui_page, "DELEECH", focus_callback=self._tab_handler.on_focus)
        tab_label = window.notebook.get_tab_label(self.ui_page)
        if tab_label:
            tab_label.set_start_icon_name("security-medium-symbolic")
            if hasattr(tab_label, "container"):
                tab_label.container.set_visible(True)
        window.notebook.set_tab_reorderable(self.ui_page, True)
        if hasattr(window, "set_tab_expand"):
            window.set_tab_expand(self.ui_page)
        elif hasattr(window.notebook, "set_tab_expand"):
            window.notebook.set_tab_expand(self.ui_page, True)
        self.ui_page.set_visible(True)

        # Ensure modes_visible does not hide it
        try:
            from pynicotine.config import config
            if hasattr(config, "sections") and "ui" in config.sections:
                modes_visible = config.sections["ui"].get("modes_visible")
                if isinstance(modes_visible, dict):
                    modes_visible["deleech"] = True
        except Exception:
            pass

        self._set_log_tab_stops(window)
        self.log("DELEECH UI tab attached to main window.")

    def _set_log_tab_stops(self, window):
        """Aligns the text after the user names in the log pane. Nicotine+ itself doesn't log tabs."""

        try:
            from gi.repository import Pango

            widget = window.log_view.widget

            timestamp = time.strftime(config.sections["logging"]["log_timestamp"])
            layout = widget.create_pango_layout(f"{timestamp} DELEECH: " + "n" * self.LOG_NAME_WIDTH)
            position = layout.get_pixel_size()[0]
            step = position // 8

            # Longer names continue at one of the next stops
            tabs = Pango.TabArray.new(4, True)
            for index in range(4):
                tabs.set_tab(index, Pango.TabAlign.LEFT, position + index * step)

            widget.set_tabs(tabs)

        except Exception as error:
            self.log_debug("Failed to set tab stops in the log: %s", error)

    def _add_counter(self, container, title, view, margin_end=6):
        """Adds a title with a number next to it. Clicking on the number shows the users it stands for."""

        from gi.repository import Gtk
        from pynicotine.gtkgui.widgets.theme import add_css_class

        box = Gtk.Box(spacing=6, margin_start=6, margin_end=margin_end, visible=True)
        heading = Gtk.Label(label=title, visible=True)
        add_css_class(heading, "heading")

        label = Gtk.Label(label="0", visible=True)
        add_css_class(label, "bold")
        add_css_class(label, "dim-label")

        button = Gtk.Button(visible=True)
        add_css_class(button, "circular")
        add_css_class(button, "count")

        if hasattr(button, "set_child"):
            button.set_child(label)
        else:
            button.add(label)

        button.connect("clicked", self._on_counter_clicked, view)

        self._pack_widget(box, heading)
        self._pack_widget(box, button)
        self._pack_widget(container, box)
        return label

    def _add_icon_button(self, container, icon_name, tooltip, callback):

        from gi.repository import Gtk
        from pynicotine.gtkgui.widgets.theme import add_css_class

        button = Gtk.Button(tooltip_text=tooltip, visible=True)
        icon = Gtk.Image(icon_name=icon_name, visible=True)
        add_css_class(button, "image-button")

        if hasattr(button, "set_child"):
            button.set_child(icon)
        else:
            button.add(icon)

        button.connect("clicked", callback)
        self._pack_widget(container, button)
        return button

    def _teardown_ui(self):
        try:
            if self.ui_page is not None:
                window = self.window
                if not window:
                    from pynicotine.gtkgui.application import Application
                    if Application and hasattr(Application, "_instance") and Application._instance:
                        window = getattr(Application._instance, "window", None)
                if not window:
                    try:
                        from gi.repository import Gio
                        app = Gio.Application.get_default()
                        if app and hasattr(app, "get_windows"):
                            for win in app.get_windows():
                                if getattr(win, "notebook", None):
                                    window = win
                                    break
                    except Exception:
                        pass
                if not window:
                    import gc
                    for mw in gc.get_objects():
                        if type(mw).__name__ == "MainWindow" and getattr(mw, "notebook", None):
                            window = mw
                            break

                if window:
                    if getattr(window, "current_page_id", None) == "deleech":
                        if hasattr(window, "notebook"):
                            for i in range(window.notebook.get_n_pages()):
                                p = window.notebook.get_nth_page(i)
                                if getattr(p, "id", None) != "deleech":
                                    window.notebook.set_current_page(p)
                                    break

                    if self._tab_handler:
                        start = getattr(self._tab_handler, "toolbar_start_content", None)
                        end = getattr(self._tab_handler, "toolbar_end_content", None)
                        if start and hasattr(window, "header_title"):
                            try:
                                if start.get_parent() == window.header_title:
                                    window.header_title.remove(start)
                            except Exception:
                                pass
                        if end and hasattr(window, "header_end_container"):
                            try:
                                if end.get_parent() == window.header_end_container:
                                    window.header_end_container.remove(end)
                            except Exception:
                                pass

                    if getattr(window, "notebook", None):
                        try:
                            window.notebook.remove_page(self.ui_page, None)
                        except TypeError:
                            window.notebook.remove_page(self.ui_page)

                    if hasattr(window, "tabs") and isinstance(window.tabs, dict):
                        window.tabs.pop("deleech", None)

                if self.treeview and hasattr(self.treeview, "save_columns"):
                    try:
                        self.treeview.save_columns()
                    except Exception:
                        pass

                for menu in (self.popup_menu, self.popup_menu_users, self.popup_menu_tools):
                    if menu is not None:
                        try:
                            menu.destroy()
                        except Exception:
                            pass

                self.ui_page = None
                self._tab_handler = None
                self.treeview = None
                self.popup_menu = None
                self.popup_menu_users = None
                self.popup_menu_tools = None
                self.view_combobox = None
                self._counters = {}
                self.unban_button = None
                self.filter_entry = None
                self.window = None
                self.log_debug("DELEECH UI tab removed.")
        except Exception as e:
            self.log_debug("Failed to teardown DELEECH UI: %s", e)

    def _on_sort_column_changed(self, sortable):
        try:
            from gi.repository import Gtk
            sort_col_id, sort_type = sortable.get_sort_column_id()
            if self.treeview and hasattr(self.treeview, "_column_ids"):
                for name, idx in self.treeview._column_ids.items():
                    if idx == sort_col_id:
                        visible_name = name[:-5] if name.endswith("_data") else name
                        order_str = "descending" if sort_type == Gtk.SortType.DESCENDING else "ascending"
                        self.settings["sort_column"] = visible_name
                        self.settings["sort_order"] = order_str
                        break
        except Exception as e:
            self.log_debug("Failed to record sort column change: %s", e)


    def _start_periodic_refresh(self):
        self._stop_periodic_refresh()
        interval = self.settings.get("ui_refresh_interval", 30)
        if interval > 0:
            try:
                from gi.repository import GLib
                self._refresh_timeout_id = GLib.timeout_add_seconds(interval, self._on_periodic_refresh)
            except Exception:
                pass

    def _stop_periodic_refresh(self):
        if getattr(self, "_refresh_timeout_id", None):
            try:
                from gi.repository import GLib
                GLib.source_remove(self._refresh_timeout_id)
            except Exception:
                pass
            self._refresh_timeout_id = None

    def _on_periodic_refresh(self):
        self.trigger_ui_refresh()
        interval = self.settings.get("ui_refresh_interval", 30)
        if interval > 0:
            try:
                from gi.repository import GLib
                self._refresh_timeout_id = GLib.timeout_add_seconds(interval, self._on_periodic_refresh)
            except Exception:
                pass
        else:
            self._refresh_timeout_id = None
        return False  # Do not automatically repeat; we reschedule manually to catch setting changes

    def trigger_ui_refresh(self):
        try:
            from gi.repository import GLib
            GLib.idle_add(self.refresh_ui)
        except Exception:
            pass

    @staticmethod
    def _describe_strikes(strikes):
        if not strikes:
            return ""
        return f" ({strikes} {'strike' if strikes == 1 else 'strikes'})"

    def _describe_state(self, state, strikes=0):
        """Wording for the internal states, used in both the monitor and the log."""

        if state.startswith("processed_leecher"):
            return "Leecher, warned" + self._describe_strikes(strikes)

        return self.STATE_DESCRIPTIONS.get(state, state)

    @staticmethod
    def _parse_time(value, is_utc=True):
        """Returns a stored date in local time, or None."""

        try:
            date = datetime.fromisoformat(str(value))
        except ValueError:
            return None

        return date.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None) if is_utc else date

    @staticmethod
    def _format_time(date):

        days = (datetime.now().date() - date.date()).days

        if days in (0, 1):
            return f"{('Today', 'Yesterday')[days]} {date:%H:%M}"

        return f"{date:%Y-%m-%d %H:%M}"

    def _describe_ban(self, ban_end):

        if ban_end is None:
            return "Banned permanently"

        if ban_end < datetime.now() and self.settings["auto_unban_leechers"]:
            # Lifted in user_status_notification
            return "Ban expired, lifted when seen"

        return f"Banned until {ban_end:%Y-%m-%d %H:%M}"

    def _get_downloading_users(self):
        """Returns the users who are downloading or waiting in the upload queue right now."""

        from pynicotine.slskmessages import UserStatus

        statuses = self.core.users.statuses
        return {user for user in self.core.uploads.get_downloading_users() if statuses.get(user) != UserStatus.OFFLINE}

    def _get_monitor_records(self):
        """Returns everything the monitor shows, by user."""

        is_banned = self.core.network_filter.is_user_banned
        quota_mb = self.settings.get("leecher_quota_mb", 200)
        downloading_users = self._get_downloading_users()
        records = {}

        self.csr.execute("SELECT user, kind, reason, created_at FROM reasons")
        reasons = {(user, kind): (reason, created_at) for user, kind, reason, created_at in self.csr.fetchall()}

        # Highest score of each user, the latest one if there are several
        self.csr.execute("SELECT user, score, reaction FROM rudeness ORDER BY score, id")
        rudeness = {user: (score, reaction) for user, score, reaction in self.csr.fetchall()}

        def add(user, status, is_user_banned=False, has_valid_strikes=False, reason="", strikes=0, strikes_total=0, megabytes=0.0, unbans=0, date=None):
            score, reaction = rudeness.get(user, (0, ""))
            date = max(filter(None, (date, self._seen_users.get(user))), default=None)

            share_request = self._share_requests.get(user)
            is_checking = share_request is not None and not share_request.outcome

            if is_user_banned:
                group = "banned"
            elif self.probed_users.get(user, "okay") != "okay" and (user in downloading_users or is_checking):
                group = "active"
            elif has_valid_strikes:
                group = "warned"
            else:
                # Only in the list of all users
                group = ""

            records[user] = {
                "user": user, "status": status, "group": group, "reason": reason or "-",
                "strikes": strikes or 0, "strikes_total": strikes_total or 0, "megabytes": float(megabytes or 0),
                "uploaded": f"{megabytes or 0:1.1f} / {quota_mb} MB", "unbans": unbans or 0,
                "last_activity": self._format_time(date) if date else "-",
                "timestamp": max(int(date.timestamp()), 0) if date else 0,
                "rudeness": f"{score}/10 ({reaction})" if reaction else "-", "score": score
            }

        self.csr.execute("SELECT leecher, strikes, COALESCE(laststrikedate, strikedate), strikes_total, unban_count, "
                         "ban_end_date, mb_uploaded, last_state FROM strikes")

        for user, strikes, date, strikes_total, unbans, ban_end_date, megabytes, last_state in self.csr.fetchall():
            state = self.probed_users.get(user)
            # Strikes from before reasons were stored were always given for sharing too little
            reason = reasons.get((user, "leecher"), ("Shares too little" if strikes else "",))[0]
            date = self._parse_time(date)
            is_user_banned = is_banned(user)
            # Expired strikes are cleared in upload_queued_notification
            is_expired = not state and (date is None or date < datetime.now() - timedelta(days=90))

            if is_user_banned:
                ban_end = self._parse_time(ban_end_date, is_utc=False)
                status = self._describe_ban(ban_end)

                if (user, "ban") in reasons:
                    reason = reasons[user, "ban"][0]
                elif ban_end is not None:
                    reason = "Quota exceeded" if last_state == "leecher_exceeded_quota" else "Warnings"
                else:
                    reason = "Name pattern" if self._is_name_banned(user) else "By hand"

            elif state == "okay":
                status, reason = self._describe_state(state), ""
            elif state:
                status = self._describe_state(state, strikes)
            else:
                status = ("No strikes" if not strikes else "Strikes expired" if is_expired
                          else self._describe_state("processed_leecher", strikes))

            add(user, status, is_user_banned, bool(strikes and not is_expired), reason,
                strikes, strikes_total, megabytes, unbans, date)

        # Users being checked in this session
        for user, state in self.probed_users.items():
            if user not in records and state != "okay" and not is_banned(user):
                add(user, self._describe_state(state), reason=reasons.get((user, "leecher"), ("",))[0])

        # Users banned because of their name never get a strike. Leave out other bans, they aren't related to DELEECH.
        for user in config.sections["server"]["banlist"]:
            if user in records or not is_banned(user):
                continue

            if (user, "ban") in reasons:
                reason, date = reasons[user, "ban"]
                add(user, self._describe_ban(None), True, reason=reason, date=self._parse_time(date))
            elif self._is_name_banned(user):
                add(user, self._describe_ban(None), True, reason="Name pattern")

        return records

    def _set_reason(self, user, kind, reason):
        """Remembers why a user is a leecher or banned, for the monitor. The kind is "leecher" or "ban"."""

        self.csr.execute("INSERT OR REPLACE INTO reasons(user, kind, reason, created_at) "
                         "VALUES (?, ?, ?, STRFTIME('%Y-%m-%d %H:%M:%f', 'now'))", [user, kind, reason])
        self.conn.commit()

    def _clear_reason(self, user, kind):
        self.csr.execute("DELETE FROM reasons WHERE user=? AND kind=?", [user, kind])
        self.conn.commit()

    def refresh_ui(self):
        if not self.treeview or not self.ui_page:
            return

        try:
            records = self._get_monitor_records()
            tooltips = {
                "active": "Leechers and users being checked who are downloading or queued right now",
                "warned": "Users with strikes who aren't downloading at the moment",
                "banned": "Users banned by DELEECH, and leechers banned by hand"
            }

            for view, counter in self._counters.items():
                counter.set_text(f"{sum(data['group'] == view for data in records.values()):,}")
                counter.get_parent().set_tooltip_text(tooltips[view])

            # 1. Capture currently selected user(s)
            selected_users = []
            for iterator in self.treeview.get_selected_rows():
                u = self.treeview.get_row_value(iterator, "user")
                if u:
                    selected_users.append(u)

            filter_query = (self._filter_text or "").lower()
            visible_users = set()
            column_ids = [
                "user", "status", "reason", "strikes", "strikes_total",
                "uploaded", "unbans", "last_activity", "rudeness"
            ]
            has_hidden = hasattr(self.treeview, "_column_ids") and "strikes_data" in self.treeview._column_ids
            if has_hidden:
                column_ids.extend(["strikes_data", "strikes_total_data", "uploaded_data", "unbans_data", "rudeness_data", "last_activity_data"])

            for user, data in records.items():
                if self._view not in ("all", data["group"]):
                    continue

                if filter_query and not any(filter_query in data[key].lower() for key in ("user", "status", "reason")):
                    continue

                visible_users.add(user)
                row_values = [str(data[key]) for key in column_ids if not key.endswith("_data")]
                if has_hidden:
                    row_values.extend([
                        data["strikes"], data["strikes_total"], int(data["megabytes"] * 1024),
                        data["unbans"], data["score"], data["timestamp"]
                    ])

                if user in self.treeview.iterators:
                    iterator = self.treeview.iterators[user]
                    self.treeview.set_row_values(iterator, column_ids, row_values)
                else:
                    self.treeview.add_row(row_values, select_row=False)

            # 2. Remove rows that are no longer visible (e.g. filtered out or pruned)
            for user in list(self.treeview.iterators.keys()):
                if user not in visible_users:
                    iterator = self.treeview.iterators[user]
                    self.treeview.remove_row(iterator)

            # 3. Restore selection without scrolling or jumping viewport
            if selected_users:
                for u in selected_users:
                    if u in self.treeview.iterators:
                        self.treeview.select_row(self.treeview.iterators[u], should_scroll=False)
                        break

            # Users can be banned or unbanned while they are selected
            self._update_unban_button()

        except Exception as e:
            self.log_debug("Error updating DELEECH UI: %s", e)

    def _on_filter_changed(self, entry):
        self._filter_text = entry.get_text().strip()
        self.settings["filter_text"] = self._filter_text
        self.refresh_ui()

    def _on_counter_clicked(self, _button, view):
        self.view_combobox.set_selected_id(view)

        if self._view != view:
            # The callback is only called when the user selects an item
            self._on_view_selected(self.view_combobox, view)

    def _on_view_selected(self, _combobox, view):
        self._view = view
        self.refresh_ui()

    def _on_configure_clicked(self, *_args):
        self.window.application.on_preferences(page_id="plugins")

    def _on_name_patterns_clicked(self, *_args):

        from pynicotine.gtkgui.widgets.dialogs import MessageDialog

        suggestions = self._suggest_name_patterns()

        if suggestions:
            message = "Possible bot names. To ban them, add the pattern in the plugin settings:"
        else:
            message = "No username patterns to suggest, apart from those in the plugin settings."

        MessageDialog(
            parent=self.window, title="Name Patterns", message=message, selectable=True,
            long_message="\n\n".join(map(self._describe_name_pattern, suggestions)) or None
        ).present()

    def _on_refresh_clicked(self, *_args):
        self.refresh_ui()

    def _get_selected_banned_users(self):

        if not self.treeview:
            return []

        users = [self.treeview.get_row_value(iterator, "user") for iterator in self.treeview.get_selected_rows()]
        return [user for user in users if self.core.network_filter.is_user_banned(user)]

    def _update_unban_button(self, *_args):
        if self.unban_button is not None:
            self.unban_button.set_sensitive(bool(self._get_selected_banned_users()))

    def _on_popup_menu(self, menu, _widget):
        self.popup_menu_users.clear()

        if not self.treeview:
            return

        menu.actions["Unban"].set_enabled(bool(self._get_selected_banned_users()))

        selected_users = []
        for iterator in self.treeview.get_selected_rows():
            user = self.treeview.get_row_value(iterator, "user")
            if user and user not in selected_users:
                selected_users.append(user)

        if not selected_users:
            return

        from pynicotine.gtkgui.widgets.popupmenu import UserPopupMenu

        # Multiple users, create submenus for some of them
        if len(selected_users) > 1:
            for user in selected_users[:20]:
                popup = UserPopupMenu(self.window.application, username=user, tab_name="deleech")
                popup.update_model()
                popup.toggle_user_items()
                self.popup_menu_users.add_items((">" + user, popup))
                self.popup_menu_users.update_model()
            return

        # Single user, add items directly to "User Actions" submenu
        self.popup_menu_users.setup_user_menu(selected_users[0])
        self.popup_menu_users.update_model()
        self.popup_menu_users.toggle_user_items()

    def _confirm_for_users(self, title, question, users, callback):
        """Calls the function with the users, after asking if there is more than one."""

        if len(users) < 2:
            if users:
                callback(users)
            return

        from pynicotine.gtkgui.widgets.dialogs import MessageDialog

        def on_response(_dialog, response_id, _data):
            if response_id == "ok":
                callback(users)

        MessageDialog(
            parent=self.window, title=title, message=question % f"{len(users):,}",
            buttons=[("cancel", "Cancel"), ("ok", title)], destructive_response_id="ok", callback=on_response
        ).present()

    def _on_unban_clicked(self, *_args):
        # Other selected users keep their strikes
        self._confirm_for_users("Unban", "Unban %s users?", self._get_selected_banned_users(), self._unban_users)

    def _unban_users(self, users):

        for user in users:
            self.unstrike_leecher(user, lift_manual_ban=True)

        self.refresh_ui()

    def _on_reset_clicked(self, *_args):
        if not self.treeview:
            return

        users = [self.treeview.get_row_value(iterator, "user") for iterator in self.treeview.get_selected_rows()]
        self._confirm_for_users("Reset Strikes", "Reset the strikes of %s users?", users, self._reset_strikes)

    def _reset_strikes(self, users):

        for user in users:
            self.csr.execute(
                "UPDATE strikes SET strikes=0, strikedate=NULL, mb_uploaded=0, last_state=NULL WHERE leecher=?",
                [user]
            )
            self.csr.execute("DELETE FROM rudeness WHERE user=?", [user])
            self.conn.commit()
            if user in self.probed_users:
                self.probed_users[user] = "okay"
            self.log("%s:\tstrikes reset via UI", user)

        self.refresh_ui()

    def _on_revert_backup_clicked(self, *_args):
        self._ask_to_revert(self.window, self._show_revert_result)

    def _show_revert_result(self, success, message):

        from pynicotine.gtkgui.widgets.dialogs import MessageDialog

        MessageDialog(
            parent=self.window, title="Database Restored" if success else "Restoring Failed", message=message
        ).present()

    def _ask_to_revert(self, parent, callback):
        """Restores the latest backup after confirmation. Calls the function with the success and a message."""

        latest = self._get_latest_backup()

        if not latest:
            callback(False, f"No backups found in {self.backup_dir}")
            return

        from pynicotine.gtkgui.widgets.dialogs import MessageDialog

        def on_response(_dialog, response_id, _data):
            if response_id == "revert":
                callback(*self.revert_to_latest_backup())

        MessageDialog(
            parent=parent,
            title="Restore Latest Backup",
            message=f"Restore {os.path.basename(latest)}?\n\nAll changes since then are lost. "
                    "The current database is archived first.",
            buttons=[("cancel", "Cancel"), ("revert", "Restore")],
            destructive_response_id="revert",
            callback=on_response
        ).present()

    def _on_browse_clicked(self, *_args):
        if not self.treeview:
            return
        selected = list(self.treeview.get_selected_rows())
        if not selected:
            return
        user = self.treeview.get_row_value(selected[0], "user")
        if user and hasattr(self.core, "userbrowse"):
            self.core.userbrowse.browse_user(user)

    def _on_row_activated(self, treeview, iterator, column_id):
        if not self.treeview:
            return
        user = self.treeview.get_row_value(iterator, "user")
        if user and hasattr(self.core, "userbrowse"):
            self.core.userbrowse.browse_user(user)
