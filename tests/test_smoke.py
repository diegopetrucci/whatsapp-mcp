import whatsapp_mcp
from whatsapp_mcp.__main__ import main


def test_package_imports() -> None:
    assert whatsapp_mcp.__doc__
    assert callable(main)
