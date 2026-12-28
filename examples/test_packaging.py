from pathlib import Path
import querysaas
import re


def _declared_version():
    """The version declared in pyproject.toml (the single source of truth for a release)."""
    text = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8-sig")
    try:
        import tomllib
        return tomllib.loads(text)["project"]["version"]
    except ImportError:
        return re.search(r'(?m)^version\s*=\s*"([^"]+)"', text).group(1)

def test_version(): assert querysaas.__version__==_declared_version()
def test_files():
    root=Path(__file__).parents[1]; assert (root/'src/querysaas/sql.py').exists() and (root/'src/querysaas/exceptions.py').exists()



