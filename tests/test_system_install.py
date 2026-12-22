import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('npt_get', Path(__file__).resolve().parents[1] / 'npt-get.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class SystemInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'nixos'
        self.source.mkdir()
        (self.source / 'flake.nix').write_text('{}')
        (self.source / 'configuration.nix').write_text('{ ... }: { imports = [ ./hardware-configuration.nix ]; }')
        self.calls = []
        real_path = m.Path
        self.patches = [patch.object(m, 'Path', side_effect=lambda p: self.source if p == '/etc/nixos' else real_path(p)),
                        patch.object(m, 'run', side_effect=self.fake_run),
                        patch.dict(os.environ, {'XDG_STATE_HOME': str(self.root / 'state')})]
        for p in self.patches: p.start(); self.addCleanup(p.stop)

    def fake_run(self, args):
        self.calls.append(args)
        return 0

    def test_denial_changes_nothing(self):
        with patch('builtins.input', return_value='NIE'):
            self.assertEqual(m.system_install(['openssh']), 1)
        self.assertFalse((self.source / 'npt-get-services.nix').exists())
        self.assertFalse(any(c[0] == 'sudo' for c in self.calls))
        staged = next((self.root / 'state/npt-get').glob('install-*/nixos'))
        self.assertIn('services.openssh.enable = true;', (staged / 'npt-get-services.nix').read_text())
        self.assertIn('./npt-get-services.nix', (staged / 'configuration.nix').read_text())

    def test_failed_build_never_asks_or_applies(self):
        with patch.object(m, 'run', return_value=1), patch('builtins.input') as prompt:
            self.assertEqual(m.system_install(['cups']), 1)
            prompt.assert_not_called()
        self.assertFalse((self.source / 'npt-get-services.nix').exists())

    def test_unrecognized_configuration_is_left_alone(self):
        (self.source / 'configuration.nix').write_text('{ ... }: {}')
        self.assertEqual(m.system_install(['cups']), 1)
        self.assertEqual(self.calls, [])

    def test_modified_managed_module_is_refused(self):
        (self.source / 'npt-get-services.nix').write_text('{ malicious = true; }')
        self.assertEqual(m.system_install(['cups']), 1)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
