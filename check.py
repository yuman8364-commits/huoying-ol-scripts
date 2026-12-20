"""Default to the full regression suite. Also provide focused, CPU-only host checks."""
import argparse
from pathlib import Path
import os
import sys
import unittest

if not hasattr(unittest.TestCase, 'enterContext'):
    # Python 3.10 lacks the unittest 3.11 cleanup helper used by the suite.
    def enter_context(case, manager):
        result = manager.__enter__()
        case.addCleanup(manager.__exit__, None, None, None)
        return result
    unittest.TestCase.enterContext = enter_context

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--compatibility', action='store_true',
                    help='Test the host, startup, screen, input and settings contracts without OpenCV.')
args = parser.parse_args()
base = Path(__file__).resolve().parent
sys.path.insert(0, str(base / 'client'))
os.chdir(base / 'client')
tests = base / 'tests/portable'
if args.compatibility:
    # Run this focused profile on the actual NumPy fallback even on machines
    # with an accelerated build. The full suite still requires OpenCV.
    sys.modules['cv2'] = None
    sys.path.insert(0, str(tests))
    suite = unittest.defaultTestLoader.loadTestsFromNames([
        'test_offline_boundary', 'test_machine_compatibility', 'test_screen_compatibility',
        'test_scaled_search', 'test_portable_launch', 'test_portable_build', 'test_bundle_resources',
        'test_guarded_actions', 'test_runtime_guards', 'test_ui_shared',
    ])
else:
    suite = unittest.defaultTestLoader.discover(str(tests))
raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
