import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('npt_get_smart', Path(__file__).resolve().parents[1] / 'npt-get.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class SmartTests(unittest.TestCase):
    def test_detected_service_requires_selection(self):
        data = ({'description': 'sync'}, None, [{'path': 'services.syncthing.enable', 'description': 'sync service'}], None, [])
        with patch.object(m, 'inspect_package', return_value=data), patch('builtins.input', return_value='A'), patch.object(m, 'run') as run, patch.object(m, 'system_install') as system:
            self.assertEqual(m.smart_install('syncthing'), 1)
            run.assert_not_called(); system.assert_not_called()

    def test_explicit_profile_selection(self):
        data = ({}, None, [], None, [])
        with patch.object(m, 'inspect_package', return_value=data), patch('builtins.input', return_value='P'), patch.object(m, 'run', return_value=0) as run:
            self.assertEqual(m.smart_install('hello'), 0)
            run.assert_called_once_with(['nix', 'profile', 'add', 'nixpkgs#hello'])

    def test_explicit_system_selection(self):
        data = ({}, None, [{'path': 'services.syncthing.enable', 'description': 'sync service'}], None, [])
        with patch.object(m, 'inspect_package', return_value=data), patch('builtins.input', return_value='1'), patch.object(m, 'system_install', return_value=0) as system:
            self.assertEqual(m.smart_install('syncthing'), 0)
            system.assert_called_once_with(['syncthing'], {'syncthing': ('services.syncthing.enable', 'sync service')})

    def test_unavailable_detection_cannot_enable_service(self):
        with patch.object(m, 'inspect_package', return_value=(None, 'failed', [], 'failed', [])), patch('builtins.input', return_value='1'), patch.object(m, 'system_install') as system:
            self.assertEqual(m.smart_install('hello'), 1)
            system.assert_not_called()

    def test_names_are_validated(self):
        with patch.object(m, 'inspect_package') as inspect:
            self.assertEqual(m.smart_install('-bad'), 1)
            inspect.assert_not_called()


    def test_multiple_packages_are_each_analyzed(self):
        with patch.object(m, 'smart_install', return_value=0) as smart:
            self.assertEqual(m.install_packages(['hello', 'nixpkgs#syncthing']), 0)
            self.assertEqual([x.args[0] for x in smart.call_args_list], ['hello', 'nixpkgs#syncthing'])

    def test_qualified_flake_reference_preserved(self):
        data = ({}, None, [], None, [])
        with patch.object(m, 'inspect_package', return_value=data), patch('builtins.input', return_value='P'), patch.object(m, 'run', return_value=0) as run:
            self.assertEqual(m.smart_install('github:example/repo#hello'), 0)
            run.assert_called_once_with(['nix', 'profile', 'add', 'github:example/repo#hello'])

    def test_choice_selects_correct_option(self):
        options = [{'path': 'services.foo.enable', 'description': 'service'}, {'path': 'programs.foo.enable', 'description': 'program'}]
        with patch.object(m, 'inspect_package', return_value=({}, None, options, None, [])), patch('builtins.input', return_value='2'), patch.object(m, 'system_install', return_value=0) as system:
            self.assertEqual(m.smart_install('foo'), 0)
            system.assert_called_once_with(['foo'], {'foo': ('programs.foo.enable', 'program')})

    def test_main_program_and_normalized_names_are_matched(self):
        responses = [
            ({'mainProgram': 'my-daemon', 'position': None}, None),
            ({'services': ['my_daemon'], 'programs': [], 'hardware': [], 'virtualisation': []}, None),
            ({'description': 'Example daemon', 'type': 'bool'}, None),
        ]
        with patch.object(m, 'nix_json', side_effect=responses):
            _, _, options, error, _ = m.inspect_package('example-package')
        self.assertIsNone(error)
        self.assertEqual(options[0]['path'], 'services.my_daemon.enable')
        self.assertIn('my-daemon', options[0]['reason'])

    def test_inspection_does_not_install(self):
        with patch.object(m, 'inspect_package', return_value=({}, None, [], None, [])), patch.object(m, 'run') as run:
            self.assertEqual(m.inspect_report('hello'), [])
            run.assert_not_called()

if __name__ == '__main__': unittest.main()
