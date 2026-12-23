import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('npt_get_new', Path(__file__).resolve().parents[1] / 'npt-get.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class NewFeaturesTests(unittest.TestCase):
    def test_locale_precedence(self):
        with patch.dict(os.environ, {'LANG': 'pl_PL.UTF-8', 'LC_MESSAGES': 'en_US.UTF-8', 'LC_ALL': ''}, clear=True):
            self.assertFalse(m.polish())
        with patch.dict(os.environ, {'LANG': 'en_US.UTF-8', 'LC_ALL': 'pl_PL.UTF-8'}, clear=True):
            self.assertTrue(m.polish())
        with patch.dict(os.environ, {'LANG': 'pt_BR.UTF-8'}, clear=True):
            self.assertFalse(m.polish())

    def test_build_environment_includes_build_tools(self):
        command = m.source_build_command(Path('/tmp/build'), '/helper')
        for tool in ('meson', 'gnumake', 'autoconf', 'automake', 'libtool', 'm4'):
            self.assertIn('nixpkgs#' + tool, command)

    def test_local_project_uses_generic_builder(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'project'
            source.mkdir()
            (source / 'Makefile').write_text('all:\n\t@true\n')
            with patch.dict(os.environ, {'XDG_STATE_HOME': folder}), patch.object(m, 'run', return_value=0) as run, patch('builtins.input', return_value='n'):
                self.assertEqual(m.build_package(str(source)), 0)
                self.assertEqual(run.call_args.args[0][:2], ['nix', 'shell'])
                self.assertTrue((Path(run.call_args.args[0][-1]) / 'source/Makefile').exists())

    def test_search_requires_selection(self):
        data = json.dumps({'items': [{'full_name': 'owner/example', 'html_url': 'https://github.com/owner/example'}]}).encode()
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_STATE_HOME': folder}), patch.object(m.urllib.request, 'urlopen', return_value=io.BytesIO(data)), patch('builtins.input', side_effect=['1', 'n']), patch.object(m, 'run', return_value=0) as run:
            self.assertEqual(m.build_package('example', source_kind='github'), 0)
            self.assertEqual(run.call_args_list[0].args[0][:5], ['git', 'clone', '--depth', '1', '--'])
            self.assertEqual(run.call_args_list[1].args[0][:2], ['nix', 'shell'])

    def test_default_search_includes_aur(self):
        responses = [
            io.BytesIO(json.dumps({'results': [{'Name': 'demo-aur'}]}).encode()),
            io.BytesIO(json.dumps({'items': [{'full_name': 'owner/demo', 'html_url': 'https://github.com/owner/demo'}]}).encode()),
            io.BytesIO(json.dumps([]).encode()),
        ]
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_STATE_HOME': folder}), patch.object(m.urllib.request, 'urlopen', side_effect=responses), patch('builtins.input', side_effect=['1', 'n']), patch.object(m, 'run', return_value=0) as run:
            self.assertEqual(m.build_package('demo'), 0)
            self.assertEqual(run.call_args_list[0].args[0][-2], 'https://aur.archlinux.org/demo-aur.git')

    def test_gitlab_and_aur_search(self):
        samples = [
            ('gitlab', [{'path_with_namespace': 'team/project', 'web_url': 'https://gitlab.com/team/project'}], 'https://gitlab.com/team/project.git'),
            ('aur', {'results': [{'Name': 'demo'}]}, 'https://aur.archlinux.org/demo.git'),
        ]
        for kind, data, expected in samples:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                response = io.BytesIO(json.dumps(data).encode())
                with patch.dict(os.environ, {'XDG_STATE_HOME': folder}), patch.object(m.urllib.request, 'urlopen', return_value=response), patch('builtins.input', side_effect=['1', 'n']), patch.object(m, 'run', return_value=0) as run:
                    self.assertEqual(m.build_package('demo', source_kind=kind), 0)
                    self.assertEqual(run.call_args_list[0].args[0][-2], expected)

    def test_srcinfo_dependencies(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            (source / '.SRCINFO').write_text('pkgbase = example\n\tdepends = zlib>=1\n\tmakedepends = cmake\n')
            self.assertEqual(m.detected_dependencies(source), ['zlib', 'cmake'])

    def test_detects_literal_build_dependencies(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            (source / 'meson.build').write_text("dependency('zlib')\ndependency(variable)\n")
            (source / 'CMakeLists.txt').write_text('find_package(ZLIB REQUIRED)\n')
            self.assertEqual(m.detected_dependencies(source), ['zlib', 'ZLIB'])

    def test_aur_build_stops_on_unresolved_dependency(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'project'
            source.mkdir()
            (source / 'PKGBUILD').write_text('pkgname=example\n')
            (source / '.SRCINFO').write_text('depends = missing-aur-dep\n')
            failed = unittest.mock.Mock(returncode=1, stderr='not found', stdout='')
            with patch.dict(os.environ, {'XDG_STATE_HOME': folder}), patch.object(m.subprocess, 'run', return_value=failed), patch.object(m, 'build_aur_dependency', return_value=None), patch.object(m, 'run') as run:
                self.assertEqual(m.build_package(str(source)), 1)
                run.assert_not_called()

    def test_aur_dependency_cycles_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(m, 'run') as run:
            self.assertIsNone(m.build_aur_dependency('demo', Path(folder), '/helper', {'demo'}, {}))
            run.assert_not_called()

    def test_aur_dependencies_are_cached(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(m, 'run') as run:
            self.assertEqual(m.build_aur_dependency('demo', Path(folder), '/helper', set(), {'demo': ['/nix/store/abc-demo']}), ['/nix/store/abc-demo'])
            run.assert_not_called()

    def test_converter_builds_a_nix_derivation_without_installing(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / 'example.pkg.tar.zst'
            archive.write_bytes(b'archive')
            def fake_run(args):
                self.assertEqual(args[:3], ['nix', 'build', '--file'])
                recipe = Path(args[3]).read_text()
                self.assertIn('pkgs.autoPatchelfHook', recipe)
                self.assertIn('"zlib"', recipe)
                Path(args[-1]).symlink_to('/nix/store/example-output')
                return 0
            with patch.dict(os.environ, {'XDG_STATE_HOME': folder}), patch.object(m, 'run', side_effect=fake_run) as run, patch.object(m, 'arch_archive_dependencies', return_value=[]), patch.object(m, 'arch_install_plan', return_value=(set(), [])), patch('builtins.input', return_value='n'):
                self.assertEqual(m.convert_arch_archive(str(archive), ['zlib']), 0)
                self.assertEqual(run.call_count, 1)

    def test_source_install_generates_nix_expression(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            staged = root / 'stage/usr'
            staged.mkdir(parents=True)
            def fake_run(args):
                self.assertIn('pkgs.runCommand', Path(args[3]).read_text())
                self.assertIn('./stage/usr', Path(args[3]).read_text())
                Path(args[-1]).symlink_to('/nix/store/example-output')
                return 0
            with patch.object(m, 'run', side_effect=fake_run):
                self.assertEqual(m.package_staged_output(root, staged, 'demo'), '/nix/store/example-output')

    def test_archive_metadata_parser_reads_dependencies(self):
        metadata = 'pkgname = demo\ndepend = zlib>=1.2\ndepend = gcc-libs\n'
        result = unittest.mock.Mock(returncode=0, stdout=metadata, stderr='')
        with patch.object(m.subprocess, 'run', return_value=result):
            self.assertEqual(m.arch_archive_dependencies(Path('/tmp/demo.pkg.tar.zst')), ['zlib', 'gcc-libs'])

    def test_install_script_translates_supported_cache_actions(self):
        script = """post_install() {
  update-desktop-database -q /usr/share/applications
  glib-compile-schemas /usr/share/glib-2.0/schemas
  update-mime-database /usr/share/mime;
  echo 'Setup complete'
}
"""
        actions, messages = m.parse_arch_install_script(script)
        self.assertEqual(actions, {'desktop', 'schemas', 'mime'})
        self.assertEqual(messages, ['Setup complete'])
        inputs, commands = m.nix_install_actions(actions)
        self.assertIn('pkgs.desktop-file-utils', inputs)
        self.assertIn('$out/share/glib-2.0/schemas', commands)

    def test_icon_cache_and_upgrade_delegation(self):
        script = """pre_install() { :; }
post_install() {
  gtk-update-icon-cache -qtf /usr/share/icons/hicolor
}
post_upgrade() { post_install "$1"; }
"""
        actions, messages = m.parse_arch_install_script(script)
        self.assertEqual(actions, {'icons'})
        self.assertEqual(messages, [])
        inputs, commands = m.nix_install_actions(actions)
        self.assertIn('pkgs.gtk3', inputs)
        self.assertIn('$out/share/icons/hicolor', commands)

    def test_upgrade_delegation_requires_install_function(self):
        with self.assertRaises(ValueError):
            m.parse_arch_install_script('post_upgrade() { post_install "$1"; }')

    def test_unrecognised_hook_is_saved_for_review(self):
        script = 'post_install() {\n systemctl restart example.service\n}\n'
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_STATE_HOME': folder}), patch.object(m, 'read_arch_member', return_value=script), patch.object(m, 'arch_hook_files', return_value=[]):
            self.assertIsNone(m.arch_install_plan([Path('/tmp/example.pkg.tar.zst')]))
            reports = list((Path(folder) / 'npt-get/hook-reviews').glob('*/arch.install'))
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0].read_text(), script)

    def test_install_script_accepts_inline_noop(self):
        self.assertEqual(m.parse_arch_install_script('post_install() { :; }'), (set(), []))

    def test_pacman_transaction_hooks_are_saved_and_not_executed(self):
        hook = '[Trigger]\nOperation = Install\n[Action]\nExec = /usr/bin/true\n'
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_STATE_HOME': folder}), patch.object(m, 'arch_hook_files', return_value=['usr/share/libalpm/hooks/test.hook']), patch.object(m, 'read_arch_member', return_value=hook), patch.object(m, 'run') as run:
            self.assertIsNone(m.arch_install_plan([Path('/tmp/example.pkg.tar.zst')]))
            reports = list((Path(folder) / 'npt-get/hook-reviews').glob('*/transaction.hook'))
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0].read_text(), hook)
            run.assert_not_called()

    def test_archive_hook_read_errors_do_not_get_silently_ignored(self):
        result = unittest.mock.Mock(returncode=1, stdout='', stderr='bad archive')
        with patch.object(m.subprocess, 'run', return_value=result):
            self.assertIsNone(m.arch_install_plan([Path('/tmp/bad.pkg.tar.zst')]))

    def test_upgrade_hook_does_not_run_on_first_install(self):
        script = 'post_upgrade() {\n update-desktop-database -q /usr/share/applications\n}\n'
        with self.assertRaises(ValueError):
            m.parse_arch_install_script(script)

    def test_install_script_rejects_untranslated_commands(self):
        for command in ('systemctl enable example.service', 'echo ok; systemctl restart x', 'echo $(touch /tmp/test)'):
            with self.subTest(command=command), self.assertRaises(ValueError):
                m.parse_arch_install_script('post_install() {\n' + command + '\n}\n')

    def test_converter_does_not_run_unknown_install_script(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / 'example.pkg.tar.zst'
            archive.write_bytes(b'archive')
            with patch.dict(os.environ, {'XDG_STATE_HOME': folder}), patch.object(m, 'arch_archive_dependencies', return_value=[]), patch.object(m, 'arch_hook_files', return_value=[]), patch.object(m, 'read_arch_member', return_value='post_install() {\n systemctl restart example.service\n}'), patch.object(m, 'run') as run:
                self.assertEqual(m.convert_arch_archive(str(archive), []), 1)
                run.assert_not_called()

    def test_build_routes_arch_archive_to_converter(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / 'demo.pkg.tar.zst'
            archive.write_bytes(b'archive')
            with patch.object(m, 'convert_arch_archive', return_value=0) as convert:
                self.assertEqual(m.build_package(str(archive)), 0)
                convert.assert_called_once_with(str(archive), [])

    def test_converter_adds_declared_nix_dependencies(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / 'example.pkg.tar.zst'
            archive.write_bytes(b'archive')
            result = unittest.mock.Mock(returncode=0, stdout='/nix/store/example-zlib', stderr='')
            def fake_run(args):
                self.assertIn('"zlib"', Path(args[3]).read_text())
                Path(args[-1]).symlink_to('/nix/store/example-output')
                return 0
            with patch.dict(os.environ, {'XDG_STATE_HOME': folder}), patch.object(m, 'arch_archive_dependencies', return_value=['zlib']), patch.object(m, 'arch_install_plan', return_value=(set(), [])), patch.object(m.subprocess, 'run', return_value=result) as evaluate, patch.object(m, 'run', side_effect=fake_run), patch('builtins.input', return_value='n'):
                self.assertEqual(m.convert_arch_archive(str(archive), []), 0)
                evaluate.assert_called_once_with(['nix', 'eval', '--raw', 'nixpkgs#zlib.outPath'], text=True, capture_output=True, check=False)

    def test_converter_stops_on_missing_dependency(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / 'example.pkg.tar.zst'
            archive.write_bytes(b'archive')
            result = unittest.mock.Mock(returncode=1, stdout='', stderr='not found')
            with patch.object(m, 'arch_archive_dependencies', return_value=['missing-lib']), patch.object(m, 'arch_install_plan', return_value=(set(), [])), patch.object(m.subprocess, 'run', return_value=result), patch.object(m, 'run') as run:
                self.assertEqual(m.convert_arch_archive(str(archive), []), 1)
                run.assert_not_called()

    def test_converter_rejects_invalid_dependency_before_build(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / 'example.pkg.tar.zst'
            archive.write_bytes(b'archive')
            with patch.object(m, 'run') as run:
                self.assertEqual(m.convert_arch_archive(str(archive), ['a;bad']), 1)
                run.assert_not_called()

    def test_services_do_not_start_or_stop(self):
        with patch.object(m, 'run', return_value=0) as run:
            self.assertEqual(m.configure_user_services(['one.service'], ['two.service']), 0)
            self.assertEqual([x.args[0] for x in run.call_args_list], [['systemctl', '--user', 'enable', 'one.service'], ['systemctl', '--user', 'disable', 'two.service']])

    def test_invalid_or_conflicting_services_do_nothing(self):
        with patch.object(m, 'run') as run:
            self.assertEqual(m.configure_user_services(['one.service'], ['one.service']), 1)
            self.assertEqual(m.configure_user_services(['--bad.service'], []), 1)
            run.assert_not_called()

    def test_install_failure_does_not_change_service(self):
        with patch('sys.argv', ['npt-get', 'install', 'foo', '--enable-service', 'foo.service']), patch.object(m, 'install_packages', return_value=1), patch.object(m, 'configure_user_services') as services:
            self.assertEqual(m.main(), 1)
            services.assert_not_called()
