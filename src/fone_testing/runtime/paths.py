"""Source checkout and packaged resource locations shared by entry points."""
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = PACKAGE_ROOT.parent.parent
AGENTS_ROOT = PACKAGE_ROOT / 'agents' / 'linux'
SCENARIOS_ROOT = PACKAGE_ROOT / 'scenarios'
ALLURE_ASSETS = PACKAGE_ROOT / 'reporting' / 'allure' / 'assets'
