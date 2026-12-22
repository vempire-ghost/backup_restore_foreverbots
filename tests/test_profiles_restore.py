import json
import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from app import backup, restore, ui
from app.backup_info import DATABASES, LOCAL_CONFIG, MANIFEST, write_manifest
from app.config import BETA, CORE, Config, Profile, load_config, save_config


class ProfilesTestCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.core = self.base / "core"
        self.beta = self.base / "beta"
        self.core_dest = self.base / "OneDrive" / "backup_forever"
        self.beta_dest = self.core_dest.with_name("backup_tortoisebots")
        self.config = Config(forevercore=Profile(str(self.core), str(self.core_dest), 3),
                             tortoisebots=Profile(str(self.beta), str(self.beta_dest), 1))
        self.log = Mock()

    def pack_script(self, root, name):
        script = root / "repack" / name
        script.parent.mkdir(parents=True, exist_ok=True)
        script.touch()
        return script

    def backup_folder(self, parent, name="pre-manual-20261222-120000", *, pack=None, databases=DATABASES):
        folder = parent / name
        folder.mkdir(parents=True)
        for db in databases:
            (folder / f"{db}.sql.gz").write_text(f"{parent.name}/{db}", encoding="utf-8")
        (folder / LOCAL_CONFIG).parent.mkdir(parents=True)
        (folder / LOCAL_CONFIG).write_text("config", encoding="utf-8")
        (folder / "version.json").write_text('{"version":"0.1.44"}', encoding="utf-8")
        (folder / "other.txt").touch()
        if pack:
            write_manifest(folder, pack)
        return folder

    def entry_for(self, folder):
        return next(e for e in restore.scan_backups(self.config, self.log) if e.source_path == folder)


class ConfigTests(ProfilesTestCase):
    def test_legacy_migration_preserves_core_and_window(self):
        path = self.base / "config.json"
        path.write_text(json.dumps(dict(forever_root=str(self.core), backup_dest=str(self.core_dest),
                                        keep_count=3, window_x=-120, window_y=45)), encoding="utf-8")
        legacy = self.backup_folder(self.core_dest)
        config = load_config(path)
        self.assertEqual(config.active_profile, CORE)
        self.assertEqual(config.forevercore, self.config.forevercore)
        self.assertEqual(config.tortoisebots.backup_dest, str(self.beta_dest))
        self.assertEqual((config.window_x, config.window_y), (-120, 45))
        save_config(config, path)
        self.assertEqual(load_config(path), config)
        self.assertTrue((legacy / "playerbot.sql.gz").is_file())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(data["profiles"]), {CORE, BETA})

    def test_active_beta_can_save_without_configuring_core(self):
        path = self.base / "config.json"
        config = replace(self.config, active_profile=BETA, forevercore=Profile())
        save_config(config, path)
        self.assertEqual(load_config(path), config)
        self.assertEqual(load_config(path).active, self.config.tortoisebots)

    def test_shared_or_nested_destinations_block_save_and_operations(self):
        path = self.base / "config.json"
        for dest in (self.core_dest, self.core_dest / "nested", self.core_dest.parent):
            with self.subTest(dest=dest):
                config = replace(self.config, tortoisebots=Profile(str(self.beta), str(dest)))
                for operation in (lambda: save_config(config, path),
                                  lambda: backup.run_backup(config, self.log),
                                  lambda: restore.scan_backups(config, self.log)):
                    with self.assertRaisesRegex(ValueError, "iguais ou sobrepostos"):
                        operation()
        self.assertFalse(path.exists())
        self.assertFalse(self.core_dest.exists())


class BackupTests(ProfilesTestCase):
    def test_beta_backup_copies_manifest_and_uses_only_beta_retention_and_destination(self):
        script = self.pack_script(self.beta, "Backup-Now.ps1")
        conf = self.beta / LOCAL_CONFIG
        conf.parent.mkdir(parents=True)
        conf.write_text("beta local", encoding="utf-8")
        core_old = self.backup_folder(self.core_dest, "pre-manual-20260101-120000")
        beta_old = self.backup_folder(self.beta_dest, "pre-manual-20260101-120000")
        local = self.beta / "backups"
        config = replace(self.config, active_profile=BETA)

        def pack(root, actual_script, log):
            self.assertEqual((root, actual_script), (self.beta, script))
            folder = self.backup_folder(local)
            (folder / LOCAL_CONFIG).unlink()

        def robocopy(args, cwd, log):
            self.assertEqual(args[:3], ["robocopy.exe", str(local), str(self.beta_dest)])
            shutil.copytree(args[1], args[2], dirs_exist_ok=True)
            return 1

        with patch.object(backup, "run_pack_script", side_effect=pack), patch.object(backup, "run_command", side_effect=robocopy):
            backup.run_backup(config, self.log)

        copied = self.beta_dest / "pre-manual-20261222-120000"
        manifest = json.loads((copied / MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(manifest, dict(format_version=1, source_pack=BETA, databases=list(DATABASES),
                                        contains_server_config=True, build={"version": "0.1.44"}))
        self.assertEqual((copied / LOCAL_CONFIG).read_text(encoding="utf-8"), "beta local")
        self.assertTrue(core_old.exists())
        self.assertFalse(beta_old.exists())

    def test_missing_new_folder_never_labels_an_older_backup(self):
        self.pack_script(self.core, "Backup-Now.ps1")
        old = self.backup_folder(self.core / "backups")
        with patch.object(backup, "run_pack_script"), patch.object(backup, "run_command") as robocopy:
            with self.assertRaisesRegex(RuntimeError, "uma única pasta"):
                backup.run_backup(self.config, self.log)
            robocopy.assert_not_called()
        self.assertFalse((old / MANIFEST).exists())


class RestoreTests(ProfilesTestCase):
    def test_scan_keeps_profiles_and_explicit_copies_with_same_name(self):
        core_local = self.backup_folder(self.core / "backups")
        core_remote = self.backup_folder(self.core_dest)
        beta_remote = self.backup_folder(self.beta_dest, pack=BETA)
        entries = {e.source_path: e for e in restore.scan_backups(self.config, self.log)}
        self.assertEqual(set(entries), {core_local, core_remote, beta_remote})
        self.assertEqual((entries[core_local].source_pack, entries[core_local].origin), (CORE, "Local"))
        self.assertEqual((entries[core_remote].source_pack, entries[core_remote].origin), (CORE, "OneDrive"))
        self.assertEqual(entries[beta_remote].source_pack, BETA)
        self.assertEqual(entries[beta_remote].databases, DATABASES)

    def test_invalid_or_contradictory_manifest_cannot_restore_full(self):
        self.pack_script(self.core, "restore-backup.ps1")
        wrong = self.backup_folder(self.core_dest, "pre-wrong", pack=BETA)
        invalid = self.backup_folder(self.core_dest, "pre-invalid")
        (invalid / MANIFEST).write_text("{", encoding="utf-8")
        for folder in (wrong, invalid):
            with self.subTest(folder=folder):
                entry = self.entry_for(folder)
                self.assertIsNone(entry.source_pack)
                self.assertTrue(entry.can_migrate)
                with patch.object(restore, "run_pack_script") as run:
                    with self.assertRaisesRegex(ValueError, "origem conhecida"):
                        restore.run_restore(self.config, entry, self.log)
                    run.assert_not_called()
        self.assertTrue(any("origem desconhecida" in call.args[0] for call in self.log.call_args_list))

    def test_cross_or_changed_manifest_cannot_restore_full(self):
        folder = self.backup_folder(self.core_dest, pack=CORE)
        entry = self.entry_for(folder)
        with patch.object(restore, "run_pack_script") as run:
            with self.assertRaisesRegex(ValueError, "mesma família"):
                restore.run_restore(replace(self.config, active_profile=BETA), entry, self.log)
            (folder / MANIFEST).write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Atualize a lista"):
                restore.run_restore(self.config, entry, self.log)
            run.assert_not_called()

    def test_restore_rejects_a_path_outside_the_profile(self):
        folder = self.backup_folder(self.core_dest)
        other = self.backup_folder(self.base / "unconfigured")
        entry = replace(self.entry_for(folder), source_path=other)
        with patch.object(restore, "run_pack_script") as run:
            with self.assertRaisesRegex(ValueError, "pasta de backup válida"):
                restore.run_restore(self.config, entry, self.log)
            run.assert_not_called()

    def test_same_pack_local_uses_stock_script_with_playerbot_and_config(self):
        script = self.pack_script(self.core, "restore-backup.ps1")
        folder = self.backup_folder(self.core / "backups")
        entry = self.entry_for(folder)

        def pack(root, actual_script, log, *args):
            self.assertEqual((root, actual_script, args), (self.core, script, ("-Backup", folder.name, "-Yes")))
            self.assertTrue((root / "backups" / args[1] / "playerbot.sql.gz").is_file())
            self.assertTrue((root / "backups" / args[1] / LOCAL_CONFIG).is_file())

        with patch.object(restore, "run_pack_script", side_effect=pack) as run:
            restore.run_restore(self.config, entry, self.log)
            run.assert_called_once()

    def test_remote_full_stages_selected_copy_even_if_a_local_copy_has_same_name(self):
        self.pack_script(self.core, "restore-backup.ps1")
        local_copy = self.backup_folder(self.core / "backups")
        remote_copy = self.backup_folder(self.core_dest, pack=CORE)
        entry = self.entry_for(remote_copy)

        def pack(root, script, log, flag, name, yes):
            stage = root / "backups" / name
            self.assertNotEqual(stage, local_copy)
            self.assertTrue((stage / MANIFEST).is_file())
            self.assertTrue((stage / LOCAL_CONFIG).is_file())
            self.assertEqual((stage / "playerbot.sql.gz").read_bytes(), (remote_copy / "playerbot.sql.gz").read_bytes())

        with patch.object(restore, "run_pack_script", side_effect=pack) as run:
            restore.run_restore(self.config, entry, self.log)
            run.assert_called_once()
        self.assertEqual(list((self.core / "backups").iterdir()), [local_copy])

    def test_remote_full_failed_copy_never_calls_restore_or_leaves_partial_backup(self):
        self.pack_script(self.core, "restore-backup.ps1")
        entry = self.entry_for(self.backup_folder(self.core_dest))

        def partial_copy(src, dst, **kwargs):
            (Path(dst) / "playerbot.sql.gz").touch()
            raise OSError("cópia interrompida")

        with patch.object(restore.shutil, "copytree", side_effect=partial_copy), patch.object(restore, "run_pack_script") as run:
            with self.assertRaisesRegex(OSError, "interrompida"):
                restore.run_restore(self.config, entry, self.log)
            run.assert_not_called()
        self.assertEqual(list((self.core / "backups").iterdir()), [])

    def test_remote_cross_stages_only_two_dumps_and_cleans_up_success_and_failure(self):
        script = self.pack_script(self.beta, "restore-backup.ps1")
        source = self.backup_folder(self.core_dest, pack=CORE)
        entry = self.entry_for(source)
        config = replace(self.config, active_profile=BETA)
        target_local = self.beta / "backups"
        for failing in (False, True):
            with self.subTest(failing=failing):
                def pack(root, actual_script, log, flag, name, yes):
                    self.assertEqual((root, actual_script, flag, yes), (self.beta, script, "-Backup", "-Yes"))
                    self.assertTrue(name.startswith("pre-migration-"))
                    stage = target_local / name
                    self.assertEqual({p.name for p in stage.iterdir()}, {"auth.sql.gz", "characters.sql.gz"})
                    for dump in stage.iterdir():
                        self.assertEqual(dump.read_bytes(), (source / dump.name).read_bytes())
                    self.assertNotIn(stage, [e.source_path for e in restore.scan_backups(config, log)])
                    if failing:
                        raise RuntimeError("falha do script")

                with (patch.object(restore, "run_pack_script", side_effect=pack) as run,
                      patch.object(backup, "run_backup") as run_backup,
                      patch.object(restore.shutil, "copytree") as copytree):
                    if failing:
                        with self.assertRaisesRegex(RuntimeError, "falha do script"):
                            restore.run_migration(config, entry, self.log)
                    else:
                        restore.run_migration(config, entry, self.log)
                    run.assert_called_once()
                    run_backup.assert_not_called()
                    copytree.assert_not_called()
                self.assertEqual(list(target_local.iterdir()), [])
                self.assertTrue((source / "playerbot.sql.gz").is_file())
                self.assertTrue((source / MANIFEST).is_file())

    def test_unknown_origin_still_requires_both_dumps(self):
        self.pack_script(self.core, "restore-backup.ps1")
        source = self.backup_folder(self.core_dest, pack=BETA, databases=("auth", "playerbot"))
        entry = self.entry_for(source)
        with patch.object(restore, "run_pack_script") as run:
            with self.assertRaisesRegex(ValueError, "exige auth.sql.gz e characters.sql.gz"):
                restore.run_migration(self.config, entry, self.log)
            run.assert_not_called()


class RestoreUiTests(ProfilesTestCase):
    def test_cross_confirmation_mentions_target_and_calls_only_migration(self):
        entry = self.entry_for(self.backup_folder(self.core_dest, pack=CORE))
        config = replace(self.config, active_profile=BETA)
        gui = Mock(config=config, busy=False, entries={"item": entry})
        gui.tree.selection.return_value = ("item",)
        gui._apply_settings.return_value = config
        ui.BackupApp._update_restore_button(gui)
        gui.restore_button.configure.assert_called_once_with(text="Migrar auth + characters", state="normal")
        with (patch.object(ui.messagebox, "askyesno", return_value=True) as confirm,
              patch.object(ui, "run_migration") as migrate, patch.object(ui, "run_restore") as full):
            ui.BackupApp._restore(gui)
            title, details = confirm.call_args.args
            self.assertEqual(title, "Migrar auth + characters")
            self.assertIn("Destino: TortoiseBots beta", details)
            self.assertIn("playerbot do destino ficará intacta", details)
            gui._start.call_args.args[2](self.log)
            migrate.assert_called_once_with(config, entry, self.log)
            full.assert_not_called()
