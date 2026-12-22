import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('npt_get_smart', Path(__file__).resolve().parents[1] / 'npt-get.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class SmartTests(unittest.TestCase):
    def test_detected_service_requires_selection(self):
        data = ({'description': 'sync'}, None, {'description': 'sync service', 'type': 'bool'}, None, [])
        with patch.object(m, 'inspect_package', return_value=data), patch('builtins.input', return_value='A'), patch.object(m, 'run') as run, patch.object(m, 'system_install') as system:
            self.assertEqual(m.smart_install('syncthing'), 1)
            run.assert_not_called(); system.assert_not_called()

    def test_explicit_profile_selection(self):
        data = ({}, None, None, None, [])
        with patch.object(m, 'inspect_package', return_value=data), patch('builtins.input', return_value='P'), patch.object(m, 'run', return_value=0) as run:
            self.assertEqual(m.smart_install('hello'), 0)
            run.assert_called_once_with(['nix', 'profile', 'add', 'nixpkgs#hello'])

    def test_explicit_system_selection(self):
        data = ({}, None, {'description': 'sync service', 'type': 'bool'}, None, [])
        with patch.object(m, 'inspect_package', return_value=data), patch('builtins.input', return_value='S'), patch.object(m, 'system_install', return_value=0) as system:
            self.assertEqual(m.smart_install('syncthing'), 0)
            system.assert_called_once_with(['syncthing'], {'syncthing': ('services.syncthing.enable', 'sync service')})

    def test_unavailable_detection_cannot_enable_service(self):
        with patch.object(m, 'inspect_package', return_value=(None, 'failed', None, 'failed', [])), patch('builtins.input', return_value='S'), patch.object(m, 'system_install') as system:
            self.assertEqual(m.smart_install('hello'), 1)
            system.assert_not_called()

    def test_names_are_validated(self):
        with patch.object(m, 'inspect_package') as inspect:
            self.assertEqual(m.smart_install('x;bad'), 1)
            inspect.assert_not_called()

if __name__ == '__main__': unittest.main()
